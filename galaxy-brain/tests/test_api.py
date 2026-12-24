"""api.py — the GET-only surface, proved against a live process and not only in the table.

THE CENTRAL TEST IS `GetOnlyInvariant`. CONTRACT §10.1 states the runner's whole inbound
surface as one sentence — "every route is GET; any other method on any route returns 405" —
and D-18 makes the acceptance case mechanical: enumerate the table, assert the method set is
exactly {GET}, then probe every route with every other method **against the live process**.
Both halves are here because neither implies the other: the table check proves the
enumeration is complete and GET-only, and the socket probe proves the running server agrees
with the table. PLAN D-18 says it in as many words — "observed against the live daemon, not a
unit stub".

Requests in the probe are written by hand over a raw socket rather than with `http.client`,
because `http.client` has opinions about which verbs exist and the whole point is to send
the ones an attacker would. `FROBNICATE` and `CONNECT` are in the list for that reason.

Every test points `FABRIC_STATE` and `FABRIC_BUS` at a `tempfile.mkdtemp()` (CONTRACT §0.2)
and binds to `127.0.0.1` port 0. Nothing here connects to a remote host, and the two
non-loopback cases are tested at the guard rather than over a wire — a runner cannot bind a
routable address at all (`transport.resolve_bind`), so faking the socket peer is the only
honest way to ask what the guard does with one.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import unittest

import galaxybrain
from galaxybrain import api, bus, claim, creds, proc, transport
from galaxybrain.ids import now

JOB_A = "20260817-120000-aaaaaa"
JOB_B = "20260817-121500-bbbbbb"

#: The identity a LOCAL tool presents to the runner under test. Since 2026-11-27 a loopback
#: socket peer confers no identity (security review P1 / Q3), so a test that wants a route's data must
#: present a credential exactly as a co-located caller would: a per-node conductor credential,
#: hash in `peer-tokens` AND fingerprint in `admitted-peers`, with the secret in the caller's
#: `peer-creds/<runner fp>`. Both halves live in the one temp state home, as they do for a
#: co-located runner and tool. `ApiTestCase.setUp` provisions it; `raw_request` presents it
#: unless a test passes its own `Authorization` header or asks for `bare=True`.
LOCAL_FP = "SHA256:" + "L" * 43
LOCAL_NAME = "localtool"
RUNNER_FP = "SHA256:" + "R" * 43
LOCAL_SECRET = "1c" * 32
LOCAL_RUNNER_FP = "SHA256:" + "M" * 43
LOCAL_RUNNER_NAME = "localrunner"
LOCAL_RUNNER_SECRET = "2d" * 32
_DEFAULT_BEARER = {"value": None}


def provision_local_credential(fp=LOCAL_FP, name=LOCAL_NAME, secret=LOCAL_SECRET,
                               role="conductor", callee_fp=RUNNER_FP):
    """Admit `fp` and accept `secret` as its credential with `role`; also store the secret as
    this machine's outbound credential for `callee_fp`. Returns the secret."""
    with open(transport.admitted_path(), "a", encoding="utf-8") as f:
        f.write("%s %s\n" % (fp, name))
    transport.accept_peer_token(name, transport.secret_hash(secret), role=role)
    path = transport.peer_creds_path(callee_fp)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(secret + "\n")
    return secret


# ----- raw HTTP, so the probe is not limited to verbs a library approves of --


def raw_request(host, port, method, path, headers=None, body=None, timeout=5.0,
                until=None, read_all=True, bare=False):
    """`(status, headers_lowercased, body_text)` over a hand-written HTTP/1.1 request.

    Presents the test's local credential (`_DEFAULT_BEARER`) unless `headers` carries its own
    `Authorization` or `bare=True`, which sends no credential at all: the bare loopback caller
    that, since 2026-11-27, is anonymous.

    `until(body_text)` stops reading early, which is what the two streaming routes need: an
    SSE tail never ends on its own, so a test that read to EOF would hang until the timeout
    instead of asserting something.
    """
    lines = ["%s %s HTTP/1.1" % (method, path), "Host: %s:%d" % (host, port)]
    if read_all:
        lines.append("Connection: close")
    headers = dict(headers or {})
    if (not bare and _DEFAULT_BEARER["value"]
            and not any(k.lower() == "authorization" for k in headers)):
        headers["Authorization"] = "Bearer %s" % _DEFAULT_BEARER["value"]
    for key, value in headers.items():
        lines.append("%s: %s" % (key, value))
    request = "\r\n".join(lines) + "\r\n\r\n"
    payload = request.encode("utf-8") + (body.encode("utf-8") if body else b"")
    sock = socket.create_connection((host, port), timeout=timeout)
    chunks = []
    try:
        sock.sendall(payload)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                block = sock.recv(65536)
            except socket.timeout:
                break
            if not block:
                break
            chunks.append(block)
            if until is not None:
                head, sep, tail = b"".join(chunks).partition(b"\r\n\r\n")
                if sep and until(tail.decode("utf-8", "replace")):
                    break
    finally:
        try:
            sock.close()
        except OSError:
            pass
    raw = b"".join(chunks)
    head, _sep, body_bytes = raw.partition(b"\r\n\r\n")
    text = head.decode("utf-8", "replace").splitlines()
    status = 0
    if text:
        parts = text[0].split()
        if len(parts) > 1:
            try:
                status = int(parts[1])
            except ValueError:
                status = 0
    parsed = {}
    for line in text[1:]:
        key, _, value = line.partition(":")
        parsed[key.strip().lower()] = value.strip()
    return status, parsed, body_bytes.decode("utf-8", "replace")


def concrete(template):
    """A probe-able path for a route template. The ids need not exist: 405 precedes routing."""
    return (template.replace("<job_id>", JOB_A).replace("<name>", "probe")
            .replace("<digest>", "ab" * 32))


class ApiTestCase(unittest.TestCase):
    """Shared tmpdir, shared server starter. Writes nothing outside `mkdtemp()`."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-api-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = dict((k, os.environ.get(k))
                           for k in ("FABRIC_STATE", "FABRIC_BUS", "CC_COCKPIT_STATE",
                                     "FABRIC_AGENT_CREDENTIALS"))
        self.addCleanup(self._restore)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        # Point the agent-credentials reader at a path inside the tmpdir: `agent_auth_expiry`
        # is on the health path, and a test that read a real `~/.claude/.credentials.json` is
        # one edit away from a test that writes it.
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        self.servers = []
        api._EVENT_LAST.clear()
        _DEFAULT_BEARER["value"] = provision_local_credential()
        self.addCleanup(_DEFAULT_BEARER.__setitem__, "value", None)

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def start(self, ctx=None, handler_cls=None):
        """A live server on 127.0.0.1:0. Returns `(ctx, host, port)`.

        `handler_cls` is `api.serve`'s own parameter, passed only when a test asks for it, so
        the default remains exactly the handler the daemon runs.
        """
        ctx = ctx if ctx is not None else api.Context(name="testrunner", bind="127.0.0.1")
        extra = {} if handler_cls is None else {"handler_cls": handler_cls}
        httpd, _thread = api.serve(ctx, bind="127.0.0.1", port=0, **extra)

        def _close():
            ctx.stop.set()
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        self.addCleanup(_close)
        return ctx, httpd.server_address[0], httpd.server_address[1]

    def append(self, ev):
        self.assertTrue(bus.append(ev))

    def line(self, session, state, msg="x"):
        from galaxybrain import events
        return events.base(session, state, msg=msg, source="test", ts=now())

    def bus_lines(self):
        text, _offset = bus.read_from(0)
        return [bus.parse(raw) for raw, _ in bus.iter_events(text)]


class NoReverseLookupOnBind(ApiTestCase):
    """`serve` must not reverse-resolve its bind address (macOS stalls on it; 48029d7)."""

    def test_serve_starts_with_getfqdn_forbidden(self):
        real = socket.getfqdn

        def forbidden(*_a, **_k):
            raise AssertionError("serve() did a reverse lookup of its bind address")
        socket.getfqdn = forbidden
        self.addCleanup(setattr, socket, "getfqdn", real)
        _ctx, host, port = self.start()
        self.assertEqual("127.0.0.1", host)
        self.assertGreater(port, 0)


# ----- the invariant --------------------------------------------------------


class GetOnlyInvariant(ApiTestCase):
    """CONTRACT §10.1 / PLAN D-18, both halves."""

    def test_table_declares_exactly_the_contract_routes(self):
        self.assertEqual([], api.route_table_problems())
        self.assertEqual(sorted(api.CONTRACT_PATHS),
                         sorted(route.path for route in api.ROUTES))
        self.assertEqual(11, len(api.ROUTES),
                         "CONTRACT §10.1 fixes eleven routes; the table has %d"
                         % len(api.ROUTES))

    def test_the_method_set_is_exactly_get(self):
        self.assertEqual(set(("GET",)), api.method_set())
        for route in api.ROUTES:
            self.assertEqual(("GET",), tuple(route.methods), route.path)

    def test_route_table_problems_notices_a_mutating_route(self):
        """The checker must be able to fail, or its green state is also its broken state."""
        rogue = api.Route("/api/jobs", "jobs", "rogue", methods=("GET", "POST"))
        problems = api.route_table_problems([rogue])
        self.assertTrue(any("POST" in p for p in problems), problems)

    def test_route_table_problems_notices_a_route_not_in_the_contract(self):
        extra = api.Route("/api/secret", "health", "not in §10.1")
        problems = api.route_table_problems(list(api.ROUTES) + [extra])
        self.assertTrue(any("/api/secret" in p for p in problems), problems)

    def test_serve_refuses_to_start_with_a_mutating_table(self):
        """A table that grew a POST is not a runner, so the daemon does not start as one."""
        saved = api.ROUTES
        api.ROUTES = tuple(list(saved) + [api.Route("/api/push", "health", "rogue",
                                                    methods=("POST",))])
        try:
            self.assertRaises(ValueError, api.serve,
                              api.Context(bind="127.0.0.1"), "127.0.0.1", 0)
        finally:
            api.ROUTES = saved

    def test_every_route_with_every_non_get_method_is_405_on_the_live_process(self):
        """D-18's acceptance case, against the running server, over a real socket."""
        _ctx, host, port = self.start()
        probed = 0
        for route in api.ROUTES:
            path = concrete(route.path)
            for method in api.PROBE_METHODS:
                status, headers, body = raw_request(host, port, method, path)
                probed += 1
                self.assertEqual(405, status, "%s %s -> %s" % (method, path, status))
                self.assertIn("GET", headers.get("allow", ""),
                              "%s %s answered 405 without `Allow: GET`" % (method, path))
                payload = json.loads(body)
                self.assertEqual("method not allowed", payload["error"])
                self.assertEqual(["GET"], payload["allow"])
        self.assertEqual(len(api.ROUTES) * len(api.PROBE_METHODS), probed)

    def test_an_unknown_path_with_a_mutating_method_is_also_405(self):
        """The refusal is the method, not the path: there is no POST anywhere."""
        _ctx, host, port = self.start()
        for path in ("/", "/api/jobs/../../etc/passwd", "/api/type", "/api/unlock"):
            status, headers, _body = raw_request(host, port, "POST", path)
            self.assertEqual(405, status, path)
            self.assertIn("GET", headers.get("allow", ""))

    def test_the_method_wall_precedes_authentication(self):
        """A POST is refused before any auth decision is made, token or no token.

        Stated as a test because it is the strongest form of the claim: if the 405 came after
        auth, there would exist a code path from a mutating request into the auth layer and
        from there into state. There is not.
        """
        ctx = api.Context(name="tokened", bind="127.0.0.1", token="a-real-token")
        _ctx, host, port = self.start(ctx)
        status, headers, _body = raw_request(host, port, "POST", "/api/health")
        self.assertEqual(405, status)
        self.assertIn("GET", headers.get("allow", ""))

    def test_health_publishes_the_same_table_the_router_uses(self):
        """An outside harness must be able to enumerate without importing this module."""
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(["GET"], payload["methods"])
        self.assertEqual([r.path for r in api.ROUTES],
                         [row["path"] for row in payload["routes"]])
        for row in payload["routes"]:
            self.assertEqual(["GET"], row["methods"])

    def test_unknown_get_path_is_404_and_lists_the_routes(self):
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/nope")
        self.assertEqual(404, status)
        self.assertEqual(sorted(api.CONTRACT_PATHS), sorted(json.loads(body)["routes"]))


