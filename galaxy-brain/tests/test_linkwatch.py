"""`gb link status` and `gb link watch`. No ssh, socket, HTTP or sleep: every seam is injected."""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import galaxybrain  # noqa: E402
from galaxybrain import api, events, linkcli, links, linkwatch, proc, transport  # noqa: E402

L = {"dir": "L", "listen_port": 18787, "target_host": "127.0.0.1", "target_port": 8787}
R = {"dir": "R", "listen_port": 28787, "target_host": "localhost", "target_port": 8788}


def tunnel(peer="p", forwards=(L, R)):
    return {"peer": peer, "mode": "ssh-tunnel", "ssh": {"host": "far.example", "user": "gb"},
            "forwards": list(forwards)}


REMOTE = {"peer": "p", "mode": "remote-tunnel", "probe_port": 28787}


class Child:
    def __init__(self):
        self.status = None

    def poll(self):
        return self.status


def answer(status=200, ctype="application/json; charset=utf-8", body=None, stated=""):
    """What `linkwatch._http_get` returns; the default is gbd's anonymous health."""
    if body is None:
        body = api.anonymous_health_payload()
    if not isinstance(body, bytes):
        body = json.dumps(body).encode("utf-8")
    return status, ctype, body, stated


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = galaxybrain.redirect_state(self.tmp, os.path.join(self.tmp, "bus.jsonl"))
        self.addCleanup(galaxybrain.restore_env, saved)
        self.t = time.time()
        self.port_open = self.health = True
        self.alive = set()
        self.events = []
        self.accept = True
        self.spawned = {}
        self.starts, self.killed, self.stubborn = {}, [], False
        self.log = io.StringIO()
        err = contextlib.redirect_stderr(self.log)
        err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)
        # `links.up` asks the real process table; pids here are fake.
        patch = mock.patch.object(links, "is_up", lambda peer, state_reader=None: False)
        patch.start()
        self.addCleanup(patch.stop)

    def seams(self):
        return {"connect": lambda port: self.port_open,
                "http_get": lambda port, path, timeout: answer(200 if self.health else 502),
                "pid_alive": lambda pid, start: pid in self.alive}

    def probe(self, decl):
        return linkwatch.probe(decl, **self.seams())

    def declare(self, decl=None, pid=100, alive=True):
        decl = decl or tunnel()
        links.save(decl)
        if decl["mode"] == "ssh-tunnel":
            with open(links.key_path(decl["peer"]), "w") as f:
                f.write("k\n")
            if pid:
                self.pidfile(pid)
                if alive:
                    self.alive.add(pid)
        return decl

    def pidfile(self, pid):
        with open(links.pid_path("p"), "w") as f:
            json.dump({"pid": pid, "start": "s"}, f)

    def spawn(self, argv, log):
        pid = 200 + len(self.spawned)
        self.spawned[pid] = Child()
        self.alive.add(pid)
        return pid, "s"

    def watcher(self):
        def append(ev):
            if self.accept:
                self.events.append(ev)
            return self.accept
        return linkwatch.Watcher(append=append, spawn=self.spawn, popen_of=self.spawned.get,
                                 clock=lambda: self.t, state_reader=self.proc_state,
                                 kill=self.kill, sleep=lambda s: None, **self.seams())

    def proc_state(self, pid):
        if pid in self.alive:
            return proc.PID_ALIVE, self.starts.get(pid, "s")
        return proc.PID_GONE, ""

    def kill(self, pid, sig):
        self.killed.append(pid)
        if not self.stubborn:
            self.alive.discard(pid)

    def run_passes(self, watcher, n=1, gap=60):
        for _ in range(n):
            watcher.run_once()
            self.t += gap

    def kinds(self):
        return [e["state"] for e in self.events]


