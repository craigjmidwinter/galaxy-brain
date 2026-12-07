#!/usr/bin/env python3
"""console_win_check.py: the operator console against a REAL scratch stemd, READ-ONLY, on any OS (Windows slice D).

    python3 tools/console_win_check.py

Starts a throwaway stemd in a temp state home (and no tmux at all: COCKPIT_TMUX names a file that does not exist,
so stemd's fleet is empty and no terminal, live or otherwise, is ever asked a thing), then:

  1. fetches the four console files (/ui/console.html, .css, .js, console-model.js): 200 and a content type;
  2. fetches, with GET, EVERY route console.js requests (the list is read from console.js by console_check, so a
     route the console starts reading tomorrow is fetched tomorrow): each must answer 200 with JSON, and /events
     must answer 200 text/event-stream (read for one second, then dropped);
     A route the console builds at run time (a documented prefix plus one parameter: slice D's /api/screen/<session>)
     is fetched with a name no session has, and with a hostile one (<script>, ../, @): each must answer a JSON error
     (4xx, application/json, an "error" field), never 200, never a 5xx, never HTML;
  2b. slices D and E as served: console.html carries the screen and transcript panels, each checkbox present and
     NOT checked (off by default); the model test below holds their escaping fixtures (slice E's /api/transcript/<x>
     is probed by the runtime-built-route step above, like slice D's);
  3. runs tools/console_check.py (the static tripwire: documented routes only, ONE write);
  4. runs node tools/console_model_test.js when node is installed (INFO and skipped when it is not).

It makes NO POST and writes nothing outside its temp dir. STEM_CONTROL_PORT, TMUX, PSMUX_*, the bus and state
variables are removed from the daemon's environment first. The daemon (and, on Windows, its whole process tree) is
stopped at the end, whatever happened. Exit 0 only if every PASS line passed.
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

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STEMD = os.path.join(ROOT, "brainstem", "bin", "stemd")
sys.path.insert(0, HERE)
import console_check as CC  # noqa: E402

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


def get(port, path, timeout=10, limit=None):
    """(status, content_type, body bytes) for a GET; the status of an HTTP error too; (None, '', b'') on no answer."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as r:
            body = r.read(limit) if limit else r.read()
            return r.status, (r.headers.get("Content-Type") or "").split(";")[0], body
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except OSError:
            body = b""
        return e.code, ((e.headers.get("Content-Type") if e.headers else "") or "").split(";")[0], body
    except (OSError, ValueError):
        return None, "", b""


def headers_only(port, path, timeout=5):
    """(status, content_type) of a stream: the response HEAD is read and the connection dropped, so a stream that sends
    nothing until an event happens still answers."""
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, (r.getheader("Content-Type") or "").split(";")[0]
    except (OSError, http.client.HTTPException):
        return None, ""
    finally:
        conn.close()


