#!/bin/sh
# stemd_idle_bench.sh: how much CPU an IDLE stemd burns, measured, against a scratch world.
#
#   tools/stemd_idle_bench.sh BIN_DIR LABEL [BUS_MB] [SESSIONS] [MEASURE_S] [WARM_MAX_S]
#
# Starts BIN_DIR/stemd against a scratch state home holding a synthetic BUS_MB bus (default 300),
# a private tmux server (its own TMUX_TMPDIR) with SESSIONS quiet sessions (default 12), one busy
# session that prints every second, and a pane labelled as the Conductor's whose cursor trails
# the bus by 512 KiB of heartbeat noise ending in one unread mail line (a Conductor that is busy
# with mail it has not read: the drain gate judges that tail on every pass).
# The Conductor pane shows no composer, so nothing is ever typed into anything. It waits out the
# startup folds (at least STEMD_BENCH_WARM_MIN seconds, default 60, then until two 10 s slices of
# stemd CPU agree; at most WARM_MAX_S, default 300), then measures MEASURE_S (default 60) seconds
# of idle and prints one line:
#
#   LABEL stemd_cpu_s=… children_cpu_s=… tmux_server_cpu_s=… total_cpu_s=… pct_core=… tmux_calls=… [by command]
#
# stemd_cpu_s is the daemon's own utime+stime; children_cpu_s is what its tmux client
# subprocesses cost it (cutime+cstime); tmux_server_cpu_s is the private tmux server's. Every
# tmux call stemd makes goes through a counting wrapper ($COCKPIT_TMUX), so the line also says
# how many calls of each kind the window held, and stemd's CPU per 10 s slice shows whether the
# window was flat. STEMD_BENCH_PROFILE=1 adds CPU by thread and the hottest stack tops.
#
# NOTHING OUTSIDE THE SCRATCH DIRECTORY IS READ OR WRITTEN: HOME, CC_COCKPIT_STATE, GB_STATE and
# TMUX_TMPDIR all point into it, TMUX and TMUX_PANE are unset, and the whole directory (the
# synthetic bus included) is removed on exit. stemd runs with its working directory there too,
# so nothing it runs against its working directory lands in the checkout (a git index lock
# left by a killed child did, once). Linux only (/proc). Run it on a test node, never
# beside a live fleet.
set -u

BIN=${1:?usage: stemd_idle_bench.sh BIN_DIR LABEL [BUS_MB] [SESSIONS] [MEASURE_S] [WARM_MAX_S]}
LABEL=${2:?label}
MB=${3:-300}
N=${4:-12}
SECS=${5:-60}
WARM=${6:-300}
WARM_MIN=${STEMD_BENCH_WARM_MIN:-60}
BIN=$(cd "$BIN" && pwd) || exit 2
[ -x "$BIN/stemd" ] || { echo "no stemd in $BIN" >&2; exit 2; }
REAL_TMUX=$(command -v tmux) || { echo "no tmux" >&2; exit 2; }

S=$(mktemp -d "${TMPDIR:-/tmp}/stemd-idle-bench.XXXXXX") || exit 2
PID=""
cleanup() {
    [ -n "$PID" ] && kill "$PID" 2>/dev/null && sleep 1 && kill -9 "$PID" 2>/dev/null
    TMUX_TMPDIR="$S/tmux" "$REAL_TMUX" kill-server 2>/dev/null
    rm -rf "$S"
}
trap cleanup EXIT INT TERM

unset TMUX TMUX_PANE FABRIC_STATE GB_BUS FABRIC_BUS STEM_TRANSPORT
export HOME="$S/home" CC_COCKPIT_STATE="$S/state" GB_STATE="$S/fleetstate" TMUX_TMPDIR="$S/tmux"
mkdir -p "$HOME" "$CC_COCKPIT_STATE" "$GB_STATE" "$TMUX_TMPDIR" "$S/bin"
chmod 700 "$CC_COCKPIT_STATE" "$TMUX_TMPDIR"

# The counting wrapper: one line per call, its subcommand.
cat > "$S/bin/tmux" <<EOF
#!/bin/sh
printf '%s\n' "\$1" >> "$S/tmux-calls.log"
exec "$REAL_TMUX" "\$@"
EOF
chmod 755 "$S/bin/tmux"
export COCKPIT_TMUX="$S/bin/tmux"

