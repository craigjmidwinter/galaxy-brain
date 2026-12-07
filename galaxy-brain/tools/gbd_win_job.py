#!/usr/bin/env python3
"""tools/gbd_win_job.py: WINDOWS.md rows 3 and 7 (the gbd runner and its HTTP API; the job verbs), as a job a maintainer runs.

    python galaxy-brain\\tools\\gbd_win_job.py                 on Windows
    python3 galaxy-brain/tools/gbd_win_job.py                  a dry run on Linux or macOS

The unit tests run the HTTP API and the verbs in process, in the Windows CI cell. This is the other half: a real
`gbd` process on a real Windows machine, its routes asked over a real socket, and the `gb` verbs run as the commands
a person types. One line per check: PASS or FAIL. No job is executed and no agent is started.

EVERYTHING IS SCRATCH (the house rules, a maintainer 2026-11-28):
  * HOME, USERPROFILE, GB_STATE, FABRIC_STATE, GB_BUS, FABRIC_BUS and CC_COCKPIT_STATE are all inside one temp
    directory, so `gb identity` mints a throwaway token there and nothing reads or writes the real state;
  * gbd binds 127.0.0.1 only, on a free port, with the legacy shared token switched on IN THE SCRATCH STATE (the
    only way to call an authenticated route with no admitted peer; a real install must not do this, and this one is
    gone with the temp directory);
  * the daemon (and on Windows its whole process tree, by taskkill /F /T) is stopped at the end, whatever happened;
  * STEM_CONTROL_PORT, TMUX, TMUX_PANE and PSMUX_* are removed from the environment; no tmux or psmux is started.

Checks (all required):
  identity   `gb identity` rc 0 and a token file exists
  up         gbd answers GET /api/health from loopback with no token (the one documented exception)
  auth       /api/jobs with no token 401; with a wrong token 401; with the scratch token 200
  routes     /api/health, /api/jobs, /api/sessions answer 200 and parse as JSON, /api/bus as JSON lines, with the token
  events     /events answers 200 text/event-stream with the token (headers only)
  get-only   POST, PUT and DELETE on /api/jobs answer 405: no route accepts a write
  paths      /api/jobs/.. is refused (400 or 404), an unknown route is 404 (never 200, never a crash)
  selftest   `gb selftest` rc 0: post, spec, placement and cancel run in a temp state dir
  jobs       `gb jobs --json` rc 0 and {"jobs": []} on the empty scratch bus
  unknown    `gb job` and `gb logs` on an unknown id exit non-zero with a message and NO traceback
  bad-id     `gb cancel` on a malformed id names the id format and prints no traceback
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is an answer, never followed: urllib would copy the bearer to whatever host Location names."""

    def redirect_request(self, *args, **kwargs):
        return None

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(HERE), "bin")
GB, GBD = os.path.join(BIN, "gb"), os.path.join(BIN, "gbd")
results = []


def step(name, ok, detail=""):
    results.append(bool(ok))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + detail) if detail and not ok else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def call(port, path, token=None, method="GET", timeout=10):
    """(status, content_type, body bytes); the status of an HTTP error too; (None, '', b'') when nothing answers."""
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), method=method,
                                 data=b"" if method in ("POST", "PUT", "PATCH") else None)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open(req, timeout=timeout) as r:
            return r.status, (r.headers.get("Content-Type") or "").split(";")[0], r.read()
    except urllib.error.HTTPError as e:
        return e.code, (e.headers.get("Content-Type") or "").split(";")[0], e.read()
    except (OSError, ValueError):
        return None, "", b""


def headers_only(port, path, token):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token})
        r = conn.getresponse()
        return r.status, (r.getheader("Content-Type") or "").split(";")[0]
    except (OSError, http.client.HTTPException):
        return None, ""
    finally:
        conn.close()


