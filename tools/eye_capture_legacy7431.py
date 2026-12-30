#!/usr/bin/env python3
"""Capture the legacy (7431) read shapes for RO-16's preview adapter from a SCRATCH stemd.

Run on a test machine only, never on one whose stemd is in use, from the checkout root:
    python3 tools/eye_capture_legacy7431.py OUTDIR

It starts brainstem/bin/stemd from this checkout on a free loopback port (never 7431), under a
temporary HOME, CC_COCKPIT_STATE, GB_STATE and TMUX_TMPDIR (a private `-L` tmux server with two
disposable sessions), reads each route once with GET, and writes <route>.json (+ .status) to
OUTDIR. Everything it started is stopped and the temp tree removed.
"""
import json, os, shutil, signal, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
root = os.getcwd()
tmp = tempfile.mkdtemp(prefix="ro16-")
env = dict(os.environ)
env.pop("TMUX", None)
env.pop("TMUX_PANE", None)
env.update(HOME=os.path.join(tmp, "home"), USERPROFILE=os.path.join(tmp, "home"), CC_COCKPIT_STATE=os.path.join(tmp, "state"),
           GB_STATE=os.path.join(tmp, "gb"), TMUX_TMPDIR=os.path.join(tmp, "tmux"))
for d in ("HOME", "CC_COCKPIT_STATE", "GB_STATE", "TMUX_TMPDIR"):
    os.makedirs(env[d], mode=0o700, exist_ok=True)

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(root, "tools"))
from eye_private_tmux import private_tmux  # noqa: E402
label = private_tmux(tmp, env)

def sh(*a):
    return subprocess.run(a, env=env, capture_output=True, text=True, timeout=20)

print("tmux:", shutil.which("tmux"), sh("tmux", "-V").stdout.strip())
sh("tmux", "new-session", "-d", "-s", "alpha", "-x", "100", "-y", "30",
   "printf '\\033[1;32mhello\\033[0m from alpha\\n'; sleep 900")
sh("tmux", "new-session", "-d", "-s", "beta", "-x", "80", "-y", "24", "echo beta here; sleep 900")
print("sessions:", sh("tmux", "ls").stdout.strip())

s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
log = open(os.path.join(tmp, "stemd.log"), "w")
p = subprocess.Popen([os.path.join(root, "brainstem/bin/stemd"), "--port", str(port), "--loopback-only",
                      "--no-nudge", "--no-watch"], env=env, stdout=log, stderr=subprocess.STDOUT,
                     start_new_session=True)
base = "http://127.0.0.1:%d" % port

def get(path, timeout=6, hdr=None):
    req = urllib.request.Request(base + path, headers=hdr or {})
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()

try:
    up = False
    for _ in range(60):
        if p.poll() is not None:
            break
        try:
            get("/api/health", timeout=1); up = True; break
        except Exception:
            time.sleep(0.5)
    print("stemd up:", up, "rc:", p.poll())
    if not up:
        log.flush(); print(open(os.path.join(tmp, "stemd.log")).read()[-3000:]); sys.exit(1)
    time.sleep(4)  # one survey
    routes = {"health": "/api/health", "fleet": "/api/fleet", "federation": "/api/federation",
              "screen-alpha": "/api/screen/alpha", "screen-nosuch": "/api/screen/nosuch",
              "asks": "/api/asks", "board": "/api/board", "sessions-index": "/api/sessions-index"}
    for name, path in routes.items():
        st, ct, body = get(path)
        print("GET %s -> %d %s %d bytes" % (path, st, ct, len(body)))
        with open(os.path.join(out, name + ".json"), "wb") as f:
            f.write(body)
        with open(os.path.join(out, name + ".status"), "w") as f:
            f.write("%d %s\n" % (st, ct))
    # /events: open, append two bus lines, read for 3 s.
    bus = os.path.join(env["CC_COCKPIT_STATE"], "events.jsonl")
    got = []
    def reader():
        try:
            r = urllib.request.urlopen(base + "/events", timeout=8)
            got.append(("ct", r.headers.get("Content-Type")))
            end = time.time() + 4
            while time.time() < end:
                line = r.readline()
                if not line:
                    break
                got.append(("l", line))
        except Exception as e:
            got.append(("err", repr(e)))
    t = threading.Thread(target=reader, daemon=True); t.start()
    time.sleep(1.5)
    with open(bus, "a") as f:
        f.write(json.dumps({"ts": time.time(), "session": "alpha", "window": "@1", "state": "working",
                            "msg": "capture line one", "source": "ro16-capture"}) + "\n")
        f.write(json.dumps({"ts": time.time(), "session": "beta", "state": "idle",
                            "msg": "capture line two", "source": "ro16-capture"}) + "\n")
    t.join(6)
    print("events:", got[:1], len(got) - 1, "lines")
    with open(os.path.join(out, "events.sse"), "wb") as f:
        for k, v in got:
            if k == "l":
                f.write(v)
    with open(os.path.join(out, "events.status"), "w") as f:
        f.write("%s\n" % dict(got).get("ct"))
finally:
    try:
        os.killpg(p.pid, signal.SIGTERM); p.wait(5)
    except Exception:
        pass
    sh("tmux", "-L", label, "-f", "/dev/null", "kill-server")
    log.close()
    print("stemd log tail:\n" + open(os.path.join(tmp, "stemd.log")).read()[-1500:])
    shutil.rmtree(tmp, ignore_errors=True)

# Print every file so the caller (whose host has no copy of OUTDIR) can keep them.
import base64
for n in sorted(os.listdir(out)):
    with open(os.path.join(out, n), "rb") as f:
        print("=====FILE %s %s" % (n, base64.b64encode(f.read()).decode()))