# The synthetic bus: a realistic mix of line shapes, BUS_MB of it, then the unread tail.
python3 -I - "$CC_COCKPIT_STATE" "$MB" <<'PY' || exit 3
import json, os, sys
home, mb = sys.argv[1], int(sys.argv[2])
path = os.path.join(home, "events.jsonl")
target = mb * 1024 * 1024
ts = 1_700_000_000
shapes = [
    lambda i: {"ts": ts + i, "session": "lane-%d" % (i % 12), "window": "@%d" % (i % 12),
               "state": "done", "msg": "turn ended", "cwd": "/srv/lane-%d" % (i % 12),
               "ntype": "", "last_msg": "finished step %d; the next one is queued" % i},
    lambda i: {"ts": ts + i, "session": "", "state": "runner-health", "source": "runner/node-%d" % (i % 3),
               "origin": "node-%d" % (i % 3), "msg": "ok", "load": [0.4, 0.3, 0.2]},
    lambda i: {"ts": ts + i, "session": "lane-%d" % (i % 12), "state": "session-state", "source": "stemd",
               "liveness": {"host": "bench", "session": "lane-%d" % (i % 12), "state": "idle"}},
    lambda i: {"ts": ts + i, "session": "lane-%d" % (i % 12), "state": "sent", "source": "stemd",
               "msg": "delivered", "mid": "m%d" % i},
    lambda i: {"ts": ts + i, "session": "lane-%d" % (i % 12), "state": "working", "source": "hook",
               "origin": "node-1", "origin_offset": i, "last_msg": ""},
    lambda i: {"ts": ts + i, "session": "", "state": "job-done", "source": "runner/node-1",
               "job": {"id": "j%d" % i, "outcome": "done", "exit": 0, "requester": "lane-1"}},
]
with open(path, "wb") as f:
    i, size = 0, 0
    buf = []
    while size < target:
        line = (json.dumps(shapes[i % len(shapes)](i)) + "\n").encode()
        buf.append(line)
        size += len(line)
        i += 1
        if len(buf) >= 4096:
            f.write(b"".join(buf))
            buf = []
    f.write(b"".join(buf))
    cursor = f.tell()
    noise, n = [], 0
    while n < 512 * 1024:
        line = (json.dumps({"ts": ts + i + n, "session": "", "state": "runner-health",
                            "source": "runner/node-0", "msg": "ok"}) + "\n").encode()
        noise.append(line)
        n += len(line)
    f.write(b"".join(noise))
    f.write((json.dumps({"ts": ts + i, "session": "lane-3", "state": "done", "source": "hook",
                         "last_msg": "please review the diff"}) + "\n").encode())
with open(os.path.join(home, "events.cursor"), "w") as f:
    f.write("%d\n" % cursor)
print("bus: %.0f MB, %d unread bytes" % (os.path.getsize(path) / 1048576.0,
                                          os.path.getsize(path) - cursor))
PY

# The fleet: N quiet sessions, one busy one, and the Conductor's pane.
i=1
while [ "$i" -le "$N" ]; do
    "$REAL_TMUX" new-session -d -s "lane-$i" -x 160 -y 48 \
        "sh -c 'printf \"lane $i is waiting at a finished prompt\\n> \"; exec sleep 1000000'"
    i=$((i + 1))
done
"$REAL_TMUX" new-session -d -s busy -x 160 -y 48 "sh -c 'while :; do date; sleep 1; done'"
"$REAL_TMUX" new-session -d -s conductor -x 160 -y 48 "sh -c 'exec sleep 1000000'"
"$REAL_TMUX" set-option -p -t conductor @cc_role conductor
sleep 2
# Sanity: tmux stamps #{window_activity} on output and leaves a quiet window's alone.
a1=$("$REAL_TMUX" display-message -p -t lane-1 '#{window_activity}')
b1=$("$REAL_TMUX" display-message -p -t busy '#{window_activity}')
sleep 3
a2=$("$REAL_TMUX" display-message -p -t lane-1 '#{window_activity}')
b2=$("$REAL_TMUX" display-message -p -t busy '#{window_activity}')
echo "window_activity: quiet $a1 -> $a2 ($([ "$a1" = "$a2" ] && echo unchanged || echo MOVED)), busy $b1 -> $b2 ($([ "$b1" != "$b2" ] && echo moved || echo UNCHANGED))"

PORT=$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
CPORT=$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
export STEM_CONTROL_PORT="$CPORT"
# STEMD_BENCH_PROFILE=1: run stemd under a sampler that, over the measured window only,
# reports CPU by thread (from /proc, by the thread's target) and the hottest stack tops of
# the busiest threads. It costs CPU itself, so its pct_core is not comparable with a plain run.
if [ "${STEMD_BENCH_PROFILE:-0}" = 1 ]; then
cat > "$S/profiled.py" <<'PYP'
import collections, os, runpy, sys, threading, time, traceback
script, d = sys.argv[1], sys.argv[2]
sys.argv = [script] + sys.argv[3:]
hz = os.sysconf("SC_CLK_TCK")

def tcpu(tid):
    try:
        with open("/proc/self/task/%d/stat" % tid) as f:
            p = f.read().rsplit(")", 1)[1].split()
        return (int(p[11]) + int(p[12])) / hz
    except (OSError, ValueError, IndexError):
        return 0.0

def label(t):
    tg = getattr(t, "_target", None)
    return "%s:%s" % (t.name, getattr(tg, "__qualname__", "?"))

