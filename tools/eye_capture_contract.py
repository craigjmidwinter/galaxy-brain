#!/usr/bin/env python3
"""Capture the eye-contract/1 read responses from a SCRATCH stemd (RO-21).

Run on a test machine only, never on one whose stemd is in use, from the root of a checkout of the
stemd to capture:
    python3 tools/eye_capture_contract.py OUTDIR

It starts brainstem/bin/stemd from that checkout on a free loopback port (never 7430/7431),
under a temporary HOME, CC_COCKPIT_STATE, GB_STATE and TMUX_TMPDIR (a private `-L` tmux server
with disposable sessions that run no agent), seeds an invented world on the scratch bus and
board, reads each route with GET, and writes <name>.ok.json ({request, status, body}) to
OUTDIR. The one POST is to the scratch stemd's /api/enqueue, so its queue has a row.
Everything it started is stopped and the temp tree removed.
"""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

out = os.path.abspath(sys.argv[1])
os.makedirs(out, exist_ok=True)
root = os.getcwd()
tmp = tempfile.mkdtemp(prefix="ro21-")
os.environ.pop("TMUX", None)
os.environ.pop("TMUX_PANE", None)
os.environ.update(HOME=os.path.join(tmp, "home"), USERPROFILE=os.path.join(tmp, "home"), CC_COCKPIT_STATE=os.path.join(tmp, "state"),
                  GB_STATE=os.path.join(tmp, "gb"), TMUX_TMPDIR=os.path.join(tmp, "tmux"))
for d in ("HOME", "CC_COCKPIT_STATE", "GB_STATE", "TMUX_TMPDIR"):
    os.makedirs(os.environ[d], mode=0o700, exist_ok=True)
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(root, "tools"))
from eye_private_tmux import private_tmux  # noqa: E402
label = private_tmux(tmp, os.environ)
sys.path.insert(0, os.path.join(root, "brainstem/bin"))
import _stem as C                # noqa: E402  (after the environment: state paths come from it)
import _stem_records as SREC     # noqa: E402
import _stem_sessions as SESS    # noqa: E402

def run(*a):
    p = subprocess.run(a, capture_output=True, text=True, timeout=30)
    print("$", " ".join(os.path.basename(a[0]) if i == 0 else x for i, x in enumerate(a)),
          "->", p.returncode, (p.stdout + p.stderr).strip()[:300])
    return p

# A pane: a file of invented screen text, then a sleep under the name `claude`.
fake = os.path.join(tmp, "claude")
shutil.copy(shutil.which("sleep"), fake)
def session(name, text):
    f = os.path.join(tmp, name + ".screen")
    with open(f, "w", encoding="utf-8") as h:
        h.write(text)
    run("tmux", "new-session", "-d", "-s", name, "-x", "80", "-y", "24", "-c", tmp,
        "cat %s; exec %s 900" % (f, fake))

rule = "\u2500" * 70
session("demo-build", "\x1b[32mdemo\x1b[0m screen\n\n\u273b Thinking\u2026 (12s \u00b7 esc to interrupt)\n\n"
        + rule + "\n> \n" + rule + "\n  esc to interrupt")
session("demo-review", "\x1b[1mdemo\x1b[0m review\n\n Bash command\n\n   echo invented\n\n"
        " Do you want to proceed?\n \u276f 1. Yes\n   2. No, and tell Claude what to do differently (esc)\n\n"
        " Esc to cancel")

now = int(time.time())
me, host = SESS.self_name(), SREC.host_name()
for n, (s, proj) in enumerate((("demo-build", "demo-shop"), ("demo-review", "demo-docs"))):
    C.append_event({"ts": now - 90 + n, "session": "fsession/%s/%s" % (me, s), "state": "session-started",
                    "source": "session-daemon", "sess": {"kind": "agent", "labels": {"project": proj}}})
C.append_event({"ts": now - 60, "session": "demo-build", "window": "", "state": "working", "msg": "demo",
                "cwd": "", "ntype": "", "source": "hook", "last_msg": ""})
C.append_event({"ts": now - 50, "session": "demo-build", "state": "session-state", "source": "stemd",
                "msg": "working", "liveness": {"id": "%s/demo-build/%%0@%d" % (host, now - 90), "host": host,
                "session": "demo-build", "project": "demo-shop", "harness": "claude",
                "instance": "%%0:4000:%d" % (now - 90), "state": "working", "prev": "idle", "since": now - 50,
                "observed_at": now - 50, "source": "stemd"}})
C.append_event(C.ask_event("20261201-a1b2c3", C.ASK_OPEN, "demo-shop", "Which rounding rule?",
                           src_offset=0, now=now - 40, by="demo-build"))
C.append_event(C.ask_event("20261201-d4e5f6", C.ASK_OPEN, "demo-docs", "Keep the old logo?",
                           now=now - 80, by="demo-review"))