def stop_tree(p):
    if p.poll() is not None:
        return
    try:
        if os.name == "nt":
            tk = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
            subprocess.run([tk, "/F", "/T", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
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
    scratch = tempfile.mkdtemp(prefix="consolejob-")
    env = dict(os.environ)
    for k in ("STEM_CONTROL_PORT", "TMUX", "TMUX_PANE", "PSMUX_SESSION", "PSMUX_TARGET_SESSION", "GB_BUS",
              "FABRIC_BUS", "GB_STATE", "FABRIC_STATE", "CC_COCKPIT_STATE", "MINDSEYE_TMUX", "MINDSEYE_TMUX_SOCKET"):
        env.pop(k, None)
    env.update(HOME=scratch, USERPROFILE=scratch, CC_COCKPIT_STATE=scratch, GB_STATE=scratch, FABRIC_STATE=scratch,
               TMUX_TMPDIR=scratch, PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
               COCKPIT_TMUX=os.path.join(scratch, "no-tmux-here"))
    port = free_port()
    log = open(os.path.join(scratch, "stemd.log"), "wb")
    kw = {"start_new_session": True} if os.name != "nt" else {}
    p = subprocess.Popen([sys.executable, STEMD, "--port", str(port)], env=env, cwd=scratch, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=subprocess.STDOUT, **kw)
    try:
        up = False
        for _ in range(150):
            if p.poll() is not None:
                break
            if get(port, "/api/health", timeout=2)[0] == 200:
                up = True
                break
            time.sleep(0.2)
        step("a scratch stemd comes up on 127.0.0.1:%d with no tmux" % port, up,
             "exit %r; log tail: %r" % (p.poll(), open(os.path.join(scratch, "stemd.log"), "rb").read()[-400:]))
        if not up:
            return 1
        files = ("console.html", "console.css", "console.js", "console-model.js")
        for f in files:
            st, ct, body = get(port, "/ui/" + f)
            step("/ui/%s is served (200, %s, %d bytes)" % (f, ct or "no content type", len(body)),
                 st == 200 and bool(ct) and len(body) > 100, "status %r type %r" % (st, ct))
        st, _ct, html = get(port, "/ui/console.html")
        h = html.decode("utf-8", "replace")
        for slice_, box_id, text_id in (("D", "screen-on", "screen-text"), ("E", "transcript-on", "transcript-text")):
            box = h[h.find('id="%s"' % box_id) - 40:h.find('id="%s"' % box_id) + 40] if 'id="%s"' % box_id in h else ""
            step("slice %s as served: the %s panel is there and its box is NOT checked (off by default)"
                 % (slice_, box_id.split("-")[0]),
                 st == 200 and 'id="%s"' % text_id in h and box and "checked" not in box, repr(box))
        with open(os.path.join(CC.UI, "console.js"), encoding="utf-8") as fh:
            js = fh.read()
        routes = sorted(set(CC.requested_routes(js)))
        step("console.js requests routes at all (the list is read from it)", len(routes) >= 3, repr(routes))
        for route in routes:
            if route.endswith("/"):
                # a runtime-built route (slice D: /api/screen/<session>); this stemd has no tmux and no session
                for label, name in (("a session no one has", "consolejob-no-such-%d" % port),
                                    ("a hostile name", "<script>alert(1)</script>/../x@y")):
                    st, ct, body = get(port, route + urllib.request.quote(name, safe=""))
                    ok = st is not None and 400 <= st < 500 and ct == "application/json"
                    err = None
                    if ok:
                        try:
                            err = json.loads(body.decode("utf-8")).get("error")
                        except (ValueError, AttributeError):
                            ok = False
                    step("GET %s<%s> answers a JSON error (%r)" % (route, label, st), ok and bool(err),
                         "status %r type %r %r" % (st, ct, body[:120]))
                continue
            if route == "/events":
                st, ct = headers_only(port, route)
                step("GET /events answers 200 text/event-stream", st == 200 and ct == "text/event-stream",
                     "status %r type %r" % (st, ct))
                continue
            st, ct, body = get(port, route)
            ok = st == 200 and ct == "application/json"
            if ok:
                try:
                    json.loads(body.decode("utf-8"))
                except ValueError:
                    ok = False
            step("GET %s answers 200 JSON" % route, ok, "status %r type %r %r" % (st, ct, body[:80]))
        r = subprocess.run([sys.executable, os.path.join(HERE, "console_check.py")], env=env, cwd=ROOT,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        step("tools/console_check.py passes (one write, documented routes only)", r.returncode == 0,
             r.stdout.decode("utf-8", "replace")[-300:])
        node = shutil.which("node")
        mt = os.path.join(HERE, "console_model_test.js")
        if node and os.path.exists(mt):
            r = subprocess.run([node, mt], env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=120)
            step("node tools/console_model_test.js passes", r.returncode == 0, r.stdout.decode("utf-8", "replace")[-300:])
        else:
            print("INFO  node is not installed: the model test is skipped")
    finally:
        stop_tree(p)
        log.close()
        shutil.rmtree(scratch, ignore_errors=True)
    ok = bool(results) and all(results)
    print("console_win_check: %s (%d steps)" % ("PASS" if ok else "FAIL", len(results)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