class Probe(Base):
    def test_up_stale_down(self):
        decl = self.declare()
        self.assertEqual(self.probe(decl), {"peer": "p", "mode": "ssh-tunnel", "process": True,
                                            "listener": True, "http": True, "identity": "unverified",
                                            "state": "up"})
        self.health = False
        self.assertEqual(self.probe(decl)["state"], "stale")
        self.alive.clear()
        self.assertEqual(self.probe(decl)["state"], "stale")     # far-side listener survived
        self.port_open = False
        self.assertEqual(self.probe(decl)["state"], "down")
        self.port_open = self.health = True
        self.assertEqual(self.probe(decl)["state"], "down")      # up needs the process too

    def test_r_only(self):
        decl = self.declare(tunnel(forwards=[R]))
        row = self.probe(decl)
        self.assertEqual((row["state"], row["http"], row["listener"]), ("up", "n/a", "n/a"))
        self.alive.clear()
        self.assertEqual(self.probe(decl)["state"], "down")

    def test_remote_tunnel(self):
        ports = []
        row = linkwatch.probe(REMOTE, connect=lambda p: ports.append(p) or True,
                              http_get=lambda p, path, t: ports.append((p, path, t)) or answer())
        self.assertEqual((row["state"], row["process"]), ("up", "n/a"))
        self.assertEqual(ports, [28787, (28787, "/api/health", 5)])
        self.health = False
        self.assertEqual(self.probe(REMOTE)["state"], "stale")
        self.port_open = False
        self.assertEqual(self.probe(REMOTE)["state"], "down")

    def test_http_error_is_not_up(self):
        def boom(port, path, timeout):
            raise OSError("reset")
        row = linkwatch.probe(REMOTE, connect=lambda p: True, http_get=boom)
        self.assertEqual(row["state"], "stale")

    def test_direct_has_nothing_to_measure(self):
        self.assertEqual(self.probe({"peer": "p", "mode": "direct"})["state"], "n/a")