def run(argv, env, timeout=120):
    p = subprocess.run([sys.executable] + argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def stop_tree(p):
    if p.poll() is not None:
        return
    try:
        if os.name == "nt":
            tk = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
            subprocess.run([tk, "/F", "/T", "/PID", str(p.pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
        else:
            os.killpg(p.pid, 15)
    except (OSError, subprocess.SubprocessError):
        p.kill()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def main():
    scratch = tempfile.mkdtemp(prefix="gbdjob-")
    state, cockpit = os.path.join(scratch, "state"), os.path.join(scratch, "cockpit")
    os.makedirs(state)
    env = dict(os.environ)
    for k in ("STEM_CONTROL_PORT", "TMUX", "TMUX_PANE", "PSMUX_SESSION", "PSMUX_TARGET_SESSION", "GB_TMUX",
              "GB_TMUX_SOCKET", "FABRIC_TMUX_SOCKET", "COCKPIT_TMUX"):
        env.pop(k, None)
    env.update(HOME=scratch, USERPROFILE=scratch, GB_STATE=state, FABRIC_STATE=state,
               GB_BUS=os.path.join(state, "events.jsonl"), FABRIC_BUS=os.path.join(state, "events.jsonl"),
               CC_COCKPIT_STATE=cockpit, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    proc = None
    log = None
    try:
        rc, out = run([GB, "identity"], env)
        token_path = os.path.join(state, "token")
        step("gb identity makes a throwaway identity and token in the scratch state",
             rc == 0 and os.path.isfile(token_path), "rc %s: %s" % (rc, out[-200:]))
        if not os.path.isfile(token_path):
            return 1
        rc, out = run([GB, "peer-token", "legacy", "on"], env)
        if rc != 0:
            step("the legacy shared token is switched on in the SCRATCH state", False, out[-200:])
            return 1
        with open(token_path, encoding="utf-8") as f:
            token = f.read().strip()
        port = free_port()
        log = open(os.path.join(scratch, "gbd.log"), "wb")
        kw = {"start_new_session": True} if os.name != "nt" else {}
        proc = subprocess.Popen([sys.executable, GBD, "--bind", "127.0.0.1", "--port", str(port), "--foreground"],
                                env=env, cwd=scratch, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                **kw)
        up = False
        for _ in range(100):
            if proc.poll() is not None:
                break
            st, _ct, _b = call(port, "/api/health", timeout=2)
            if st == 200:
                up = True
                break
            time.sleep(0.3)
        step("gbd comes up on 127.0.0.1:%d and answers /api/health from loopback with no token" % port, up,
             "exit %r; log tail %r" % (proc.poll(), open(os.path.join(scratch, "gbd.log"), "rb").read()[-300:]))
        if not up:
            return 1
        st_none = call(port, "/api/jobs")[0]
        st_bad = call(port, "/api/jobs", token="not-the-token")[0]
        st_ok = call(port, "/api/jobs", token=token)[0]
        step("auth: /api/jobs is 401 with no token, 401 with a wrong one, 200 with the scratch token",
             (st_none, st_bad, st_ok) == (401, 401, 200), "got %r" % ((st_none, st_bad, st_ok),))
        for route in ("/api/health", "/api/bus", "/api/jobs", "/api/sessions"):
            st, ct, body = call(port, route, token=token)
            good = st == 200
            if good:
                try:
                    # /api/bus is the bus itself: JSON LINES (text/plain), every non-empty line one JSON object
                    lines = [l for l in body.decode("utf-8").splitlines() if l.strip()] if route == "/api/bus" \
                        else [body.decode("utf-8")]
                    for l in lines:
                        json.loads(l)
                except ValueError:
                    good = False
            step("GET %s answers 200 with JSON%s" % (route, " lines" if route == "/api/bus" else ""), good,
                 "status %r type %r %r" % (st, ct, body[:80]))
        st, ct = headers_only(port, "/events", token)
        step("GET /events answers 200 text/event-stream", st == 200 and ct == "text/event-stream",
             "status %r type %r" % (st, ct))
        wall = {m: call(port, "/api/jobs", token=token, method=m)[0] for m in ("POST", "PUT", "DELETE")}
        step("get-only: POST, PUT and DELETE on /api/jobs are all 405", set(wall.values()) == {405}, "got %r" % wall)
        paths = {p: call(port, p, token=token)[0] for p in ("/api/jobs/..", "/api/nope")}
        step("paths: /api/jobs/.. is refused (400 or 404) and an unknown route is 404, never 200 or a crash",
             paths["/api/jobs/.."] in (400, 404) and paths["/api/nope"] == 404, "got %r" % paths)

        rc, out = run([GB, "selftest"], env)
        step("gb selftest passes (post, spec, placement and cancel in a temp state dir)",
             rc == 0 and "selftest passed" in out, "rc %s: %s" % (rc, out[-300:]))
        rc, out = run([GB, "jobs", "--json"], env)
        try:
            empty = json.loads(out).get("jobs") == []
        except ValueError:
            empty = False
        step("gb jobs --json is rc 0 with an empty list on the scratch bus", rc == 0 and empty, "rc %s: %s" % (rc, out[-200:]))
        for verb in ("job", "logs"):
            rc, out = run([GB, verb, "20260101-000000-abcdef"], env)
            step("gb %s on an unknown id exits non-zero with a message and no traceback" % verb,
                 rc != 0 and out.strip() != "" and "Traceback" not in out, "rc %s: %s" % (rc, out[-200:]))
        rc, out = run([GB, "cancel", "nosuchjob"], env)
        step("gb cancel on a malformed id names the id format and prints no traceback",
             "Traceback" not in out and "yyyymmdd" in out, "rc %s: %s" % (rc, out[-200:]))
    finally:
        if proc is not None:
            stop_tree(proc)
        if log is not None:
            log.close()
        shutil.rmtree(scratch, ignore_errors=True)
    ok = bool(results) and all(results)
    print("gbd_win_job: %s (%d checks)" % ("PASS" if ok else "FAIL", len(results)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
