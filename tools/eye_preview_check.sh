#!/bin/sh
# eye_preview_check.sh: the preview's smoke (EPIC-read-only RO-16). A smoke, not a gate. Linux.
#
#   tools/eye_preview_check.sh
#
# Builds the preview (`tools/eye_build.sh --preview`: tags readonly,preview) for this host, starts a
# SCRATCH stemd from this checkout's brainstem/bin/stemd on 127.0.0.1:7431 (the only address the
# preview dials) under a temporary HOME, CC_COCKPIT_STATE, GB_STATE and TMUX_TMPDIR (a private `-L` tmux
# server with one disposable session), as tools/eye_capture_legacy7431.py does; runs
# the preview in a pty, closes the keys page a new machine opens on, and waits for a frame with the
# session's name and `preview: not gated`; types
# `:q` and Enter; asserts a clean exit; and tears everything down. If 7431 is already taken on this
# host it stops and says so: it never touches a stemd it did not start.
#
# Last line: `PREVIEW-SMOKE PASS <sha>` or `PREVIEW-SMOKE FAIL <sha>` (exit 1).
# Run it on a test machine only; never on one whose stemd is in use.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
mod="$root/minds-eye/eye-go"
sha=$(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)
command -v go >/dev/null 2>&1 || { echo "eye_preview_check: no go on PATH" >&2; exit 2; }
py=$(command -v python3) || { echo "eye_preview_check: no python3 on PATH" >&2; exit 2; }
[ "$(uname -s)" = Linux ] || { echo "eye_preview_check: Linux only" >&2; exit 2; }

if ! out=$(sh "$root/tools/eye_build.sh" --preview 2>&1); then
	printf '%s\n' "$out"
	echo "PREVIEW-SMOKE FAIL $sha (build)"
	exit 1
fi
printf '%s\n' "$out"
bin="$mod/dist/readonly+preview/$(go env GOOS)-$(go env GOARCH)/eye-go"
echo "version: $("$bin" --version)"

rc=0
"$py" - "$root" "$bin" <<'PY' || rc=$?
import os, pty, re, select, shutil, signal, socket, struct, subprocess, sys, tempfile, time, fcntl, termios
import urllib.request

root, binary = sys.argv[1], sys.argv[2]
SESSION = "ro16c-smoke"

def port_taken():
    s = socket.socket()
    s.settimeout(1)
    try:
        return s.connect_ex(("127.0.0.1", 7431)) == 0
    finally:
        s.close()

if port_taken():
    print("127.0.0.1:7431 is in use on this host: the preview dials only 7431, so the smoke stops here "
          "(nothing was started)")
    sys.exit(4)

tmp = tempfile.mkdtemp(prefix="ro16c-")
env = dict(os.environ)
env.pop("TMUX", None)
env.pop("TMUX_PANE", None)
env.update(HOME=os.path.join(tmp, "home"), USERPROFILE=os.path.join(tmp, "home"), CC_COCKPIT_STATE=os.path.join(tmp, "state"),
           GB_STATE=os.path.join(tmp, "gb"), TMUX_TMPDIR=os.path.join(tmp, "tmux"))
for d in ("HOME", "CC_COCKPIT_STATE", "GB_STATE", "TMUX_TMPDIR"):
    os.makedirs(env[d], mode=0o700, exist_ok=True)

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(root, "tools"))
from eye_private_tmux import private_tmux
label = private_tmux(tmp, env)

def sh(*a):
    return subprocess.run(a, env=env, capture_output=True, text=True, timeout=20)