class HealthBody(Base):
    def row(self, *a, **kw):
        reply = answer(*a, **kw)
        return linkwatch.probe(REMOTE, connect=lambda p: True, http_get=lambda *_: reply)

    def assert_unhealthy(self, *a, **kw):
        row = self.row(*a, **kw)
        self.assertEqual((row["http"], row["state"]), (False, "stale"), (a, kw))

    def test_gbd_shaped_body_is_healthy_and_identity_unverified(self):
        row = self.row()
        self.assertEqual((row["http"], row["state"], row["identity"]), (True, "up", "unverified"))

    def test_a_plain_ok_listener_is_not_healthy(self):
        self.assert_unhealthy(ctype="text/plain", body=b"OK")
        self.assert_unhealthy(body=b"OK")
        self.assert_unhealthy(ctype="text/html")            # the right body, the wrong type
        self.assert_unhealthy(status=401)

    def test_extra_or_missing_keys_and_wrong_values_are_not_healthy(self):
        good = api.anonymous_health_payload()
        self.assert_unhealthy(body=dict(good, fingerprint="x"))
        for key in good:
            self.assert_unhealthy(body={k: v for k, v in good.items() if k != key})
        for key, value in (("ok", False), ("ok", 1), ("version", ""), ("version", 1),
                           ("methods", "GET"), ("routes", {})):
            self.assert_unhealthy(body=dict(good, **{key: value}))
        self.assert_unhealthy(body=list(good))
        self.assert_unhealthy(body=b"[" * 60000)

    def test_an_oversized_body_is_rejected(self):
        body = json.dumps(api.anonymous_health_payload()).encode("utf-8")
        pad = linkwatch.HEALTH_MAX_BYTES - len(body)
        self.assertTrue(self.row(body=body + b" " * pad)["http"])
        self.assert_unhealthy(body=body + b" " * (pad + 1))

    def test_fingerprint_header(self):
        mine, other = "SHA256:" + "a" * 43, "SHA256:" + "b" * 43
        self.assertEqual(self.row(stated=other)["identity"], "unverified")    # nothing recorded
        for name in ("runners", "admitted-peers"):
            path = os.path.join(self.tmp, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write("%s p\n" % mine)
            row = self.row(stated=mine)
            self.assertEqual((row["http"], row["identity"]), (True, "match"), name)
            row = self.row(stated=other)
            self.assertEqual((row["http"], row["state"], row["identity"]),
                             (False, "stale", "mismatch"), name)
            self.assertEqual(self.row()["identity"], "unverified")
            os.unlink(path)

    def test_the_real_reader_sends_no_credential_and_stops_at_the_cap(self):
        seen = []

        class Endless(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(b" " * 4096)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endless)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        got = linkwatch._http_get(server.server_address[1], "/api/health", 5)
        self.assertEqual(len(got[2]), linkwatch.HEALTH_MAX_BYTES + 1)
        self.assertEqual(seen, [None])


class Deadline(Base):
    """The real reader against listeners that answer slowly or oddly."""

    HEAD = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n")

    def listener(self, *steps):
        """A port whose server reads the request, then plays `steps`: bytes are sent at once, a
        `("drip", bytes)` one byte a second, `"stall"` holds the connection open."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        stop = threading.Event()

        def serve():
            try:
                conn = sock.accept()[0]
                with conn:
                    conn.recv(4096)
                    for step in steps:
                        if step == "stall":
                            stop.wait(30)
                        elif isinstance(step, bytes):
                            conn.sendall(step)
                        else:
                            for byte in step[1]:
                                if stop.wait(1):
                                    return
                                conn.sendall(bytes([byte]))
            except OSError:
                pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(sock.close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)
        return sock.getsockname()[1]

    def test_a_dripping_or_stalled_answer_ends_at_the_deadline(self):
        ports = {"status line": self.listener(("drip", self.HEAD)),
                 "headers": self.listener(b"HTTP/1.1 200 OK\r\n", ("drip", b"X-A: " + b"a" * 60)),
                 "stall after headers": self.listener(self.HEAD + b"Content-Length: 80\r\n\r\n", "stall"),
                 "body": self.listener(self.HEAD + b"\r\n", ("drip", b" " * 60))}
        got = {}

        def one(name, port):
            start = time.monotonic()
            got[name] = (linkwatch._health("p", port, None), time.monotonic() - start)

        threads = [threading.Thread(target=one, args=item) for item in ports.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(sorted(got), sorted(ports))
        for name, (result, took) in got.items():
            self.assertEqual(result, (False, "n/a"), name)
            self.assertTrue(4.5 < took < 6.0, (name, took))

    def reply_to(self, *steps):
        return linkwatch._health("p", self.listener(*steps), None)

    def test_a_gbd_shaped_response_is_healthy(self):
        body = json.dumps(api.anonymous_health_payload()).encode("utf-8")
        length = b"Content-Length: %d\r\n\r\n" % len(body)
        self.assertEqual(self.reply_to(self.HEAD + length + body), (True, "unverified"))
        self.assertEqual(self.reply_to(self.HEAD + b"\r\n" + body), (True, "unverified"))   # ends at close

    def test_chunked_truncated_oversized_head_and_non_http_are_not_healthy(self):
        body = json.dumps(api.anonymous_health_payload()).encode("utf-8")
        chunked = b"Transfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
        for reply in (self.HEAD + chunked,
                      self.HEAD + b"Content-Length: %d\r\n\r\n" % (len(body) + 1) + body,
                      self.HEAD + b"Content-Length: -1\r\n\r\n" + body,
                      self.HEAD + b"Content-Length: 1\r\nContent-Length: 2\r\n\r\n" + body,
                      self.HEAD + b"X-A: " + b"a" * linkwatch.HEALTH_MAX_HEADER_BYTES + b"\r\n\r\n" + body,
                      b"SSH-2.0-OpenSSH\r\n\r\n", b""):
            self.assertEqual(self.reply_to(reply), (False, "n/a"), reply[:120])


class Step(Base):
    def test_five_failures_one_event_then_recovery(self):
        down = {"peer": "p", "mode": "remote-tunnel", "state": "down"}
        rec, seen = None, []
        for i in range(12):
            rec, out = linkwatch.step(rec, down, 1000 + i)
            seen += [(i, e) for e in out]
        self.assertEqual([i for i, _ in seen], [4])
        ev = seen[0][1]
        self.assertEqual(ev["state"], "link-down")
        self.assertEqual(ev["link"], {"peer": "p", "mode": "remote-tunnel", "fails": 5,
                                      "since": 1000})
        self.assertEqual(events.validate(ev), [])
        rec, out = linkwatch.step(rec, dict(down, state="stale"), 2000)
        self.assertEqual(out, [])
        rec, out = linkwatch.step(rec, dict(down, state="up"), 2001)
        self.assertEqual([e["state"] for e in out], ["link-up"])
        self.assertEqual((out[0]["link"]["fails"], out[0]["link"]["since"]), (13, 1000))
        self.assertEqual(linkwatch.step(rec, dict(down, state="up"), 2002)[1], [])

    def test_an_up_probe_resets_the_count(self):
        rec = None
        for state in ["stale"] * 4 + ["up"] + ["stale"] * 4:
            rec, out = linkwatch.step(rec, {"peer": "p", "mode": "tls", "state": state}, 1)
            self.assertEqual(out, [])
        rec, out = linkwatch.step(rec, {"peer": "p", "mode": "tls", "state": "stale"}, 1)
        self.assertEqual(out[0]["state"], "link-stale")


class Watch(Base):
    def test_events_once_per_transition_across_restarted_watchers(self):
        self.declare(REMOTE)
        self.port_open = False
        for _ in range(9):
            self.run_passes(self.watcher())
        self.port_open = True
        self.run_passes(self.watcher(), 3)
        self.assertEqual(self.kinds(), ["link-down", "link-up"])

    def test_refused_append_is_retried(self):
        self.declare(REMOTE)
        self.port_open = self.accept = False
        watcher = self.watcher()
        self.run_passes(watcher, 6)
        self.accept = True
        self.run_passes(watcher, 2)
        self.assertEqual(self.kinds(), ["link-down"])

    def test_refused_link_up_keeps_the_outage_figures(self):
        self.declare(REMOTE)
        self.port_open = False
        watcher = self.watcher()
        start = int(self.t)
        self.run_passes(watcher, 5)
        self.port_open, self.accept = True, False
        self.run_passes(watcher)
        self.accept = True
        self.run_passes(watcher)
        self.assertEqual(self.kinds(), ["link-down", "link-up"])
        self.assertEqual((self.events[1]["link"]["fails"], self.events[1]["link"]["since"]),
                         (5, start))

    def test_a_refused_restart_keeps_the_record(self):
        self.declare(alive=False)
        os.unlink(links.key_path("p"))
        with open(linkwatch.state_path(), "w") as f:
            json.dump({"p": {"pid": 100, "proven": True}}, f)
        self.port_open = False
        self.run_passes(self.watcher(), 7)
        self.assertEqual(self.kinds(), ["link-down"])
        self.assertEqual(self.spawned, {})

    def test_once_runs_one_pass(self):
        self.declare(REMOTE)
        slept = []
        linkwatch.watch(once=True, sleep=slept.append, watcher=self.watcher())
        self.assertEqual(slept, [])
        self.assertEqual(linkwatch.load_state()["p"]["fails"], 0)

    def dead_and_restarted(self):
        self.declare(alive=False)
        with open(linkwatch.state_path(), "w") as f:
            json.dump({"p": {"pid": 100, "proven": True}}, f)
        watcher = self.watcher()
        self.run_passes(watcher, gap=1)
        self.assertEqual(list(self.spawned), [200])
        return watcher

    def test_exit_255_backs_off_for_900_s(self):
        watcher = self.dead_and_restarted()
        self.alive.clear()
        self.spawned[200].status = 255
        self.run_passes(watcher, gap=1)
        self.assertTrue(os.path.exists(links.backoff_path("p")))
        self.t += 880
        self.run_passes(watcher, gap=30)
        self.assertEqual(len(self.spawned), 1)
        self.run_passes(watcher)
        self.assertEqual(len(self.spawned), 2)

    def test_restart_at_most_once_per_60_s(self):
        watcher = self.dead_and_restarted()
        self.alive.clear()
        self.spawned[200].status = -15
        self.run_passes(watcher, 5, gap=10)
        self.assertEqual(len(self.spawned), 1)
        self.run_passes(watcher, 2, gap=10)
        self.assertEqual(len(self.spawned), 2)
        self.assertFalse(os.path.exists(links.backoff_path("p")))

    def test_unknown_status_of_an_unproven_process_is_treated_as_255(self):
        self.declare(alive=False)
        self.run_passes(self.watcher())
        self.assertEqual(self.spawned, {})
        self.assertGreater(links.backoff_left("p", self.t), 0)
        self.t += 900
        self.run_passes(self.watcher())
        self.assertEqual(len(self.spawned), 1)

    def test_once_passes_never_loop_on_a_failing_ssh(self):
        self.dead_and_restarted()
        self.alive.clear()
        self.health = self.port_open = False
        for _ in range(10):
            self.run_passes(self.watcher())
        self.assertEqual(len(self.spawned), 1)

    def test_a_process_seen_working_is_restarted(self):
        self.declare()
        self.run_passes(self.watcher())
        self.alive.clear()
        self.run_passes(self.watcher())
        self.assertEqual(len(self.spawned), 1)

    def test_no_restart_while_loopback_trusted_is_present(self):
        self.declare(alive=False)
        with open(linkwatch.state_path(), "w") as f:
            json.dump({"p": {"pid": 100, "proven": True}}, f)
        opt_in = transport.loopback_trust_path()
        with open(opt_in, "w") as f:
            f.write("")
        os.chmod(opt_in, 0o600)
        self.assertTrue(transport.loopback_trusted())
        watcher = self.watcher()
        self.run_passes(watcher, 3)
        self.assertEqual(self.spawned, {})
        self.assertEqual(links.read_pid("p"), (100, "s"))
        os.unlink(opt_in)
        self.run_passes(watcher)
        self.assertEqual(list(self.spawned), [200])

    def test_no_pidfile_is_left_down(self):
        self.declare(pid=None)
        self.run_passes(self.watcher(), 7)
        self.assertEqual(self.spawned, {})
        self.assertEqual(self.kinds(), ["link-down"])   # no process: not up


class LoopbackTrustAppears(Base):
    def opt_in(self):
        path = transport.loopback_trust_path()
        with open(path, "w") as f:
            f.write("")
        os.chmod(path, 0o600)
        self.assertTrue(transport.loopback_trusted())
        return path

    def reasons(self):
        return [(e["state"], e["link"].get("reason")) for e in self.events]

    def test_a_running_tunnel_is_stopped_once_and_restarted_after_the_opt_in_goes(self):
        self.declare()
        watcher = self.watcher()
        self.run_passes(watcher)
        opt_in = self.opt_in()
        self.run_passes(watcher)
        self.assertEqual((self.killed, self.alive), ([100], set()))
        self.assertEqual(self.reasons(), [("link-down", "loopback-trusted")])
        self.assertEqual(events.validate(self.events[0]), [])
        self.run_passes(watcher, 4)
        self.run_passes(self.watcher(), 4)          # a fresh watcher reads watch.json
        self.assertEqual((self.killed, self.spawned, len(self.events)), ([100], {}, 1))
        self.assertFalse(watcher.unclean)
        os.unlink(opt_in)
        self.run_passes(watcher)
        self.assertEqual(list(self.spawned), [200])
        self.assertFalse(os.path.exists(links.backoff_path("p")))
        self.run_passes(watcher)
        self.assertEqual(self.kinds(), ["link-down", "link-up"])

    def test_an_unproven_tunnel_owes_no_backoff_for_our_stop(self):
        self.declare()
        opt_in = self.opt_in()
        self.run_passes(self.watcher())
        os.unlink(opt_in)
        self.run_passes(self.watcher())
        self.assertEqual(list(self.spawned), [200])

    def test_down_while_the_opt_in_holds_stays_down(self):
        self.declare()
        opt_in = self.opt_in()
        self.run_passes(self.watcher())
        with mock.patch.object(links, "process_state", lambda *a: proc.PID_GONE):
            self.assertFalse(links.down("p"))
        os.unlink(opt_in)
        self.run_passes(self.watcher(), 3)
        self.assertEqual(self.spawned, {})

    def test_a_refused_event_is_retried(self):
        self.declare()
        self.opt_in()
        self.accept = False
        watcher = self.watcher()
        self.run_passes(watcher, 7)
        self.accept = True
        self.run_passes(watcher, 2)
        self.assertEqual(self.reasons(), [("link-down", "loopback-trusted")])

    def assert_not_clean(self, signalled):
        self.opt_in()
        for _ in range(3):
            self.assertEqual(linkwatch.watch(once=True, watcher=self.watcher()), 2)
            self.t += 60
        self.assertEqual(self.killed, signalled)
        self.assertEqual(self.reasons(), [("link-down", "loopback-trusted-stop-failed")])
        self.assertIn("ALARM: p: ", self.log.getvalue())
        self.assertIn("pid 100", self.log.getvalue())
        self.assertEqual((links.read_pid("p"), self.spawned), ((100, "s"), {}))

    def test_a_reused_pid_is_not_signalled(self):
        self.declare()
        self.starts[100] = "another"
        self.assert_not_clean([])
        self.assertEqual(self.alive, {100})

    def test_a_tunnel_that_ignores_sigterm_is_signalled_once(self):
        self.declare()
        self.stubborn = True
        self.assert_not_clean([100])
        self.alive.clear()                          # it exits late: no second event, no alarm
        self.assertEqual(linkwatch.watch(once=True, watcher=self.watcher()), 0)
        self.assertEqual(len(self.events), 1)

    def test_status_reports_a_running_tunnel_as_refused(self):
        self.declare()
        links.save(dict(REMOTE, peer="r"))
        self.opt_in()

        def status(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), \
                    mock.patch.object(links, "is_up", lambda *a: True), \
                    mock.patch.object(linkwatch, "_connect", lambda port: True), \
                    mock.patch.object(linkwatch, "_http_get", lambda *a: answer()):
                code = linkcli.main(["status"] + list(argv))
            return code, out.getvalue()

        code, out = status("--json")
        self.assertEqual(code, 1)
        self.assertEqual([r.get("refused") for r in json.loads(out)], ["loopback-trusted", None])
        code, out = status()
        self.assertEqual(code, 1)
        self.assertIn("loopback-trusted", out.splitlines()[0])
        self.assertIn("p\tssh-tunnel\trefused (loopback-trusted)\t", out)
        self.assertIn("r\tremote-tunnel\tup\t", out)


@unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
class RealTunnelProcess(Base):
    def test_watch_once_stops_a_real_child(self):
        links.save(tunnel())
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        transport._write_private(links.pid_path("p"), json.dumps(
            {"pid": child.pid, "start": proc.pid_start(child.pid)}) + "\n")
        transport._write_private(transport.loopback_trust_path(), "")
        with mock.patch.object(linkwatch, "_connect", lambda port: False):
            self.assertEqual(linkcli.main(["watch", "--once"]), 0)
        self.assertEqual(child.wait(5), -signal.SIGTERM)
        with open(os.path.join(self.tmp, "bus.jsonl")) as f:
            found = [json.loads(line) for line in f]
        self.assertEqual([(e["state"], e["link"]["reason"]) for e in found if "link" in e],
                         [("link-down", "loopback-trusted")])


class Cli(Base):
    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = linkcli.main(list(argv))
        return code, out.getvalue()

    def test_status_exit_codes_and_json(self):
        links.save(REMOTE)
        links.save({"peer": "d", "mode": "direct"})
        with mock.patch.object(linkwatch, "_connect", lambda port: True), \
                mock.patch.object(linkwatch, "_http_get", lambda *a: answer()):
            code, out = self.cli("status", "--json")
        self.assertEqual(code, 0)
        self.assertEqual([r["state"] for r in json.loads(out)], ["n/a", "up"])
        with mock.patch.object(linkwatch, "_connect", lambda port: False):
            code, out = self.cli("status")
        self.assertEqual(code, 1)
        self.assertIn("p\tremote-tunnel\tdown\tprocess: n/a\tlistener: no\thttp: no", out)

    def test_watch_once_and_bad_interval(self):
        links.save({"peer": "d", "mode": "direct"})
        self.assertEqual(self.cli("watch", "--once")[0], 0)
        self.assertEqual(self.cli("watch", "--once", "--interval", "0")[0], 2)


if __name__ == "__main__":
    unittest.main()