# ----- auth: the socket peer, never a header ---------------------------------


class _FakeHandler(api.RunnerHandler):
    """A handler with no socket, so the guard can be asked about a peer we cannot bind.

    `transport.resolve_bind` refuses every routable address with no override, so there is no
    way to stand up a genuinely non-loopback listener in a test — and CONTRACT §0.4 forbids
    connecting anywhere anyway. Faking `client_address` asks the guard the exact question a
    tailnet peer would, which is the question that matters.
    """

    def __init__(self, peer, headers=None, ctx=None):
        self.client_address = (peer, 41234)
        self.headers = dict(headers or {})
        self.ctx = ctx


class AuthGuard(ApiTestCase):
    def test_loopback_confers_no_identity_with_no_token(self):
        """Security review P1 / Q3 (2026-11-27): behind a proxy, tunnel or `ssh -L`, remote traffic is
        loopback. The guard still KNOWS the peer is loopback; it no longer names a caller."""
        for peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            for ctx in (api.Context(token="a-token"), api.Context(token=None),
                        api.Context(token="")):
                handler = _FakeHandler(peer, ctx=ctx)
                self.assertTrue(handler._from_loopback(), peer)
                self.assertIsNone(handler._principal(), peer)
                self.assertFalse(handler._authorized(), peer)

    def test_loopback_with_the_right_token_is_that_token_not_loopback(self):
        handler = _FakeHandler("127.0.0.1", {"Authorization": "Bearer a-token"},
                               ctx=api.Context(token="a-token"))
        self.assertEqual("ctx", handler._principal()["kind"])

    def test_loopback_with_a_wrong_token_is_refused(self):
        handler = _FakeHandler("127.0.0.1", {"Authorization": "Bearer wrong"},
                               ctx=api.Context(token="a-token"))
        self.assertFalse(handler._authorized())

    def test_a_non_loopback_peer_without_a_token_is_refused(self):
        handler = _FakeHandler("100.64.0.9", ctx=api.Context(token="a-token"))
        self.assertFalse(handler._from_loopback())
        self.assertFalse(handler._authorized())

    def test_a_non_loopback_peer_with_the_right_token_is_allowed(self):
        handler = _FakeHandler("100.64.0.9", {"Authorization": "Bearer a-token"},
                               ctx=api.Context(token="a-token"))
        self.assertTrue(handler._authorized())

    def test_a_non_loopback_peer_with_the_wrong_token_is_refused(self):
        handler = _FakeHandler("100.64.0.9", {"Authorization": "Bearer wrong"},
                               ctx=api.Context(token="a-token"))
        self.assertFalse(handler._authorized())

    def test_the_scheme_is_case_insensitive(self):
        handler = _FakeHandler("100.64.0.9", {"Authorization": "bearer a-token"},
                               ctx=api.Context(token="a-token"))
        self.assertTrue(handler._authorized())

    def test_a_spoofed_x_forwarded_for_does_NOT_grant_loopback(self):
        """One header must not be able to spoof local access.

        `X-Forwarded-For` is set by whatever is in front of us and by anything that felt like
        sending one. This is the test that pins `cockpitd`'s rule into this daemon: the peer
        comes from the socket, always.
        """
        for spoof in ("127.0.0.1", "::1", "127.0.0.1, 100.64.0.9", "localhost"):
            handler = _FakeHandler("100.64.0.9",
                                   {"X-Forwarded-For": spoof,
                                    "X-Real-IP": "127.0.0.1",
                                    "X-Forwarded-Host": "localhost"},
                                   ctx=api.Context(token="a-token"))
            self.assertFalse(handler._from_loopback(), spoof)
            self.assertFalse(handler._authorized(), spoof)

    def test_no_token_on_this_machine_refuses_every_non_loopback_peer(self):
        """A runner with no credential has not been given peers either."""
        handler = _FakeHandler("100.64.0.9", {"Authorization": "Bearer anything"},
                               ctx=api.Context(token=""))
        self.assertFalse(handler._authorized())


class _RecordingHandler(_FakeHandler):
    """A `_FakeHandler` that can be driven through `do_GET` and records what it answered.

    The class above asks `_authorized()` directly, which is why `_deny` was never entered by
    the suite: every question was put to the guard, none to the ASSEMBLY. A reorder or a
    dropped `if` in `do_GET` would leave every `AuthGuard` test green.
    """

    def __init__(self, peer, path, headers=None, ctx=None):
        _FakeHandler.__init__(self, peer, headers=headers, ctx=ctx)
        self.path = path
        self.answers = []

    def _json(self, payload, status=200, headers=None):
        self.answers.append((status, payload, headers or []))

    def _query(self):
        return {}

    # NOTE: no `_route_*` spy here. My first draft added one via `__getattr__`, which never
    # fires for a route that actually exists on `RunnerHandler` — so it was dead code backing
    # two assertions against a list that could only ever be empty. These tests assert on the
    # ANSWER instead, which is the thing a caller can observe anyway.


class DenyPathTest(ApiTestCase):
    """`_deny` — the 401, and the guarantee that nothing runs before it.

    `RunnerHandler._deny` was never entered by the suite before 2026-08-25: tests connect over
    loopback, and loopback is authorized unconditionally, so the refusal branch of a
    GET-only, non-loopback-authenticated daemon had no coverage at all.
    """

    TOKEN_CTX = None

    def setUp(self):
        ApiTestCase.setUp(self)
        self.TOKEN_CTX = api.Context(token="a-token")

    def get(self, peer, path, headers=None):
        handler = _RecordingHandler(peer, path, headers=headers, ctx=self.TOKEN_CTX)
        handler.do_GET()
        return handler

    def test_an_unauthorized_peer_gets_401_and_the_route_never_runs(self):
        """The refusal must come BEFORE the handler, not instead of its output."""
        handler = self.get("100.64.0.9", "/api/health")
        status, payload, headers = handler.answers[0]
        self.assertEqual(401, status)
        self.assertEqual(1, len(handler.answers),
                         "something answered in addition to the refusal")
        self.assertNotIn("bus", payload, "a route's data reached an unauthorized peer")
        self.assertIn("bearer token is required", payload["error"])
        self.assertIn(("WWW-Authenticate", "Bearer"), headers)

    def test_an_authorized_peer_reaches_the_route(self):
        """The other half: this test is what stops the one above passing by refusing
        everything."""
        handler = self.get("100.64.0.9", "/api/health",
                           {"Authorization": "Bearer a-token"})
        self.assertEqual(200, handler.answers[0][0])
        self.assertIn("bus", handler.answers[0][1], "the health route did not actually run")

    def test_loopback_reaches_the_health_route_with_no_token(self):
        """`/api/health` is the one anonymous route, and only from loopback (ANONYMOUS_PATHS)."""
        handler = self.get("127.0.0.1", "/api/health")
        self.assertEqual(200, handler.answers[0][0])
        self.assertEqual(set(api.ANONYMOUS_HEALTH_KEYS), set(handler.answers[0][1]))

    def test_the_refusal_quotes_no_token_value(self):
        """CONTRACT: credentials by name only — including in the refusal that mentions them."""
        handler = self.get("100.64.0.9", "/api/health",
                           {"Authorization": "Bearer a-token-that-is-wrong"})
        blob = repr(handler.answers[0])
        self.assertEqual(401, handler.answers[0][0])
        self.assertNotIn("a-token", blob, "the 401 echoed a token value")

    def test_an_unknown_route_is_REFUSED_before_it_is_404d(self):
        """The 404 body lists every route. Answering it before the guard handed an
        unauthenticated peer the whole surface in one request.

        Corrected 2026-08-25 by moving `_authorized()` above `_match()`. The disclosure was
        small — `docs/API.md` publishes the routes — but the order is the point, and whatever
        is added to that 404 next will not necessarily be public.
        """
        handler = self.get("100.64.0.9", "/api/nope")
        status, payload, _headers = handler.answers[0]
        self.assertEqual(401, status,
                         "an unauthenticated peer was told which routes exist")
        self.assertNotIn("routes", payload)

    def test_a_bare_loopback_caller_is_refused_before_it_is_404d_too(self):
        """Since 2026-11-27 loopback confers no identity, so the route map is not handed to a
        bare loopback caller either (it may be a tunnel). A local tool with a credential still
        gets its diagnostic (the test below)."""
        handler = self.get("127.0.0.1", "/api/nope")
        status, payload, _headers = handler.answers[0]
        self.assertEqual(401, status)
        self.assertNotIn("routes", payload)

    def test_a_credentialed_loopback_caller_still_gets_its_404(self):
        """The reorder must not cost a local caller its diagnostic."""
        handler = self.get("127.0.0.1", "/api/nope", {"Authorization": "Bearer a-token"})
        status, payload, _headers = handler.answers[0]
        self.assertEqual(404, status)
        self.assertEqual([r.path for r in api.ROUTES], payload["routes"])

    def test_an_authorized_remote_peer_also_still_gets_its_404(self):
        handler = self.get("100.64.0.9", "/api/nope",
                           {"Authorization": "Bearer a-token"})
        self.assertEqual(404, handler.answers[0][0])

    def test_the_default_reads_the_token_file_so_rotation_bites(self):
        """`ctx.token = None` means "read `state_home()/token` per request"."""
        ctx = api.Context(token=None)
        handler = _FakeHandler("100.64.0.9", {"Authorization": "Bearer nothing-yet"}, ctx=ctx)
        self.assertFalse(handler._authorized(), "no token file must refuse")
        value = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()   # the shared-token world (R1 legacy switch)
        good = _FakeHandler("100.64.0.9", {"Authorization": "Bearer " + value}, ctx=ctx)
        self.assertTrue(good._authorized())
        os.unlink(transport.token_path())
        self.assertFalse(good._authorized(), "deleting the token must refuse the next request")

    def test_loopback_reaches_health_over_a_real_socket_with_a_token_set(self):
        ctx = api.Context(name="tokened", bind="127.0.0.1", token="a-token")
        _ctx, host, port = self.start(ctx)
        status, _headers, body = raw_request(host, port, "GET", "/api/health", bare=True)
        self.assertEqual(200, status)
        self.assertNotIn("tokened", body, "anonymous health does not name the runner (R1)")
        status, _headers, body = raw_request(host, port, "GET", "/api/health",
                                             {"Authorization": "Bearer a-token"})
        self.assertEqual("tokened", json.loads(body)["runner"])