def sampler():
    while not os.path.exists(os.path.join(d, "profile.start")):
        time.sleep(0.2)
    me = threading.get_ident()
    base = {t.native_id: tcpu(t.native_id) for t in threading.enumerate() if t.native_id}
    stacks = collections.defaultdict(collections.Counter)
    while not os.path.exists(os.path.join(d, "profile.stop")):
        frames = sys._current_frames()
        for t in threading.enumerate():
            if t.ident == me or t.ident not in frames:
                continue
            st = traceback.extract_stack(frames[t.ident])[-3:]
            stacks[label(t)][" < ".join("%s:%d %s" % (os.path.basename(f.filename), f.lineno, f.name)
                                        for f in reversed(st))] += 1
        time.sleep(0.01)
    used = []
    for t in threading.enumerate():
        if t.native_id:
            used.append((tcpu(t.native_id) - base.get(t.native_id, 0.0), label(t)))
    used.sort(reverse=True)
    with open(os.path.join(d, "profile.txt"), "w") as f:
        f.write("cpu by thread over the window (s):\n")
        for s, name in used[:12]:
            f.write("  %6.2f  %s\n" % (s, name))
        for s, name in used[:3]:
            f.write("hottest stack tops, %s:\n" % name)
            for k, n in stacks[name].most_common(8):
                f.write("  %5d  %s\n" % (n, k))

threading.Thread(target=sampler, name="bench-sampler", daemon=True).start()
runpy.run_path(script, run_name="__main__")
PYP
(cd "$S" && exec python3 "$S/profiled.py" "$BIN/stemd" "$S" --port "$PORT") > "$S/stemd.out" 2>&1 &
else
(cd "$S" && exec python3 "$BIN/stemd" --port "$PORT") > "$S/stemd.out" 2>&1 &
fi
PID=$!

PROF=""; [ "${STEMD_BENCH_PROFILE:-0}" = 1 ] && PROF="$S"
python3 -I - "$PID" "$SECS" "$WARM" "$S/tmux-calls.log" "$LABEL" "$TMUX_TMPDIR" "$REAL_TMUX" "$WARM_MIN" "$PROF" <<'PY'
import collections, os, subprocess, sys, time
pid, secs, warm, log, label, tdir, real = (int(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]),
                                           sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7])
hz = os.sysconf("SC_CLK_TCK")
warm_min, prof = float(sys.argv[8]), sys.argv[9]

def cpu(p):
    with open("/proc/%d/stat" % p) as f:
        parts = f.read().rsplit(")", 1)[1].split()
    ut, st, cut, cst = (int(x) for x in parts[11:15])
    return (ut + st) / hz, (cut + cst) / hz

def calls():
    try:
        with open(log) as f:
            return collections.Counter(l.strip() for l in f if l.strip())
    except OSError:
        return collections.Counter()

server = int(subprocess.run([real, "display-message", "-p", "#{pid}"], capture_output=True, text=True,
                            env=dict(os.environ, TMUX_TMPDIR=tdir)).stdout.strip())
start = time.time()
prev, last = cpu(pid)[0], None
while True:     # the startup folds: at least WARM_MIN, then until two 10 s slices agree
    time.sleep(10)
    if not os.path.exists("/proc/%d" % pid):
        sys.exit("%s: stemd exited during warm-up" % label)
    now = cpu(pid)[0]
    used, prev = now - prev, now
    if time.time() - start > warm:
        break
    if time.time() - start >= warm_min and last is not None and abs(used - last) <= max(0.3, 0.25 * last):
        break
    last = used
warmed = time.time() - start
if prof:
    open(os.path.join(prof, "profile.start"), "w").close()
s0, c0 = cpu(pid)
t0 = cpu(server)[0]
k0 = calls()
slices, p = [], s0
for _ in range(int(secs // 10)):
    time.sleep(10)
    q = cpu(pid)[0]
    slices.append(q - p)
    p = q
time.sleep(secs - 10 * int(secs // 10))
if not os.path.exists("/proc/%d" % pid):
    sys.exit("%s: stemd exited during the measurement" % label)
s1, c1 = cpu(pid)
t1 = cpu(server)[0]
k1 = calls()
if prof:
    open(os.path.join(prof, "profile.stop"), "w").close()
d = k1 - k0
total = (s1 - s0) + (c1 - c0) + (t1 - t0)
print("%s stemd_cpu_s=%.2f children_cpu_s=%.2f tmux_server_cpu_s=%.2f total_cpu_s=%.2f "
      "pct_core=%.1f tmux_calls=%d %s (warm-up %.0f s, window %.0f s, stemd per 10 s: %s)"
      % (label, s1 - s0, c1 - c0, t1 - t0, total, 100.0 * total / secs, sum(d.values()),
         " ".join("%s=%d" % kv for kv in sorted(d.items())), warmed, secs,
         " ".join("%.2f" % x for x in slices)))
if prof:
    for _ in range(50):
        if os.path.exists(os.path.join(prof, "profile.txt")):
            time.sleep(0.5)
            print(open(os.path.join(prof, "profile.txt")).read(), end="")
            break
        time.sleep(0.2)
PY
rc=$?
echo "--- stemd.out (last 5 lines)"
tail -5 "$S/stemd.out"
exit $rc