stemd = None
eye = None
fd = None
ok = False
try:
    sh("tmux", "new-session", "-d", "-s", SESSION, "-x", "100", "-y", "30", "echo smoke here; sleep 900")
    print("tmux sessions:", sh("tmux", "ls").stdout.strip())
    log = open(os.path.join(tmp, "stemd.log"), "w")
    stemd = subprocess.Popen([os.path.join(root, "brainstem/bin/stemd"), "--port", "7431", "--loopback-only",
                              "--no-nudge", "--no-watch"], env=env, stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
    up = False
    for _ in range(60):
        if stemd.poll() is not None:
            break
        try:
            urllib.request.urlopen("http://127.0.0.1:7431/api/health", timeout=1).read()
            up = True
            break
        except Exception:
            time.sleep(0.5)
    print("scratch stemd on 127.0.0.1:7431 up:", up)
    if not up:
        log.flush()
        print(open(os.path.join(tmp, "stemd.log")).read()[-2000:])
        sys.exit(1)
    time.sleep(4)  # one survey, so the fleet has the session

    eenv = dict(env, TERM="xterm-256color")
    eenv.pop("NO_COLOR", None)
    pid, fd = pty.fork()
    if pid == 0:
        os.execve(binary, [binary], eenv)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
    eye = pid
    raw = b""
    ansi = re.compile(rb"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]")

    def pump(seconds, until=None):
        global raw
        end = time.time() + seconds
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return False
                if not chunk:
                    return False
                raw += chunk
                # Answer a terminal query (cursor position, background colour) so nothing waits.
                if b"\x1b[6n" in chunk:
                    os.write(fd, b"\x1b[1;1R")
                if b"\x1b]11;?" in chunk:
                    os.write(fd, b"\x1b]11;rgb:0000/0000/0000\x1b\\")
                if until and until(ansi.sub(b"", raw)):
                    return True
        return False

    # A new machine opens on the keys page (once, by itself), which covers the sessions: close it first.
    HELP = b"esc closes help"
    pump(25, lambda t: b"preview: not gated" in t and (HELP in t or SESSION.encode() in t))
    if HELP in ansi.sub(b"", raw):
        print("the keys page opened by itself: closing it")
        os.write(fd, b"\x1b")
    shown = lambda t: SESSION.encode() in t and b"preview: not gated" in t
    seen = shown(ansi.sub(b"", raw)) or pump(25, shown)
    text = ansi.sub(b"", raw).decode("utf-8", "replace")
    print("first frame: session %r and 'preview: not gated' %s" % (SESSION, "seen" if seen else "NOT seen"))
    if not seen:
        print(text[-3000:])
        sys.exit(1)
    for line in text.splitlines():
        if "preview: not gated" in line or SESSION in line:
            print("  |", line.strip()[:160])
    os.write(fd, b":")
    time.sleep(0.2)
    os.write(fd, b"q")
    time.sleep(0.2)
    os.write(fd, b"\r")
    status = None
    end = time.time() + 10
    while time.time() < end:
        pump(0.2)
        wpid, st = os.waitpid(eye, os.WNOHANG)
        if wpid == eye:
            status = st
            eye = None
            break
    if status is None:
        print("the preview did not exit within 10 s of :q")
        sys.exit(1)
    code = os.waitstatus_to_exitcode(status)
    print("exit after :q:", code)
    if code != 0:
        print(ansi.sub(b"", raw).decode("utf-8", "replace")[-1500:])
        sys.exit(1)
    ok = True
finally:
    if eye is not None:
        try:
            os.kill(eye, signal.SIGKILL)
            os.waitpid(eye, 0)
        except Exception:
            pass
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    if stemd is not None:
        try:
            os.killpg(stemd.pid, signal.SIGTERM)
            stemd.wait(5)
        except Exception:
            try:
                os.killpg(stemd.pid, signal.SIGKILL)
            except Exception:
                pass
    sh("tmux", "-L", label, "-f", "/dev/null", "kill-server")
    shutil.rmtree(tmp, ignore_errors=True)
    print("torn down: stemd, tmux server, temp tree; 7431 free again:", not port_taken())
sys.exit(0 if ok else 1)
PY

case "$rc" in
0) echo "PREVIEW-SMOKE PASS $sha" ;;
4) echo "PREVIEW-SMOKE FAIL $sha (127.0.0.1:7431 taken on this host)"; exit 1 ;;
*) echo "PREVIEW-SMOKE FAIL $sha"; exit 1 ;;
esac