class LoopbackConfersNoIdentity(ApiTestCase):
    """Security review P1 / Q3 (2026-11-27): a loopback socket peer is not an identity.

    Behind any local proxy, tunnel or `ssh -L` (and under CONTRACT §16.1-SSH's own rendezvous
    topology) remote traffic arrives as 127.0.0.1. Before this, `_principal` named every
    loopback caller the conductor on every route, so any such forward read the bus, every job's
    full spec and log, and live session output with no credential. Now a bare loopback caller
    is anonymous exactly like an unauthenticated LAN peer, `/api/health` from loopback is the
    one anonymous probe, and the old rule survives only behind the off-by-default
    `loopback-trusted` file.
    """

    LOOPBACKS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def identity_routes(self):
        return [r for r in api.ROUTES if r.path not in api.ANONYMOUS_PATHS]

    def guard(self, peer, path, headers=None, ctx=None):
        handler = _RecordingHandler(peer, path, headers=headers,
                                    ctx=ctx if ctx is not None else api.Context(token=None))
        handler.do_GET()
        return handler

    def trust_loopback(self):
        open(transport.loopback_trust_path(), "w").close()
        os.chmod(transport.loopback_trust_path(), 0o600)   # R2: a umask 002 would refuse it
        path = transport.loopback_trust_path()
        # Windows: make it private the way gb's own state is (restrict_windows_acl protects the file
        # and its parent, as `gb identity` does for ~/.fabric). A bare temp dir inherits whatever the
        # machine's TEMP grants, and a file other accounts may write is rightly refused there.
        if os.name == "nt":
            assert proc.restrict_windows_acl(path), "could not make the opt-in private on Windows"
        self.addCleanup(lambda: os.path.exists(transport.loopback_trust_path())
                        and os.unlink(transport.loopback_trust_path()))

    # -- the default: anonymous ---------------------------------------------------

    def test_the_opt_in_is_off_by_default(self):
        self.assertFalse(transport.loopback_trusted())
        self.assertFalse(os.path.exists(transport.loopback_trust_path()))

    def test_every_identity_route_refuses_a_bare_loopback_caller(self):
        # 8 since argv-cap's job-bodies route merged (review R5 on c1763b5), 9 since H2's screen
        # route (security review C1-C6, 2026-11-28), 10 since remote send's text route (the default-on ruling,
        # 2026-12-08): re-read P1 if not.
        self.assertEqual(10, len(self.identity_routes()), "the table changed: re-read P1")
        self.assertIn("/api/job-bodies/<digest>", [r.path for r in self.identity_routes()])
        self.assertIn("/api/sessions/<name>/screen", [r.path for r in self.identity_routes()])
        for peer in self.LOOPBACKS:
            for route in self.identity_routes():
                for ctx in (api.Context(token=None), api.Context(token="a-token"),
                            api.Context(token="")):
                    handler = self.guard(peer, concrete(route.path), ctx=ctx)
                    status, payload, headers = handler.answers[0]
                    self.assertEqual(401, status, (peer, route.path))
                    self.assertEqual(1, len(handler.answers))
                    self.assertIn(("WWW-Authenticate", "Bearer"), headers)
            self.assertEqual(401, self.guard(peer, "/api/nope").answers[0][0], peer)

    def test_a_bare_loopback_caller_gets_the_same_401_as_an_unauthenticated_lan_peer(self):
        for route in self.identity_routes():
            local = self.guard("127.0.0.1", concrete(route.path)).answers[0]
            lan = self.guard("192.0.2.50", concrete(route.path)).answers[0]
            self.assertEqual(lan, local, route.path)

    def test_every_identity_route_refuses_a_bare_loopback_caller_over_a_real_socket(self):
        _ctx, host, port = self.start()
        for route in self.identity_routes():
            status, headers, body = raw_request(host, port, "GET", concrete(route.path),
                                                bare=True)
            self.assertEqual(401, status, route.path)
            self.assertEqual("Bearer", headers.get("www-authenticate"))
            self.assertNotIn("routes", body)
        # The data really was behind it: the same requests WITH the local credential pass.
        status, _headers, _body = raw_request(host, port, "GET", "/api/jobs")
        self.assertEqual(200, status)

    def test_the_job_bodies_route_refuses_a_bare_loopback_caller_with_401_not_404(self):
        """Review R5: after the rebase onto argv-cap, a bare loopback caller on the job-bodies
        route is refused by the identity guard (401), and never reaches the route's own
        uniform 404 through an empty `_caller_fingerprint`."""
        digest = "a" * 64
        for peer in self.LOOPBACKS:
            handler = self.guard(peer, "/api/job-bodies/" + digest)
            self.assertEqual(401, handler.answers[0][0], peer)
            self.assertIsNone(getattr(handler, "_caller", None))
        _ctx, host, port = self.start()
        status, headers, _body = raw_request(host, port, "GET", "/api/job-bodies/" + digest,
                                             bare=True)
        self.assertEqual(401, status)
        self.assertEqual("Bearer", headers.get("www-authenticate"))

    def test_health_is_the_one_anonymous_route_and_only_from_loopback(self):
        for peer in self.LOOPBACKS:
            status, payload, _h = self.guard(peer, "/api/health").answers[0]
            self.assertEqual(200, status, peer)
            self.assertIn("routes", payload)
        self.assertEqual(401, self.guard("192.0.2.50", "/api/health").answers[0][0],
                         "an unauthenticated LAN peer must still be refused health")
        self.assertEqual(401, self.guard("100.64.0.9", "/api/health",
                                         {"X-Forwarded-For": "127.0.0.1"}).answers[0][0])
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/health", bare=True)
        self.assertEqual(200, status)
        self.assertNotIn("runner", json.loads(body))

    # -- Review R1: the anonymous health payload is liveness and the route table only ------

    def test_anonymous_health_is_exactly_ok_version_methods_and_routes(self):
        ctx = api.Context(name="host-a", fingerprint=RUNNER_FP,
                          labels={"os": "linux"}, bind="127.0.0.1")
        for peer in self.LOOPBACKS:
            status, payload, headers = self.guard(peer, "/api/health", ctx=ctx).answers[0]
            self.assertEqual(200, status, peer)
            self.assertEqual({"ok", "version", "methods", "routes"}, set(payload), peer)
            self.assertEqual(set(api.ANONYMOUS_HEALTH_KEYS), set(payload))
            self.assertNotIn(transport.FINGERPRINT_HEADER,
                             [k for k, _v in (headers or [])], peer)
        _ctx, host, port = self.start(api.Context(name="host-a", fingerprint=RUNNER_FP,
                                                  bind="127.0.0.1"))
        status, headers, body = raw_request(host, port, "GET", "/api/health", bare=True)
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(set(api.ANONYMOUS_HEALTH_KEYS), set(payload))
        self.assertEqual(len(api.ROUTES), len(payload["routes"]))
        self.assertNotIn(transport.FINGERPRINT_HEADER.lower(), headers)
        for leak in ("host-a", RUNNER_FP, '"agent_auth"', '"addresses"', self.tmp):
            self.assertNotIn(leak, body, leak)

    def test_authenticated_health_is_still_the_full_payload_with_the_header(self):
        _ctx, host, port = self.start(api.Context(name="host-a", fingerprint=RUNNER_FP,
                                                  bind="127.0.0.1"))
        status, headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        payload = json.loads(body)
        for key in ("runner", "fingerprint", "labels", "bind", "addresses", "bus",
                    "agent_auth", "agents", "jobs", "sessions", "python", "platform",
                    "loopback_trusted", "ok", "version", "methods", "routes"):
            self.assertIn(key, payload, key)
        self.assertEqual("host-a", payload["runner"])
        self.assertEqual(RUNNER_FP, headers.get(transport.FINGERPRINT_HEADER.lower()))

    # -- Review R3: the opt-in is visible -------------------------------------------

    def test_authenticated_health_reports_loopback_trusted(self):
        _ctx, host, port = self.start()
        _s, _h, body = raw_request(host, port, "GET", "/api/health")
        self.assertIs(False, json.loads(body)["loopback_trusted"])
        self.trust_loopback()
        _s, _h, body = raw_request(host, port, "GET", "/api/health")
        self.assertIs(True, json.loads(body)["loopback_trusted"])

    def test_the_daemon_warns_once_and_emits_one_event_when_the_opt_in_flips_on(self):
        import io
        api._TRUST_SEEN["trusted"] = None
        self.addCleanup(api._TRUST_SEEN.__setitem__, "trusted", None)
        out = io.StringIO()
        self.assertEqual("", api.watch_loopback_trust("testrunner", "runner/testrunner", out))
        self.assertEqual("", out.getvalue(), "off is the default and says nothing")
        self.trust_loopback()
        self.assertEqual("loopback-trusted",
                         api.watch_loopback_trust("testrunner", "runner/testrunner", out))
        self.assertIn("WARNING", out.getvalue())
        self.assertEqual("", api.watch_loopback_trust("testrunner", "runner/testrunner", out),
                         "still on is not news")
        on = [e for e in self.bus_lines() if e and e.get("state") == "loopback-trusted"]
        self.assertEqual(1, len(on))
        os.unlink(transport.loopback_trust_path())
        api.watch_loopback_trust("testrunner", "runner/testrunner", out)
        self.assertIn("is off", out.getvalue())
        self.trust_loopback()
        api.watch_loopback_trust("testrunner", "runner/testrunner", out)
        on = [e for e in self.bus_lines() if e and e.get("state") == "loopback-trusted"]
        self.assertEqual(2, len(on), "flipping on again is a second event")

    def test_a_present_opt_in_is_reported_at_startup(self):
        import io
        api._TRUST_SEEN["trusted"] = None
        self.addCleanup(api._TRUST_SEEN.__setitem__, "trusted", None)
        self.trust_loopback()
        out = io.StringIO()
        self.assertEqual("loopback-trusted",
                         api.watch_loopback_trust("testrunner", "runner/testrunner", out))
        self.assertIn(transport.loopback_trust_path(), out.getvalue())

    def test_the_gbd_selftest_probe_still_answers(self):
        """`gbd --selftest` probes `/api/health` on 127.0.0.1 with no credential at all, on a
        bare `Context(name="selftest", ...)`. It must keep its 200."""
        ctx = api.Context(name="selftest", bind="127.0.0.1", port=0)
        _ctx, host, port = self.start(ctx)
        status, _headers, body = raw_request(host, port, "GET", "/api/health", bare=True)
        self.assertEqual(200, status)
        self.assertEqual(len(api.ROUTES), len(json.loads(body)["routes"]))

    # -- the opt-in -------------------------------------------------------------

    def test_the_opt_in_restores_loopback_as_the_conductor_on_every_route(self):
        self.trust_loopback()
        self.assertTrue(transport.loopback_trusted())
        for peer in self.LOOPBACKS:
            for route in api.ROUTES:
                handler = self.guard(peer, concrete(route.path))
                self.assertEqual({"kind": "loopback", "role": "conductor", "name": ""},
                                 handler._caller, (peer, route.path))
                self.assertNotIn(handler.answers[0][0] if handler.answers else 200,
                                 (401, 403), (peer, route.path))
            self.assertEqual(404, self.guard(peer, "/api/nope").answers[0][0])
        _ctx, host, port = self.start()
        status, _headers, _body = raw_request(host, port, "GET", "/api/jobs", bare=True)
        self.assertEqual(200, status)

    def test_the_opt_in_keeps_the_old_rule_exactly_even_with_a_bearer(self):
        """The old rule checked loopback BEFORE the bearer; the opt-in restores that order."""
        self.trust_loopback()
        provision_local_credential(LOCAL_RUNNER_FP, LOCAL_RUNNER_NAME, LOCAL_RUNNER_SECRET,
                                   role="runner")
        handler = self.guard("127.0.0.1", "/api/jobs",
                             {"Authorization": "Bearer " + LOCAL_RUNNER_SECRET})
        self.assertEqual("loopback", handler._caller["kind"])
        self.assertEqual(200, handler.answers[0][0])

    def test_the_opt_in_is_read_per_request(self):
        ctx = api.Context(token=None)
        self.assertEqual(401, self.guard("127.0.0.1", "/api/jobs", ctx=ctx).answers[0][0])
        self.trust_loopback()
        self.assertEqual(200, self.guard("127.0.0.1", "/api/jobs", ctx=ctx).answers[0][0])
        os.unlink(transport.loopback_trust_path())
        self.assertEqual(401, self.guard("127.0.0.1", "/api/jobs", ctx=ctx).answers[0][0],
                         "deleting the opt-in must bite on the next request, no restart")

    def test_only_a_regular_file_opts_in(self):
        os.mkdir(transport.loopback_trust_path())
        self.addCleanup(os.rmdir, transport.loopback_trust_path())
        self.assertFalse(transport.loopback_trusted())
        self.assertEqual(401, self.guard("127.0.0.1", "/api/jobs").answers[0][0])

    def test_a_refused_opt_in_stays_anonymous_and_is_reported_once(self):
        """Review R2: a symlinked opt-in is ignored AND reported (rate-limited), never raised."""
        target = os.path.join(self.tmp, "elsewhere")
        open(target, "w").close()
        os.chmod(target, 0o600)
        reason = "symlink"
        try:
            os.symlink(target, transport.loopback_trust_path())
            self.addCleanup(os.unlink, transport.loopback_trust_path())
        except OSError:
            if os.name != "nt":
                raise
            # Windows without the symlink privilege (WinError 1314): a directory is refused too,
            # and the rate-limited report is what this test is about
            os.mkdir(transport.loopback_trust_path())
            self.addCleanup(os.rmdir, transport.loopback_trust_path())
            reason = "not-a-regular-file"
        api._EVENT_LAST.clear()
        for _ in range(3):
            self.assertEqual(401, self.guard("127.0.0.1", "/api/jobs").answers[0][0])
        ignored = [e for e in self.bus_lines()
                   if e and e.get("state") == "loopback-trust-ignored"]
        self.assertEqual(1, len(ignored), "rate-limited to one line")
        self.assertIn(reason, json.dumps(ignored[0]))

    def test_the_opt_in_never_reaches_a_non_loopback_peer(self):
        self.trust_loopback()
        for peer in ("192.0.2.50", "100.64.0.9"):
            self.assertEqual(401, self.guard(peer, "/api/jobs").answers[0][0], peer)
            self.assertEqual(401, self.guard(peer, "/api/jobs",
                                             {"X-Forwarded-For": "127.0.0.1"}).answers[0][0])

    # -- every local caller still has a working path ------------------------------

    def test_a_co_located_runner_reads_the_bus_with_its_per_node_credential(self):
        """The runner (`runner.Runner.fetch` -> `transport.fetch_since`) always presents
        `outbound_token(conductor record)`; over loopback that is now resolved, not ignored."""
        provision_local_credential(LOCAL_RUNNER_FP, LOCAL_RUNNER_NAME, LOCAL_RUNNER_SECRET,
                                   role="runner", callee_fp=RUNNER_FP)
        self.append(self.line("runner/testrunner", "runner-health"))
        _ctx, host, port = self.start(api.Context(name="testrunner", fingerprint=RUNNER_FP,
                                                  bind="127.0.0.1"))
        peer = {"name": "conductor", "host": host, "port": port, "fingerprint": RUNNER_FP}
        text, new_offset = transport.fetch_since(peer, 0)
        self.assertEqual(bus.size(), new_offset)
        self.assertIn("runner-health", text)
        transport.fetch_bytes_since(peer, 0)       # federation's byte-exact sibling, too
        # ...and it is a RUNNER now, over loopback too: health and bus, nothing else.
        status, _h, _b = raw_request(host, port, "GET", "/api/jobs",
                                     {"Authorization": "Bearer " + LOCAL_RUNNER_SECRET})
        self.assertEqual(403, status)
        status, _h, _b = raw_request(host, port, "GET", "/api/sessions",
                                     {"Authorization": "Bearer " + LOCAL_RUNNER_SECRET})
        self.assertEqual(403, status)

    def test_the_cli_health_fetch_works_against_a_local_runner(self):
        """`gb post` placement (`bin/gb` -> `transport.fetch_health`) for a peer whose address
        is loopback: it presents the per-node credential, and that still works."""
        _ctx, host, port = self.start(api.Context(name="testrunner", fingerprint=RUNNER_FP,
                                                  bind="127.0.0.1"))
        payload = transport.fetch_health({"name": "testrunner", "host": host, "port": port,
                                          "fingerprint": RUNNER_FP})
        self.assertEqual("testrunner", payload["runner"])

    def test_the_shared_token_over_loopback_is_legacy_with_its_rules_unchanged(self):
        """stemd's `fed_fetch` and brainstem's `_stem_sessions` present the shared token. Over
        loopback it is now judged as what it is: legacy, on the legacy routes, while the switch
        is on, counted toward the sunset like any other legacy hit."""
        value = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()
        _ctx, host, port = self.start()
        for route in api.ROUTES:
            if "stream" in route.path or route.path == "/events":
                continue
            status, _h, _b = raw_request(host, port, "GET", concrete(route.path),
                                         {"Authorization": "Bearer " + value})
            if route.legacy:
                self.assertNotIn(status, (401, 403), route.path)
            else:
                # job-bodies postdates per-node credentials: the shared token never reaches
                # it, over loopback as from the LAN (argv cap).
                self.assertEqual(401, status, route.path)
        handler = self.guard("127.0.0.1", "/api/jobs", {"Authorization": "Bearer " + value})
        self.assertEqual("legacy", handler._caller["kind"])
        hits = [e for e in self.bus_lines() if e and e.get("state") == "legacy-auth"]
        self.assertEqual(1, len(hits), "a loopback legacy hit is a legacy hit (rate-limited)")
        self.assertIn("127.0.0.1", json.dumps(hits[0]))
        # Switch off: refused over loopback exactly as from the LAN.
        os.unlink(transport.legacy_switch_path())
        status, _h, _b = raw_request(host, port, "GET", "/api/jobs",
                                     {"Authorization": "Bearer " + value})
        self.assertEqual(401, status)
        lan = self.guard("192.0.2.50", "/api/jobs", {"Authorization": "Bearer " + value})
        local = self.guard("127.0.0.1", "/api/jobs", {"Authorization": "Bearer " + value})
        self.assertEqual(lan.answers[0], local.answers[0])

    def test_an_address_report_over_loopback_must_be_the_callers_own(self):
        """`_foreign_report` used to skip every loopback caller, so a tunnelled caller could
        file a report naming any fingerprint (the S-8 eviction class). A credentialed loopback
        caller is now a `peer` like any other and gets the same check."""
        from galaxybrain import addresses
        provision_local_credential(LOCAL_RUNNER_FP, LOCAL_RUNNER_NAME, LOCAL_RUNNER_SECRET,
                                   role="runner")
        other = "SHA256:" + "Q" * 43
        report = addresses.encode_report({"v": addresses.REPORT_VERSION, "fingerprint": other,
                                          "addresses": ["192.0.2.60"], "port": 8787})
        _ctx, host, port = self.start()
        status, headers, _b = raw_request(
            host, port, "GET", "/api/bus",
            {"Authorization": "Bearer " + LOCAL_RUNNER_SECRET, transport.REPORT_HEADER: report})
        self.assertEqual(200, status)
        self.assertIn("another node", headers.get(transport.REPORT_RESULT_HEADER.lower(), ""))
        # And a bare loopback caller cannot file one at all.
        status, headers, _b = raw_request(host, port, "GET", "/api/bus",
                                          {transport.REPORT_HEADER: report}, bare=True)
        self.assertEqual(401, status)
        self.assertNotIn(transport.REPORT_RESULT_HEADER.lower(), headers)