C.append_event(C.ask_event("20261201-d4e5f6", C.ASK_RESOLVED, "demo-docs", now=now - 30, by="demo-review"))
C.append_board(C.board_pin_op("20261201-0a0b0c", "alert", "demo alert", now=now - 70, owner="demo-tests"))
C.append_board(C.board_decide_op("20261201-1a1b1c", "Which rounding mode for totals?",
                                 ["half even", "half up"], now=now - 65))

s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
assert port not in (7430, 7431)
log = open(os.path.join(tmp, "stemd.log"), "w")
p = subprocess.Popen([os.path.join(root, "brainstem/bin/stemd"), "--port", str(port), "--loopback-only",
                      "--no-nudge"], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
base = "http://127.0.0.1:%d" % port

def fetch(path, data=None, timeout=8):
    hdr = {"Content-Type": "application/json", "X-Stem-Client": "gui"} if data is not None else {}
    req = urllib.request.Request(base + path, data=data, headers=hdr)
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

def save(name, path, status, body):
    with open(os.path.join(out, name + ".ok.json"), "w", encoding="utf-8") as f:
        json.dump({"request": {"method": "GET", "path": path}, "status": status, "body": body}, f,
                  indent=1, ensure_ascii=True)
        f.write("\n")
    print("saved", name, path, status, json.dumps(body)[:1500])

def get(name, path):
    st, raw = fetch(path)
    save(name, path, st, json.loads(raw))

def sse(path, secs, last="0"):
    """(comment/event frames) of one SSE read, for secs seconds."""
    got, buf = [], b""
    try:
        r = urllib.request.urlopen(urllib.request.Request(base + path, headers={"Last-Event-ID": last}), timeout=secs)
        end = time.time() + secs
        while time.time() < end:
            buf += r.read1(65536)
    except Exception as e:  # the read timing out is how this ends
        print("sse", path, "ended:", type(e).__name__)
    for frame in buf.decode("utf-8", "replace").split("\n\n"):
        data = [l[6:] for l in frame.split("\n") if l.startswith("data: ")]
        if data:
            got.append("\n".join(data))
    return got

try:
    up = False
    for _ in range(60):
        if p.poll() is not None:
            break
        try:
            fetch("/api/health", timeout=1); up = True; break
        except Exception:
            time.sleep(0.5)
    print("stemd up:", up, "port", port)
    if not up:
        sys.exit(1)
    deadline = time.time() + 60
    while time.time() < deadline:  # the index and the records have been folded
        st, _ = fetch("/api/sessions-index")
        if st == 200:
            break
        time.sleep(2)
    time.sleep(6)
    print("POST /api/enqueue (scratch):", fetch("/api/enqueue", data=json.dumps(
        {"session": "demo-build", "text": "invented", "source": "demo"}).encode()))
    get("focus-none", "/api/focus")
    run(os.path.join(root, "brainstem/bin/stem-focus"), "demo-build")
    deadline = time.time() + 45
    while time.time() < deadline:
        st, raw = fetch("/api/focus")
        if st == 200 and json.loads(raw).get("session"):
            break
        time.sleep(2)
    time.sleep(3)
    for name, path in (("health", "/api/health"), ("fleet", "/api/fleet"), ("asks", "/api/asks"),
                       ("board", "/api/board"), ("bus", "/api/bus"), ("decided", "/api/decided"),
                       ("dialog", "/api/dialog/demo-review"), ("federation", "/api/federation"),
                       ("focus", "/api/focus"), ("queue", "/api/queue"), ("requests", "/api/requests"),
                       ("screen", "/api/screen/demo-build"), ("sessions-index", "/api/sessions-index")):
        get(name, path)
    st, raw = fetch("/api/screen/demo-build/stream")
    print("GET /api/screen/demo-build/stream ->", st, raw[:300])
    lines = [json.loads(x) for x in sse("/events", 4)]
    save("events", "/events", 200, lines)
    with open(os.path.join(tmp, "state", "events.jsonl"), encoding="utf-8") as f:
        focus = [l for l in f.read().splitlines() if json.loads(l).get("state") == "focus"]
    with open(os.path.join(out, "bus-focus.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(focus) + "\n")
    print("focus lines:", focus)
    with open(os.path.join(out, "meta.json"), "w") as f:
        json.dump({"self": me, "host": host, "port": port, "tmp": tmp, "now": now,
                   "tmux": subprocess.run(["tmux", "-V"], capture_output=True, text=True).stdout.strip()}, f)
finally:
    try:
        os.killpg(p.pid, 15); p.wait(5)
    except Exception:
        try:
            os.killpg(p.pid, 9)
        except Exception:
            pass
    subprocess.run(["tmux", "-L", label, "-f", "/dev/null", "kill-server"], capture_output=True)
    log.flush()
    print("stemd log tail:", open(os.path.join(tmp, "stemd.log")).read()[-1500:])
    shutil.rmtree(tmp, ignore_errors=True)
    s = socket.socket(); s.settimeout(1)
    print("torn down; port free:", s.connect_ex(("127.0.0.1", port)) != 0); s.close()