# ----- health ---------------------------------------------------------------


class Health(ApiTestCase):
    def test_health_answers_with_the_bus_file_deleted(self):
        """§10.1: it must answer even when the bus is unreadable.

        This is what a preflight and a stalled-runner check both call, which means it is
        asked precisely when something is broken. A health route that crashed on a missing
        file would tell the conductor nothing at the one moment it needed an answer.
        """
        self.append(self.line("runner/testrunner", "runner-online"))
        self.assertTrue(os.path.exists(bus.bus_path()))
        os.unlink(bus.bus_path())
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["bus"]["readable"])
        self.assertEqual(0, payload["bus"]["size"])

    def test_health_answers_with_the_jobs_directory_deleted(self):
        shutil.rmtree(os.path.join(self.tmp, "jobs"), True)
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        self.assertEqual(0, json.loads(body)["jobs"]["total"])

    def test_health_carries_identity_labels_bind_uptime_and_counts(self):
        ctx = api.Context(name="host-a", fingerprint="SHA256:abc",
                          labels={"os": "linux", "docker": "true"}, bind="127.0.0.1")
        _ctx, host, port = self.start(ctx)
        status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual("host-a", payload["runner"])
        self.assertEqual("SHA256:abc", payload["fingerprint"])
        self.assertEqual({"os": "linux", "docker": "true"}, payload["labels"])
        self.assertEqual("127.0.0.1", payload["bind"]["addr"])
        self.assertEqual(port, payload["bind"]["port"])
        self.assertIn("uptime_s", payload)
        self.assertIn("version", payload)
        self.assertIn("total", payload["jobs"])

    def test_health_reports_agent_auth_timestamps_and_never_a_token(self):
        """CONTRACT §6: timestamps only. Not truncated, not hashed, not a length."""
        secret = "sk-ant-oat01-THIS-IS-NOT-A-REAL-TOKEN"
        with open(os.environ["FABRIC_AGENT_CREDENTIALS"], "w", encoding="utf-8") as f:
            json.dump({"claudeAiOauth": {
                "accessToken": secret, "refreshToken": secret + "-refresh",
                "expiresAt": 1786264770702, "refreshTokenExpiresAt": 1788264770702,
                "subscriptionType": "max"}}, f)
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        payload = json.loads(body)
        auth = payload["agent_auth"]
        self.assertTrue(auth["present"])
        self.assertEqual(1786264770, auth["expires_at"])       # ms -> s
        self.assertEqual("max", auth["subscription"])
        self.assertNotIn(secret, body)
        self.assertNotIn(secret[:12], body)
        self.assertNotIn("accessToken", body)

    def test_health_reports_the_verification_state_and_its_source(self):
        """CONTRACT §16.13/§16.14: the runner publishes evidence, the conductor judges it.

        A boolean here would force the conductor to choose between refusing every darwin
        machine (whose expiry lives in the Keychain and cannot be read without pulling the
        token into a process) and trusting every one of them. So the state is named, the source
        says which store answered, and `creds.auth_ok_from_health` — the one pure rule — can
        judge this payload without touching this machine's filesystem.
        """
        secret = "sk-ant-oat01-STATE-SENTINEL-NOT-A-REAL-TOKEN"
        future_ms = (int(time.time()) + 86400 * 30) * 1000
        with open(os.environ["FABRIC_AGENT_CREDENTIALS"], "w", encoding="utf-8") as f:
            json.dump({"claudeAiOauth": {
                "accessToken": secret, "refreshToken": secret + "-refresh",
                "expiresAt": future_ms, "refreshTokenExpiresAt": future_ms,
                "subscriptionType": "max"}}, f)
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertEqual(200, status)
        auth = json.loads(body)["agent_auth"]
        self.assertEqual(creds.STATE_VERIFIED_OK, auth["state"])
        self.assertEqual(creds.SOURCE_FILE, auth["source"])
        self.assertEqual(os.environ["FABRIC_AGENT_CREDENTIALS"], auth["path"])
        self.assertIn(auth["state"], creds.ALL_STATES)

        # The conductor's side of the split: judged from this payload alone.
        ok, reason = creds.auth_ok_from_health(json.loads(body), 3600)
        self.assertTrue(ok, reason)

        # And the whole rendered body, swept — a health payload is the surface most likely to
        # be pasted into a chat window.
        self.assertNotIn(secret, body)
        self.assertNotIn(secret[:16], body)
        self.assertNotIn("refreshToken", body)

    def test_health_says_sessions_are_unavailable_when_the_module_is_absent(self):
        """A jobs-only runner (no tmux — D-20/OQ9) still answers, and says why."""
        saved = api.sessions_module
        api.sessions_module = lambda: None
        self.addCleanup(setattr, api, "sessions_module", saved)
        _ctx, host, port = self.start()
        _status, _headers, body = raw_request(host, port, "GET", "/api/health")
        self.assertFalse(json.loads(body)["sessions"]["available"])


# ----- /api/bus and the offset header ---------------------------------------


class BusRoute(ApiTestCase):
    def seed(self, count):
        for i in range(count):
            self.append(self.line("runner/testrunner", "runner-health",
                                  msg="line %d" % i))
        return bus.size()

    def test_offset_header_names_the_true_start_of_the_body(self):
        size = self.seed(3)
        _ctx, host, port = self.start()
        status, headers, body = raw_request(host, port, "GET", "/api/bus?from=0")
        self.assertEqual(200, status)
        self.assertEqual("0", headers[transport.OFFSET_HEADER.lower()])
        self.assertEqual(size, len(body.encode("utf-8")))
        self.assertEqual(str(size), headers["x-fabric-bus-next-offset"])

    def test_a_mid_file_offset_serves_from_exactly_there(self):
        self.seed(3)
        with open(bus.bus_path(), "rb") as f:
            first = f.readline()
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(
            host, port, "GET", "/api/bus?from=%d" % len(first))
        self.assertEqual(str(len(first)), headers[transport.OFFSET_HEADER.lower()])
        self.assertEqual(2, len([l for l in body.splitlines() if l.strip()]))

    def test_the_header_is_right_after_the_far_end_shrinks(self):
        """CONTRACT §16.3, the whole reason the header exists.

        `bus.read_from` resets to 0 when the cursor is past EOF, so a client computing
        `offset + len(text)` would advance its cursor by the length of a **replay**. The
        header states where the bytes really start, and the arithmetic done on it is right.
        """
        big = self.seed(4)
        with open(bus.bus_path(), "rb") as f:
            lines = f.readlines()
        with open(bus.bus_path(), "wb") as f:
            f.write(lines[0])
        small = bus.size()
        self.assertLess(small, big)

        # the server states who it is: the client pins RUNNER_FP and refuses an answer that names nobody
        _ctx, host, port = self.start(api.Context(name="testrunner", bind="127.0.0.1", fingerprint=RUNNER_FP))
        _status, headers, body = raw_request(host, port, "GET", "/api/bus?from=%d" % big)
        served = int(headers[transport.OFFSET_HEADER.lower()])
        self.assertEqual(0, served, "a past-EOF read replays from 0 and must say so")
        self.assertEqual(small, served + len(body.encode("utf-8")))
        self.assertEqual(1, len([l for l in body.splitlines() if l.strip()]))

        # And through the real client, because this header is federation's ONLY signal that
        # the origin's file was truncated: a served offset below its own cursor is what stops
        # the mirror instead of stamping replayed content with fresh offsets (§16.3, §16.9).
        # The client presents its per-node credential (`peer-creds/<RUNNER_FP>`), as a
        # co-located caller must now that loopback confers no identity.
        peer = {"name": "self", "host": host, "port": port, "fingerprint": RUNNER_FP}
        _text, new_offset = transport.fetch_since(peer, big)
        self.assertLess(new_offset, big,
                        "the client's cursor must move BACKWARDS after a shrink, which is the "
                        "shrink signal; computing offset + len(text) would move it forwards "
                        "by the length of a replay")
        self.assertEqual(small, new_offset)

    def test_transport_fetch_since_agrees_with_this_route(self):
        """The client half and the server half, exercised against each other over loopback.

        `fetch_since` is W1-D's and reads the header this route sends; running the pair means
        a change to either side that broke the contract between them fails here rather than
        during the first proof.
        """
        size = self.seed(3)
        _ctx, host, port = self.start(api.Context(name="testrunner", fingerprint=RUNNER_FP,
                                                  bind="127.0.0.1"))
        # Per-node, not the shared token: a legacy hit (even over loopback, since 2026-11-27)
        # leaves a `legacy-auth` line on the very bus this test measures.
        peer = {"name": "self", "host": host, "port": port, "fingerprint": RUNNER_FP}
        text, new_offset = transport.fetch_since(peer, 0)
        self.assertEqual(size, new_offset)
        self.assertEqual(3, len([l for l in text.splitlines() if l.strip()]))
        # And past EOF: the cursor must land on the true size, not on size + replay.
        text, new_offset = transport.fetch_since(peer, size + 10000)
        self.assertEqual(size, new_offset)

    def test_a_half_written_trailing_line_is_not_served(self):
        self.seed(1)
        with open(bus.bus_path(), "a", encoding="utf-8") as f:
            f.write('{"ts": 1, "session": "runner/x", "state": "runner-heal')
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(host, port, "GET", "/api/bus?from=0")
        self.assertTrue(body.endswith("\n"))
        self.assertEqual(1, len(body.splitlines()))
        self.assertEqual("0", headers[transport.OFFSET_HEADER.lower()])

    def test_a_missing_bus_serves_an_empty_body_rather_than_failing(self):
        _ctx, host, port = self.start()
        status, headers, body = raw_request(host, port, "GET", "/api/bus?from=99")
        self.assertEqual(200, status)
        self.assertEqual("", body)
        self.assertEqual("0", headers[transport.OFFSET_HEADER.lower()])


# ----- /events --------------------------------------------------------------


class Sse(ApiTestCase):
    def test_ids_are_byte_offsets_and_last_event_id_resumes_exactly(self):
        """§10.1: `id:` is the byte offset, so a reconnect with `Last-Event-ID` resumes.

        The id is the offset of the END of the line just delivered, which is what makes it a
        resume point rather than a re-read point — the same rule `cockpitd` uses, so a cockpit
        watching a conductor and a runner has one notion of position and not two.
        """
        for i in range(3):
            self.append(self.line("runner/testrunner", "runner-health", msg="ev %d" % i))
        with open(bus.bus_path(), "rb") as f:
            raw_lines = f.readlines()
        ends = []
        total = 0
        for raw in raw_lines:
            total += len(raw)
            ends.append(total)

        _ctx, host, port = self.start()
        _status, headers, body = raw_request(
            host, port, "GET", "/events?from=0", read_all=False,
            until=lambda text: text.count("data:") >= 3)
        self.assertEqual("0", headers["x-fabric-bus-offset"])
        ids_seen = [int(l.split(":", 1)[1].strip())
                    for l in body.splitlines() if l.startswith("id:")]
        self.assertEqual(ends, ids_seen)

        # Reconnect at the first id: exactly the two later events, and not the first again.
        _status, _headers, body2 = raw_request(
            host, port, "GET", "/events?from=0", read_all=False,
            headers={"Last-Event-ID": str(ends[0])},
            until=lambda text: text.count("data:") >= 2)
        data = [l[len("data: "):] for l in body2.splitlines() if l.startswith("data:")]
        self.assertEqual(2, len(data))
        self.assertEqual("ev 1", json.loads(data[0])["msg"])
        self.assertEqual("ev 2", json.loads(data[1])["msg"])

    def test_last_event_id_beats_the_from_parameter(self):
        """A browser `EventSource` reconnects to the same URL and can only say where it got
        to in the header, so the header has to win or every reconnect replays."""
        for i in range(2):
            self.append(self.line("runner/testrunner", "runner-health", msg="ev %d" % i))
        size = bus.size()
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(
            host, port, "GET", "/events?from=0", read_all=False,
            headers={"Last-Event-ID": str(size)},
            until=lambda text: ": open" in text)
        self.assertEqual(str(size), headers["x-fabric-bus-offset"])
        self.assertNotIn("data:", body)

    def test_a_live_append_is_delivered_to_an_open_stream(self):
        _ctx, host, port = self.start()
        appended = threading.Timer(
            0.4, lambda: bus.append(self.line("runner/testrunner", "runner-health",
                                              msg="later")))
        appended.start()
        self.addCleanup(appended.cancel)
        _status, _headers, body = raw_request(
            host, port, "GET", "/events", read_all=False, timeout=6.0,
            until=lambda text: "data:" in text)
        self.assertIn('"later"', body)

    def test_the_default_start_is_the_end_of_the_bus(self):
        self.append(self.line("runner/testrunner", "runner-health", msg="history"))
        size = bus.size()
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(
            host, port, "GET", "/events", read_all=False,
            until=lambda text: ": open" in text)
        self.assertEqual(str(size), headers["x-fabric-bus-offset"])
        self.assertNotIn("history", body)


# ----- jobs -----------------------------------------------------------------


class Jobs(ApiTestCase):
    def make_job(self, job_id, done=None, spec=None, log=""):
        claim.claim(job_id, {"job_id": job_id, "pid": 4242, "pid_start": "9999",
                             "started_at": now(), "worktree": claim.worktree_path(job_id),
                             "assignee": {"name": "testrunner"}, "spec_sha256": "0" * 64})
        claim.record_child(job_id, 4242, "9999")
        if spec is not None:
            from galaxybrain import runner as runner_mod
            runner_mod.write_json_private(api.spec_path(job_id), spec)
        if log:
            # Logs are byte streams.  Avoid Windows text-mode newline translation so
            # byte offsets and sizes exercise the same contract on every platform.
            with open(claim.log_path(job_id), "wb") as f:
                f.write(log.encode("utf-8"))
        if done is not None:
            claim.write_done(job_id, done)

    def test_jobs_are_listed_newest_first(self):
        self.make_job(JOB_A, done={"outcome": "done", "exit_code": 0})
        self.make_job(JOB_B)
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/jobs")
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(2, payload["count"])
        self.assertEqual([JOB_B, JOB_A], [row["job_id"] for row in payload["jobs"]])
        self.assertEqual("running", payload["jobs"][0]["state"])
        self.assertEqual("done", payload["jobs"][1]["state"])

    def test_a_refused_job_with_no_claim_still_appears(self):
        """A `needs:` refusal never creates a claim, so a claim-only scan would hide exactly
        the jobs whose absence is hardest to explain afterwards."""
        claim.write_done(JOB_A, {"outcome": "refused", "reason": "missing credential",
                                 "credential": "ORCHARD_API_KEY"})
        _ctx, host, port = self.start()
        _status, _headers, body = raw_request(host, port, "GET", "/api/jobs")
        rows = json.loads(body)["jobs"]
        self.assertEqual(1, len(rows))
        self.assertEqual("refused", rows[0]["state"])

    def test_one_job_carries_spec_claim_child_result_and_log_size(self):
        spec = {"job_id": JOB_A, "requester": "conductor", "artifact": "out.txt"}
        self.make_job(JOB_A, done={"outcome": "done", "exit_code": 0,
                                   "artifact": "out.txt", "artifact_sha256": "ab" * 32},
                      spec=spec, log="hello log\n")
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/jobs/" + JOB_A)
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(spec, payload["spec"])
        self.assertEqual(4242, payload["claim"]["pid"])
        self.assertEqual("9999", payload["child"]["pid_start"])
        self.assertEqual("done", payload["result"]["outcome"])
        self.assertEqual(len("hello log\n"), payload["log"]["bytes"])

    def test_an_absent_log_is_absent_never_zero(self):
        """katra 2026-09-28: a missing log and an empty one both read 0. Absent is null + absent."""
        self.make_job(JOB_A)                      # no log file written
        row = api.job_summary(JOB_A)
        self.assertIsNone(row["log_bytes"])
        self.assertEqual("absent", row["log_state"])
        payload = api.job_payload(JOB_A)
        self.assertIsNone(payload["log"]["bytes"])
        self.assertEqual("absent", payload["log"]["state"])

    def test_an_empty_log_is_a_measured_zero(self):
        """The negative control for the absent case: a file that exists and is empty is 0."""
        self.make_job(JOB_A)
        open(claim.log_path(JOB_A), "wb").close()
        row = api.job_summary(JOB_A)
        self.assertEqual(0, row["log_bytes"])
        self.assertEqual("measured", row["log_state"])
        self.assertEqual("measured", api.job_payload(JOB_A)["log"]["state"])

    def test_an_unreadable_log_is_unreadable_not_absent(self):
        self.make_job(JOB_A, log="hello\n")
        real = os.path.getsize
        log = claim.log_path(JOB_A)

        def denied(path):
            if os.path.abspath(path) == os.path.abspath(log):
                raise PermissionError(13, "Permission denied", path)
            return real(path)
        os.path.getsize = denied
        try:
            row = api.job_summary(JOB_A)
            payload = api.job_payload(JOB_A)
        finally:
            os.path.getsize = real
        self.assertIsNone(row["log_bytes"])
        self.assertEqual("unreadable", row["log_state"])
        self.assertEqual("unreadable", payload["log"]["state"])
        # ...and the control: the same log, measured, is its size.
        self.assertEqual(len("hello\n"), api.job_summary(JOB_A)["log_bytes"])

    def test_an_unknown_job_is_404(self):
        _ctx, host, port = self.start()
        status, _headers, _body = raw_request(host, port, "GET",
                                              "/api/jobs/20260101-000000-ffffff")
        self.assertEqual(404, status)

    def test_an_unsafe_job_id_is_refused_not_sanitized(self):
        """A path-escaping id is refused rather than cleaned: a "safe" rewrite produces a
        record under a name nobody can find again (claim._safe_job_id)."""
        _ctx, host, port = self.start()
        status, _headers, _body = raw_request(host, port, "GET", "/api/jobs/..")
        self.assertEqual(400, status)

    def test_the_log_is_served_by_byte_offset(self):
        self.make_job(JOB_A, log="line one\nline two\n")
        _ctx, host, port = self.start()
        status, headers, body = raw_request(host, port, "GET",
                                            "/api/jobs/%s/log?from=0" % JOB_A)
        self.assertEqual(200, status)
        self.assertEqual("line one\nline two\n", body)
        self.assertEqual("0", headers["x-fabric-log-offset"])
        self.assertEqual(str(len(body)), headers["x-fabric-log-size"])
        _status, headers, body = raw_request(host, port, "GET",
                                             "/api/jobs/%s/log?from=9" % JOB_A)
        self.assertEqual("line two\n", body)
        self.assertEqual("9", headers["x-fabric-log-offset"])

    def test_a_log_offset_past_eof_replays_from_zero_and_says_so(self):
        self.make_job(JOB_A, log="abc\n")
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(host, port, "GET",
                                             "/api/jobs/%s/log?from=9999" % JOB_A)
        self.assertEqual("0", headers["x-fabric-log-offset"])
        self.assertEqual("abc\n", body)

    def test_the_log_next_offset_counts_raw_bytes_not_replacement_characters(self):
        """A child can print anything, and `decode(errors="replace")` turns one bad byte into
        a three-byte U+FFFD. A next-offset computed from the decoded text would drift the
        reader's cursor permanently, further with every bad byte — so it counts raw bytes."""
        self.make_job(JOB_A)
        with open(claim.log_path(JOB_A), "wb") as f:
            f.write(b"ok\xff\n")
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(host, port, "GET",
                                             "/api/jobs/%s/log?from=0" % JOB_A)
        self.assertEqual("4", headers["x-fabric-log-size"])
        self.assertEqual("4", headers["x-fabric-log-next-offset"],
                         "the cursor must count the file's bytes, not the decoded string's")
        self.assertIn("�", body)
        self.assertEqual(6, len(body.encode("utf-8")), "the decoded body really is longer")

    def test_a_job_with_no_log_is_404(self):
        self.make_job(JOB_A)
        _ctx, host, port = self.start()
        status, _headers, _body = raw_request(host, port, "GET",
                                              "/api/jobs/%s/log" % JOB_A)
        self.assertEqual(404, status)


# ----- sessions (W2-C's module, tested against CONTRACT §11's signatures) ----


# ----- GET /api/job-bodies/<digest> (argv cap; review R1, C6) ------------


class _BodyHandler(api.RunnerHandler):
    """No socket: records what `do_GET` would have sent, JSON or raw bytes."""

    def __init__(self, peer, path, headers=None, ctx=None):
        self.client_address = (peer, 41234)
        self.headers = dict(headers or {})
        self.ctx = ctx if ctx is not None else api.Context(name="conductor",
                                                           fingerprint=FP_SELF)
        self.path = path
        self.answers = []

    def _json(self, payload, code=200, headers=()):
        self.answers.append((code, payload))

    def _text(self, text, code=200, headers=(), content_type=None):
        self.answers.append((code, text))

    def _query(self):
        return {}


FP_SELF = "SHA256:" + "S" * 43
FP_A = "SHA256:" + "A" * 43
FP_B = "SHA256:" + "B" * 43
SECRET_A = "a1" * 32
SECRET_B = "b2" * 32
REF_SHA = "4f2c1d8a9b3e5f7061c2d4e6f8a0b2c4d6e8f012"


def _hash(secret):
    import hashlib
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()


class RemoteSendTextRoute(ApiTestCase):
    """`/api/remote-send-text/<rid>` (the default-on ruling of 2026-12-08: a request's text never travels on a bus): conductor
    only, per-node credentials only, and only to the runner the request names, while it is fresh and the kill file is absent.
    Every refusal is the same 404 or the transport's 401."""

    RID = "0123456789abcdef"

    def setUp(self):
        ApiTestCase.setUp(self)
        for key in ("GB_CONDUCTOR", "FABRIC_CONDUCTOR"):
            self._saved.setdefault(key, os.environ.get(key))
            os.environ.pop(key, None)
        for fp, name, secret in ((FP_A, "pi-1", SECRET_A), (FP_B, "pi-2", SECRET_B)):
            with open(transport.admitted_path(), "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (fp, name))
            transport.accept_peer_token(name, _hash(secret), role="runner")
        from galaxybrain import remotesig
        import time as _t
        self.rs = remotesig
        self.assertEqual("", remotesig.store_text(self.tmp, self.RID, "PI-1", "type this", int(_t.time())))

    def get(self, rid=None, secret=None):
        headers = {"Authorization": "Bearer %s" % secret} if secret else {}
        handler = _BodyHandler("192.0.2.50", "/api/remote-send-text/%s" % (rid or self.RID), headers)
        handler.do_GET()
        return handler.answers[0]

    def test_the_named_runner_gets_the_text(self):
        self.assertEqual((200, {"rid": self.RID, "text": "type this"}), self.get(secret=SECRET_A))

    def test_another_runner_gets_404(self):
        self.assertEqual(404, self.get(secret=SECRET_B)[0])

    def test_the_legacy_token_and_no_credential_are_refused(self):
        token = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()
        self.assertEqual(401, self.get(secret=token)[0])
        self.assertEqual(401, self.get()[0])

    def test_the_kill_file_closes_it(self):
        open(os.path.join(self.tmp, self.rs.OFF_FILE), "w").close()
        self.assertEqual(404, self.get(secret=SECRET_A)[0])

    def test_a_runner_serves_nothing(self):
        with open(transport.conductor_path(), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(404, self.get(secret=SECRET_A)[0])

    def test_a_stale_missing_or_malformed_request_is_404(self):
        import json as _j
        path = self.rs.text_path(self.tmp, self.RID)
        rec = _j.load(open(path))
        rec["ts"] -= self.rs.TEXT_TTL + 5
        with open(path, "w") as f:
            _j.dump(rec, f)
        self.assertEqual(404, self.get(secret=SECRET_A)[0], "stale")
        self.assertEqual(404, self.get(rid="fedcba9876543210", secret=SECRET_A)[0], "missing")
        self.assertEqual(404, self.get(rid="../etc", secret=SECRET_A)[0], "malformed")

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_record_others_can_read_is_not_served(self):
        os.chmod(self.rs.text_path(self.tmp, self.RID), 0o644)
        self.assertEqual(404, self.get(secret=SECRET_A)[0])

    def test_a_runner_credential_may_call_it_and_the_legacy_list_does_not_hold_it(self):
        self.assertIn("/api/remote-send-text/<rid>", api.RUNNER_PATHS)
        route = [r for r in api.ROUTES if r.path == "/api/remote-send-text/<rid>"][0]
        self.assertFalse(route.legacy)
        self.assertEqual(("GET",), route.methods)


class JobBodyRoute(ApiTestCase):
    """The route is GET-only (GetOnlyInvariant walks it), conductor-only, closed to the legacy
    token, and serves a body ONLY to the assignee of a live job carrying it — 404 for
    everything else, so it cannot be used to probe which shas exist (review R1)."""

    def setUp(self):
        ApiTestCase.setUp(self)
        for key in ("GB_CONDUCTOR", "FABRIC_CONDUCTOR"):
            self._saved.setdefault(key, os.environ.get(key))
            os.environ.pop(key, None)
        api._EVENT_LAST.clear()
        for fp, name, secret in ((FP_A, "pi-1", SECRET_A), (FP_B, "pi-2", SECRET_B)):
            with open(transport.admitted_path(), "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (fp, name))
            transport.accept_peer_token(name, _hash(secret), role="runner")

    def dispatch_body(self, job_id=JOB_A, fingerprint=FP_A, argv=None):
        from galaxybrain import events, jobbodies, spec as spec_mod
        ref, raw = spec_mod.command_ref_for(argv or ["x"] * 3000)
        jobbodies.write_body(raw)
        jobbodies.write_ref(ref["sha256"], job_id, fingerprint, bus.size())
        payload = {"version": 1, "job_id": job_id, "requester": "conductor",
                   "assignee": {"name": "pi", "fingerprint": fingerprint}, "repo": "/r",
                   "ref": REF_SHA, "prompt": "", "prompt_file": "", "command_ref": ref,
                   "selectors": {}, "requires": [], "needs": [], "artifact": "o.txt",
                   "timeout_s": 60, "restart": "never", "agent": ""}
        self.append(events.job_event("job-queued", job_id, payload, "q", "conductor"))
        return ref["sha256"], raw

    def get(self, digest, secret=None, peer="192.0.2.50", ctx=None):
        headers = {"Authorization": "Bearer %s" % secret} if secret else {}
        handler = _BodyHandler(peer, "/api/job-bodies/%s" % digest, headers, ctx)
        handler.do_GET()
        return handler.answers[0]

    def test_the_assignee_of_a_live_job_gets_the_exact_bytes(self):
        digest, raw = self.dispatch_body()
        code, body = self.get(digest, SECRET_A)
        self.assertEqual(200, code)
        self.assertEqual(raw, body)

    def test_an_authenticated_peer_that_is_not_the_assignee_gets_404(self):
        digest, _raw = self.dispatch_body()
        self.assertEqual(404, self.get(digest, SECRET_B)[0])

    def test_the_assignee_of_a_finished_job_gets_404(self):
        from galaxybrain import events
        digest, _raw = self.dispatch_body()
        self.append(events.job_event("job-done", JOB_A, {"exit_code": 0}, "done", "runner/pi"))
        self.assertEqual(404, self.get(digest, SECRET_A)[0])

    def test_the_assignee_of_an_absent_job_gets_404(self):
        from galaxybrain import jobbodies, spec as spec_mod
        ref, raw = spec_mod.command_ref_for(["y"] * 3000)
        jobbodies.write_body(raw)
        self.assertEqual(404, self.get(ref["sha256"], SECRET_A)[0])
        self.assertEqual(404, self.get("cd" * 32, SECRET_A)[0])

    def test_the_404s_are_indistinguishable(self):
        from galaxybrain import events
        digest, _raw = self.dispatch_body()
        not_assignee = self.get(digest, SECRET_B)
        unknown = self.get("cd" * 32, SECRET_A)
        bad = self.get("..", SECRET_A)
        self.append(events.job_event("job-done", JOB_A, {}, "done", "runner/pi"))
        finished = self.get(digest, SECRET_A)
        self.assertEqual(not_assignee, unknown)
        self.assertEqual(unknown, finished)
        self.assertEqual(unknown, bad)

    def test_the_legacy_shared_token_is_refused(self):
        digest, _raw = self.dispatch_body()
        token = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()
        self.assertEqual(401, self.get(digest, token)[0])

    def test_an_unauthenticated_peer_is_refused(self):
        digest, _raw = self.dispatch_body()
        self.assertEqual(401, self.get(digest)[0])

    def test_a_runner_credential_may_call_it(self):
        self.assertIn("/api/job-bodies/<digest>", api.RUNNER_PATHS)
        route = [r for r in api.ROUTES if r.path == "/api/job-bodies/<digest>"][0]
        self.assertFalse(route.legacy)
        self.assertEqual(("GET",), route.methods)

    def test_a_machine_that_is_not_the_conductor_serves_nothing(self):
        digest, _raw = self.dispatch_body()
        with open(transport.conductor_path(), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(404, self.get(digest, SECRET_A)[0])

    def test_a_digest_that_is_not_64_hex_is_404_and_touches_no_file(self):
        from galaxybrain import jobbodies
        from unittest import mock

        def forbidden(*_a, **_k):
            raise AssertionError("a malformed digest reached the filesystem")
        with mock.patch.object(jobbodies, "read_body", forbidden), \
                mock.patch.object(jobbodies, "assignee_may_read", forbidden), \
                mock.patch.object(jobbodies, "refs_for", forbidden), \
                mock.patch.object(jobbodies, "dir_problem", forbidden), \
                mock.patch.object(jobbodies, "body_path", forbidden), \
                mock.patch.object(api.transport, "conductor_path", forbidden):
            for bad in ("..", "%2e%2e", "AB" * 32, "ab" * 31, "ab" * 33, "g" * 64,
                        "ab" * 32 + ".json"):
                self.assertEqual(404, self.get(bad, SECRET_A)[0], bad)

    def test_a_bare_loopback_caller_has_no_identity_unless_it_presents_a_credential(self):
        """Review R5: a bare loopback caller is NOBODY on this route, even for this machine's
        own jobs (the standard 404). The local runner reads the store file instead (review C6),
        and a co-located runner presents its own bearer over loopback."""
        # Since the loopback-no-identity rebase (review R5 on c1763b5) the identity guard refuses
        # a bare loopback caller with 401 before the route runs, so it never reaches the route's
        # uniform 404 through an empty `_caller_fingerprint`.
        digest, raw = self.dispatch_body(fingerprint=FP_SELF)
        self.assertEqual(401, self.get(digest, peer="127.0.0.1")[0])
        digest_a, raw_a = self.dispatch_body(job_id=JOB_B, fingerprint=FP_A, argv=["y"] * 3000)
        self.assertEqual(401, self.get(digest_a, peer="127.0.0.1")[0])
        self.assertEqual((200, raw_a), self.get(digest_a, SECRET_A, peer="127.0.0.1"))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_loose_store_file_is_not_served(self):
        """Review R4 on the serving side: a body file that is not 0600 is refused, as 404."""
        from galaxybrain import jobbodies
        digest, _raw = self.dispatch_body()
        os.chmod(jobbodies.body_path(digest), 0o644)
        self.assertEqual(404, self.get(digest, SECRET_A)[0])


class FakeSessions(object):
    """A stand-in for `galaxybrain.sessions`, written to CONTRACT §11's signatures.

    Two reasons it exists even though the real module has landed. First, the route must work
    on a runner that has **no** sessions module at all — a Windows jobs-only shape has no
    tmux (D-20/OQ9) — and that branch cannot be reached with the real module importable.
    Second, the fake can hold a wrapped ring buffer with a non-zero base offset on demand,
    which is what pins the offset-header arithmetic; the real buffer only wraps under load.

    `read_stream`'s `new_offset` is authoritative and does NOT count the in-band gap notice,
    exactly as the real module documents. That asymmetry is the thing being tested.

    `grow` makes the session **chatty**: every read appends more output, so the stream loop
    always has something to write. The default is a session that prints once and then goes
    quiet forever, which is the case where a departed client can only be noticed without
    writing (see `_client_gone`). Both shapes are needed — one detach path is a failing write,
    the other is an EOF check, and neither implies the other.
    """

    GAP = "[fabric] stream gap: %d bytes dropped before offset %d; resuming at %d\n"

    def __init__(self, buffer="first chunk\n", base=0, grow=None):
        self.buffer = buffer
        self.base = base
        self.grow = grow
        self.calls = []

    def list_sessions(self):
        return [{"name": "orchard", "kind": "pinned", "tmux": "orchard"}]

    def stream_path(self, name):
        return "/dev/null"

    def stream_bounds(self, name):
        return self.base, self.base + len(self.buffer.encode("utf-8"))

    def read_stream(self, name, offset):
        self.calls.append((name, offset))
        if name != "orchard":
            raise KeyError(name)
        data = self.buffer.encode("utf-8")
        base, end = self.base, self.base + len(data)
        offset = max(0, int(offset))
        notice = ""
        if offset < base or offset > end:
            notice = self.GAP % (max(0, base - offset), offset, base)
            offset = base
        served = notice + data[offset - base:].decode("utf-8")
        if self.grow:
            # After the answer, not before: `new_offset` must describe what was just returned.
            self.buffer += self.grow
        return served, end

    def attach_hint(self, runner, name):
        return "ssh -t %s tmux attach -t %s" % (runner, name)


class _DeadPipe(object):
    """A `wfile` whose every write fails — a peer that left before it was written to.

    `closed`/`close()` exist because `socketserver` flushes and closes the handler's `wfile`
    after the request; a stub without them would fail the test on the teardown path instead of
    on the thing being asked about.
    """

    def __init__(self):
        self.closed = False

    def write(self, data):
        raise BrokenPipeError("peer gone before the first chunk")

    def flush(self):
        pass

    def close(self):
        self.closed = True


def dead_pipe_handler():
    """A `RunnerHandler` whose client vanishes between the headers and the first body write.

    That gap is the narrowest window in the stream route and the one where a lost detach can
    never be corrected: no later write, poll or reconnect on that stream happens at all.
    Reached through `api.serve`'s own `handler_cls`, so the server is the real one.
    """

    class Handler(api.RunnerHandler):
        def end_headers(self):
            api.RunnerHandler.end_headers(self)
            self.wfile.flush()
            self.wfile = _DeadPipe()

    return Handler


class SessionRoutes(ApiTestCase):
    def hide_sessions(self):
        """Make the routes see a runner with no sessions module, whatever is installed.

        Patches `api.sessions_module` rather than mangling `sys.modules`, because the thing
        being tested is the route's behaviour when the module is absent — a real deployment
        (Windows, jobs-only, no tmux) and not merely a mid-build state.
        """
        saved = api.sessions_module
        api.sessions_module = lambda: None
        self.addCleanup(setattr, api, "sessions_module", saved)

    def install(self, **kwargs):
        fake = FakeSessions(**kwargs)
        module = types.ModuleType("galaxybrain.sessions")
        for attr in ("list_sessions", "stream_path", "stream_bounds", "read_stream",
                     "attach_hint"):
            setattr(module, attr, getattr(fake, attr))
        saved_module = sys.modules.get("galaxybrain.sessions")
        saved_attr = getattr(galaxybrain, "sessions", None)
        sys.modules["galaxybrain.sessions"] = module
        galaxybrain.sessions = module

        def _restore():
            if saved_module is None:
                sys.modules.pop("galaxybrain.sessions", None)
            else:
                sys.modules["galaxybrain.sessions"] = saved_module
            if saved_attr is None:
                try:
                    delattr(galaxybrain, "sessions")
                except AttributeError:
                    pass
            else:
                galaxybrain.sessions = saved_attr
        self.addCleanup(_restore)
        return fake

    def open_stream_socket(self, host, port, path, until, timeout=5.0):
        """`(socket, body_so_far)` for a stream the TEST closes, not the daemon.

        `raw_request` closes its socket in its own `finally` and returns nothing to hold, so a
        test that needs the client to *vanish while the server keeps serving* cannot use it.
        That distinction is the whole point of the detach tests below: ending a stream with
        `ctx.stop.set()` proves only that a shutting-down daemon stops, which would pass even
        if the handler could never notice a departed reader.
        """
        sock = socket.create_connection((host, port), timeout=timeout)
        self.addCleanup(sock.close)                       # close() is idempotent
        sock.sendall(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nAuthorization: Bearer %s\r\n\r\n"
                      % (path, host, port, _DEFAULT_BEARER["value"])).encode("utf-8"))
        seen = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                block = sock.recv(65536)
            except socket.timeout:
                break
            if not block:
                break
            seen += block
            _head, sep, tail = seen.partition(b"\r\n\r\n")
            if sep and until(tail.decode("utf-8", "replace")):
                break
        return sock, seen.decode("utf-8", "replace")

    def detached_events(self):
        return [ev for ev in self.bus_lines()
                if ev and ev.get("state") == "session-detached"]

    def wait_for_detach(self, timeout=5.0):
        """Seconds waited until `session-detached` appeared, or None if it never did.

        Returns the measurement rather than a bool because "eventually" is not the claim — the
        defect being guarded was an *unbounded* wait, so the number is the assertion.
        """
        started = time.time()
        while time.time() - started < timeout:
            if self.detached_events():
                return time.time() - started
            time.sleep(0.02)
        return None

    def extra_threads(self, before):
        return [t for t in threading.enumerate() if t not in before and t.is_alive()]

    def wait_for_handler_exit(self, before, timeout=5.0):
        """True once no thread started since `before` is still alive.

        The leak is the other half of the defect: without an EOF check the handler for an idle
        session blocks in its poll loop forever, so the connection and one thread per departed
        observer are never reclaimed. A detach event with a surviving thread would be a lie.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.extra_threads(before):
                return True
            time.sleep(0.02)
        return False

    def test_both_session_routes_are_503_when_the_module_is_absent(self):
        self.hide_sessions()
        _ctx, host, port = self.start()
        for path in ("/api/sessions", "/api/sessions/orchard/stream"):
            status, _headers, body = raw_request(host, port, "GET", path)
            self.assertEqual(503, status, path)
            self.assertIn("sessions", json.loads(body)["error"])

    def test_the_absent_module_still_answers_GET_only(self):
        """A jobs-only runner refuses a POST for the same reason a full one does."""
        self.hide_sessions()
        _ctx, host, port = self.start()
        status, headers, _body = raw_request(host, port, "POST", "/api/sessions")
        self.assertEqual(405, status)
        self.assertIn("GET", headers.get("allow", ""))

    def test_the_offset_header_is_not_computed_from_the_body_when_the_buffer_wrapped(self):
        """The gap notice is in the body but is not buffer content, so
        `next_offset - len(body)` is the wrong served offset — and a reader that used it would
        re-read bytes it already had. The header reports the resumed offset instead."""
        self.install(buffer="tail bytes\n", base=500)
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(
            host, port, "GET", "/api/sessions/orchard/stream?from=100",
            read_all=False, until=lambda text: "tail bytes" in text)
        self.assertIn("stream gap", body)
        self.assertEqual("500", headers["x-fabric-stream-offset"])
        self.assertEqual(str(500 + len("tail bytes\n")),
                         headers["x-fabric-stream-next-offset"])
        self.assertEqual("500", headers["x-fabric-stream-base"])
        self.assertNotEqual(
            str(500 + len("tail bytes\n") - len(body.encode("utf-8"))),
            headers["x-fabric-stream-offset"],
            "the served offset must not be recomputed from the body")

    def test_the_real_sessions_module_serves_a_hand_made_record(self):
        """The route against W2-C's actual `read_stream`, with no tmux involved.

        `sessions.read_stream` needs only a record file and a buffer file, both of which live
        under `state_home()/sessions` — so this exercises the real byte-offset contract
        between the two modules without a tmux server, which is the part a fake cannot prove.
        """
        real = api.sessions_module()
        if real is None:
            self.skipTest("galaxybrain.sessions is not installed")
        try:
            real._write_record({"name": "orchard", "runner": "testrunner",
                                "kind": "pinned", "created_at": now(),
                                "tmux": "orchard"})
        except Exception as exc:                                   # noqa: BLE001
            self.skipTest("sessions record shape changed: %r" % (exc,))
        with open(real.stream_path("orchard"), "wb") as f:
            f.write(b"real output\n")
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/sessions")
        self.assertEqual(200, status)
        self.assertIn("orchard", [row.get("name") for row in json.loads(body)["sessions"]])
        status, headers, body = raw_request(
            host, port, "GET", "/api/sessions/orchard/stream?from=0",
            read_all=False, until=lambda text: "real output" in text)
        self.assertEqual(200, status)
        self.assertEqual("real output\n", body)
        self.assertEqual("0", headers["x-fabric-stream-offset"])
        self.assertEqual(str(len("real output\n")),
                         headers["x-fabric-stream-next-offset"])

    def test_sessions_are_listed_when_the_module_is_present(self):
        self.install()
        _ctx, host, port = self.start()
        status, _headers, body = raw_request(host, port, "GET", "/api/sessions")
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(1, payload["count"])
        self.assertEqual("orchard", payload["sessions"][0]["name"])

    def test_the_stream_serves_from_an_offset_and_names_where_it_started(self):
        self.install()
        _ctx, host, port = self.start()
        _status, headers, body = raw_request(
            host, port, "GET", "/api/sessions/orchard/stream?from=6",
            read_all=False, until=lambda text: "chunk" in text)
        self.assertEqual("6", headers["x-fabric-stream-offset"])
        self.assertEqual("chunk\n", body)

    def test_opening_and_closing_the_stream_emits_attach_then_detach(self):
        """CONTRACT §11: cockpit attach IS opening this route; detach is closing it.

        Observer lifecycle only — nothing in the vocabulary describes input, because no route
        accepts input off-box (CONTRACT §7). The assertions include "no session state other
        than these two", so an input-shaped event cannot appear without failing a test.
        """
        self.install()
        ctx, host, port = self.start()
        raw_request(host, port, "GET", "/api/sessions/orchard/stream",
                    read_all=False, until=lambda text: "first chunk" in text)
        ctx.stop.set()                       # the reader is gone; end the stream
        deadline = time.time() + 5
        states = []
        while time.time() < deadline:
            states = [ev.get("state") for ev in self.bus_lines() if ev]
            if "session-detached" in states:
                break
            time.sleep(0.05)
        self.assertEqual(["session-attached", "session-detached"], states)
        events_seen = [ev for ev in self.bus_lines() if ev]
        attached = events_seen[0]
        self.assertEqual("fsession/testrunner/orchard", attached["session"])
        self.assertEqual("read-only", attached["sess"]["mode"])
        self.assertEqual("loopback", attached["sess"]["observer"])
        self.assertNotIn("input", json.dumps(events_seen))

    def test_an_idle_session_detaches_when_its_client_disconnects(self):
        """The measured defect: `session-detached` could be missed indefinitely.

        The body of this route is **raw pane bytes with no framing**, so it cannot send a
        keepalive to discover a departed client the way `/events` can — any byte injected would
        be read as session output. Before `_client_gone` existed the only detector was a failing
        write, and a session that prints nothing never writes: a chatty session detached about
        2s after its reader left, an idle one never detached at all, and its handler thread
        stayed alive holding the connection.

        `ctx.stop` is deliberately untouched and asserted clear. A detach that arrived because
        the daemon shut down would be worthless as evidence.
        """
        self.install()                    # default: prints one chunk, then silence forever
        ctx, host, port = self.start()
        before = set(threading.enumerate())
        sock, body = self.open_stream_socket(
            host, port, "/api/sessions/orchard/stream",
            until=lambda text: "first chunk" in text)
        self.assertIn("first chunk", body)
        sock.close()
        waited = self.wait_for_detach()
        self.assertIsNotNone(waited, "an idle session never reported session-detached")
        self.assertFalse(ctx.stop.is_set(), "the daemon was still running; the client left")
        self.assertLess(waited, 3.0, "detach must follow the client, not the next print")
        self.assertTrue(self.wait_for_handler_exit(before),
                        "the handler thread outlived the client it was serving")
        self.assertEqual(["session-attached", "session-detached"],
                         [ev.get("state") for ev in self.bus_lines() if ev])

    def test_a_chatty_session_still_detaches_when_its_client_disconnects(self):
        """No regression on the path that always worked: here the failing write finds it."""
        self.install(grow="tick\n")
        ctx, host, port = self.start()
        before = set(threading.enumerate())
        sock, _body = self.open_stream_socket(
            host, port, "/api/sessions/orchard/stream",
            until=lambda text: "tick" in text)
        sock.close()
        waited = self.wait_for_detach()
        self.assertIsNotNone(waited, "a chatty session never reported session-detached")
        self.assertFalse(ctx.stop.is_set())
        self.assertTrue(self.wait_for_handler_exit(before))

    def test_a_client_lost_before_the_first_chunk_still_detaches(self):
        """The earliest possible departure, which is also the least recoverable one.

        Measured on the way in: the first body write raised, the `finally` read an `offset` that
        had not been bound yet, and `UnboundLocalError` took the detach with it — so
        `session-attached` stood alone forever and the cockpit's attach view kept a ghost
        observer that nothing would ever clear.
        """
        self.install()
        ctx, host, port = self.start(handler_cls=dead_pipe_handler())
        raw_request(host, port, "GET", "/api/sessions/orchard/stream", timeout=2.0)
        self.assertIsNotNone(self.wait_for_detach(),
                             "a failed first write lost the detach entirely")
        self.assertFalse(ctx.stop.is_set())
        self.assertEqual(["session-attached", "session-detached"],
                         [ev.get("state") for ev in self.bus_lines() if ev])
        detached = self.detached_events()[0]
        self.assertIn("offset", detached["sess"])

    def test_a_connected_reader_on_an_idle_session_is_not_detached(self):
        """The false-positive direction, which is the worse failure of the two.

        A late detach mislabels the cockpit's "who is watching this"; a wrong one cuts a live
        observer off mid-session. So a reader that is simply quiet — which is every reader of a
        quiet session — must survive many poll ticks, and must still be there to detach
        afterwards, or the check has merely become slow instead of correct.
        """
        self.install()
        ctx, host, port = self.start()
        before = set(threading.enumerate())
        sock, _body = self.open_stream_socket(
            host, port, "/api/sessions/orchard/stream",
            until=lambda text: "first chunk" in text)
        deadline = time.time() + max(2.0, 8 * api.STREAM_POLL_S)
        while time.time() < deadline:
            self.assertEqual([], self.detached_events(),
                             "a connected observer was detached without disconnecting")
            time.sleep(0.05)
        self.assertTrue(self.extra_threads(before),
                        "the handler thread must still be serving the live observer")
        self.assertFalse(ctx.stop.is_set())
        sock.close()
        self.assertIsNotNone(self.wait_for_detach(),
                             "the still-open stream was real and detached when it closed")

    def test_an_unknown_session_is_404(self):
        self.install()
        _ctx, host, port = self.start()
        status, _headers, _body = raw_request(host, port, "GET",
                                              "/api/sessions/nope/stream")
        self.assertEqual(404, status)

    def test_the_stream_route_declares_no_input_parameter(self):
        """A parameter that exists "for later" is the thing CONTRACT §11 forbids."""
        route = [r for r in api.ROUTES if r.path.endswith("/stream")][0]
        self.assertEqual(("name",), route.params)
        with open(api.__file__.replace(".pyc", ".py"), "r", encoding="utf-8") as f:
            source = f.read()
        for banned in ("send_keys", "type_text", '"input"', "'input'"):
            self.assertNotIn(banned, source,
                             "api.py must contain no input surface (CONTRACT §7/§11)")


class ClientGone(ApiTestCase):
    """`RunnerHandler._client_gone` on its own, both answers and both failure modes.

    Over the wire this predicate is only observable through timing, so its four cases are
    pinned directly against a `socketpair`: the handler must say "gone" for a closed peer and
    for a broken socket, and "present" for a quiet peer, for a peer that sent an unexpected
    byte, and when there is no connection object at all.
    """

    def handler(self):
        """A handler instance with nothing wired up.

        `BaseHTTPRequestHandler.__init__` serves an entire request as a side effect of
        construction, so building one normally is not a way to test one predicate. `__new__`
        also proves the `conn is None` branch is reachable rather than defensive decoration.
        """
        return api.RunnerHandler.__new__(api.RunnerHandler)

    def pair(self):
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        return left, right

    def test_no_connection_object_is_not_a_departed_client(self):
        self.assertFalse(self.handler()._client_gone())

    def test_a_quiet_peer_is_still_present(self):
        left, _right = self.pair()
        handler = self.handler()
        handler.connection = left
        self.assertFalse(handler._client_gone())

    def test_a_closed_peer_is_gone(self):
        left, right = self.pair()
        handler = self.handler()
        handler.connection = left
        right.close()
        self.assertTrue(handler._client_gone())

    def test_an_unexpected_byte_is_a_client_talking_out_of_turn(self):
        """`MSG_PEEK` also has to leave it there: this route reads no request body."""
        left, right = self.pair()
        handler = self.handler()
        handler.connection = left
        right.sendall(b"X")
        self.assertFalse(handler._client_gone())
        self.assertEqual(b"X", left.recv(1), "the peek consumed the byte")

    def test_a_socket_error_is_gone_rather_than_an_exception(self):
        """A dead file descriptor must end the stream, not raise out of the poll loop."""
        left, right = self.pair()
        handler = self.handler()
        handler.connection = left
        left.close()
        right.close()
        self.assertTrue(handler._client_gone())


# ----- binding --------------------------------------------------------------


class Binding(ApiTestCase):
    def test_serve_refuses_a_public_or_unspecified_bind_with_no_override(self):
        """CONTRACT §5.1: no flag, no environment variable, no argument overrides this.

        host-a's primary address is a public IP. A daemon that bound `0.0.0.0` there
        would put a job-execution surface on the open internet guarded by one symmetric token
        over cleartext HTTP.
        """
        for addr in ("0.0.0.0", "::", "8.8.8.8", "9.9.9.9", "192.0.2.11"):
            ctx = api.Context(bind=addr)
            self.assertRaises(transport.BindRefused, api.serve, ctx, addr, 0)

    def test_the_context_reports_the_port_actually_bound(self):
        ctx, _host, port = self.start(api.Context(bind="127.0.0.1", port=0))
        self.assertEqual(port, ctx.port)
        self.assertNotEqual(0, ctx.port)


class _BusHandler(_BodyHandler):
    """`/api/bus` with the response headers kept."""

    def _text(self, text, code=200, headers=(), content_type=None):
        self.answers.append((code, dict(headers)))


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen (the conductor's signature)")
class RemoteSendProofOnBusAnswers(ApiTestCase):
    """Finding F1 of the #2 review (8f23ba31): the conductor PROVES remote send is on, to a per-node peer that sent a nonce, with
    its identity's signature over that nonce and its kill epoch. The plain header stays a claim."""

    NONCE = "0f" * 16

    def setUp(self):
        ApiTestCase.setUp(self)
        for key in ("GB_CONDUCTOR", "FABRIC_CONDUCTOR"):
            self._saved.setdefault(key, os.environ.get(key))
            os.environ.pop(key, None)
        with open(transport.admitted_path(), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (FP_A, "pi-1"))
        transport.accept_peer_token("pi-1", _hash(SECRET_A), role="runner")
        from galaxybrain import remotesig
        self.rs = remotesig
        remotesig.reset_proof_limits()                    # each test starts with no proof spent (the limit is per process)
        self.addCleanup(remotesig.reset_proof_limits)
        self.pin = transport.ensure_identity()["fingerprint"]

    def bus(self, secret=SECRET_A, nonce=NONCE):
        headers = {"Authorization": "Bearer %s" % secret}
        if nonce:
            headers[transport.REMOTE_SEND_NONCE_HEADER] = nonce
        handler = _BusHandler("192.0.2.50", "/api/bus", headers)
        handler.do_GET()
        code, out = handler.answers[0]
        self.assertEqual(200, code)
        return out.get(transport.REMOTE_SEND_HEADER), out.get(transport.REMOTE_SEND_PROOF_HEADER)

    def test_a_per_node_peers_nonce_is_answered_with_a_proof_that_verifies(self):
        said, proof = self.bus()
        self.assertEqual("on", said)
        why, doc = self.rs.verify_statement(proof, self.pin, self.NONCE)
        self.assertEqual(("", "on", 0), (why, doc and doc["state"], doc and doc["epoch"]))
        self.assertEqual("stale-proof", self.rs.verify_statement(proof, self.pin, "aa" * 16)[0], "bound to that nonce only")
        self.assertEqual("not-the-conductor", self.rs.verify_statement(proof, FP_B, self.NONCE)[0])

    def test_no_nonce_or_a_malformed_one_gets_the_claim_only(self):
        self.assertEqual(("on", None), self.bus(nonce=""))
        self.assertEqual(("on", None), self.bus(nonce="zz" * 16))
        self.assertEqual(("on", None), self.bus(nonce="0f" * 40))

    def test_the_legacy_token_gets_no_proof(self):
        token = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()
        self.assertIsNone(self.bus(secret=token)[1], "a legacy-token holder could be anyone: nothing is signed for it")

    def test_killed_there_is_no_proof_and_the_epoch_is_carried_once_lifted(self):
        import time as _t
        off = os.path.join(self.tmp, self.rs.OFF_FILE)
        open(off, "w").close()
        before = int(_t.time())
        self.assertEqual(("off", None), self.bus(), "the kill: nothing provable is said")
        os.unlink(off)
        said, proof = self.bus()
        why, doc = self.rs.verify_statement(proof, self.pin, self.NONCE)
        self.assertEqual(("on", ""), (said, why))
        self.assertGreaterEqual(doc["epoch"], before, "every request signed before the kill ended is dead on every runner")

    def test_a_flood_of_nonces_from_one_peer_signs_once_per_window(self):
        """N3: every proof is one ssh-keygen spawn. A peer that sends a fresh nonce on every read gets one signature per
        PROOF_SIGN_MIN_S; the rest of the flood is answered with the claim only."""
        spawned = []
        real = self.rs.sign_statement

        def counting(nonce, epoch, *a, **kw):
            spawned.append(nonce)
            return real(nonce, epoch, *a, **kw)
        saved = self.rs.sign_statement
        self.rs.sign_statement = counting
        self.addCleanup(setattr, self.rs, "sign_statement", saved)
        answers = [self.bus(nonce="%032x" % i) for i in range(1, 41)]
        self.assertEqual(1, len(spawned), "forty reads inside one window cost one signature")
        self.assertEqual(["on"] * 40, [a[0] for a in answers], "the claim is still answered on every read")
        self.assertEqual(1, len([a for a in answers if a[1]]))
        why, _doc = self.rs.verify_statement(answers[0][1], self.pin, "%032x" % 1)
        self.assertEqual("", why, "the one that was signed is a good proof")
        again = self.bus(nonce="%032x" % 1)
        self.assertEqual((answers[0][1], 1), (again[1], len(spawned)), "the same nonce again: the same proof, no new spawn")

    def test_a_runner_proves_nothing(self):
        with open(transport.conductor_path(), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(("on", None), self.bus(), "only the conductor signs the fleet's state")


if __name__ == "__main__":
    unittest.main()
