#!/usr/bin/env bash
# tools/h1_remote_bench.sh [N] - measure rubric row H1, REMOTE half, on one machine with two scratch states:
#   a send into a session on ANOTHER host (design: katra/tasks/2026-11-29-h1-remote-half-sending-into-a-session-on-another-host.md,
#   way A) delivers a 4 kB prompt byte-exact and submitted, N of N, and every negative types NOTHING.
#
# Two machines are stood in for by two scratch states, "box-a" (the sender) and "box-b" (the target), each with its own stemd.
# The federation mirror is stood in for by tools/h1_remote_relay.py, which carries what the mirror carries (the request out, the
# target's answers back) and builds every copy with galaxy-brain's own federation.mirrored_line (the allow-list and the `origin`
# stamp the real mirror applies), so the copies are the real mirror's output; only its transport is a file copy. Each scratch GB_STATE's `runner-name` gives its stemd its host name.
# So this measures stemd's remote-send logic, the door, the guard and the typing end to end; it does NOT measure the real mirror
# (its latency, 5-8 s one way on the lab LAN, is added to every number here).
#
# Everything in scratch, nothing can reach a real session: a PRIVATE tmux server (-L, -f /dev/null) behind a wrapper named in
# COCKPIT_TMUX, TMUX unset, scratch HOME and states, scratch tcp control ports, stemd --no-http --no-nudge --no-watch. The only
# sessions are on the scratch server; the only kill-server is on that private label.
#
# Positives: N distinct 4096-byte multi-byte prompts, `stem-send --host box-b --wait` on A; the fake composer on B must hold
# byte-identical text at its single Enter, no second Enter, no control byte, and stem-send must exit 0 only after B's `sent` is on
# A's bus. The end-to-end seconds per run are printed (min / median / max).
# Negatives (each: the exit code, the reason carried back, and the composer received NOTHING new):
#   not on the allow file; the same request redelivered (typed once); a dialog on the target; a text over the byte limit
#   (a multi-byte one: under it in characters, over it in bytes); the target stemd down (sender exits 3; delivered once, late,
#   when it returns, inside the request's 300 s life).
#
#   H1_N=3 tools/h1_remote_bench.sh     or     tools/h1_remote_bench.sh 3        (H1_KEEP=1 keeps the scratch)
# Exit 0 only when every positive is byte-exact AND submitted and every negative held. N=20 takes about two minutes (SEND_GAP 4.5 s).
set -u

N=${1:-${H1_N:-20}}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
BIN=$ROOT/bin
if ! command -v tmux >/dev/null 2>&1; then echo "h1_remote_bench: tmux is not installed; nothing measured"; exit 2; fi
case "$N" in ''|*[!0-9]*) echo "h1_remote_bench: N must be a number"; exit 2;; esac

WORK=$(mktemp -d "${H1_TMP:-/tmp}/h1r.XXXXXX") || exit 2
if [ ${#WORK} -gt 60 ]; then echo "h1_remote_bench: $WORK is too long for a unix socket path; set H1_TMP shorter"; rmdir "$WORK"; exit 2; fi
SOCK="h1r-scratch-$$-$RANDOM"
SA=$WORK/a; SB=$WORK/b; SUBS=$WORK/subs
mkdir -p "$SA" "$SB" "$SUBS" "$WORK/home" "$WORK/tmuxdir" "$WORK/runs"
chmod 700 "$WORK" "$WORK/tmuxdir" "$SA" "$SB"
printf '#!/bin/sh\nexec tmux -L %s -f /dev/null "$@"\n' "$SOCK" > "$WORK/tmux"
chmod 755 "$WORK/tmux"
# The allow file names the sender AND the exact target sessions (condition 5): it replaces the v1 default here, so the bench
# measures the explicit path. Each state's runner-name is its host name.
printf 'box-a h1target,h1dialog,conductor\n' > "$SB/send-hosts"; chmod 600 "$SB/send-hosts"
printf 'box-a\n' > "$SA/runner-name"; printf 'box-b\n' > "$SB/runner-name"
# Condition 2: A signs with its galaxy-brain identity, and B's galaxy-brain pins A as its conductor by fingerprint.
mkdir -p "$SA/peer"; ssh-keygen -q -t ed25519 -N '' -C '' -f "$SA/peer/key" || { echo "h1_remote_bench: needs ssh-keygen"; exit 2; }
mv "$SA/peer/key.pub" "$SA/peer/pub"
FP=$(ssh-keygen -lf "$SA/peer/pub" | awk '{print $2}')
printf '{"name": "box-a", "fingerprint": "%s"}\n' "$FP" > "$SB/conductor.json"

unset TMUX TMUX_PANE GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE
export COCKPIT_TMUX=$WORK/tmux HOME=$WORK/home TMUX_TMPDIR=$WORK/tmuxdir
PORT_A=$((20000 + RANDOM % 15000)); PORT_B=$((PORT_A + 1 + RANDOM % 1000))
ea() { env CC_COCKPIT_STATE="$SA" GB_STATE="$SA" STEM_CONTROL_PORT="$PORT_A" "$@"; }
eb() { env CC_COCKPIT_STATE="$SB" GB_STATE="$SB" STEM_CONTROL_PORT="$PORT_B" "$@"; }

PID_A=""; PID_B=""; PID_R=""
cleanup() {
    for p in $PID_R $PID_A $PID_B; do kill "$p" 2>/dev/null; wait "$p" 2>/dev/null; done
    "$WORK/tmux" kill-server 2>/dev/null
    if [ "${H1_KEEP:-0}" = "1" ]; then echo "h1_remote_bench: scratch kept at $WORK"; else rm -rf "$WORK"; fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# B's panes: the fake composer as `claude` (session h1target), and a pane painting a permission dialog (session h1dialog).
"$WORK/tmux" new-session -d -s h1target -x 220 -y 60 \
    "exec bash -c 'exec -a claude python3 -I \"\$0\" \"\$1\"' '$ROOT/tools/h1_fake_composer.py' '$SUBS'" \
    || { echo "h1_remote_bench: could not start the private tmux server"; exit 2; }
"$WORK/tmux" new-session -d -s h1dialog -x 160 -y 50 \
    "exec bash -c 'exec -a claude python3 -I -c \"import sys,time;sys.stdout.write(open(sys.argv[1],encoding=\\\"utf-8\\\").read());sys.stdout.flush();time.sleep(100000)\" \"\$0\"' '$ROOT/fixtures/panes/dialog-trust-folder.txt'" \
    || { echo "h1_remote_bench: could not start the dialog pane"; exit 2; }
for s in h1target h1dialog; do
    cmd=""
    for _ in $(seq 1 50); do
        cmd=$("$WORK/tmux" display-message -p -t "$s" '#{pane_current_command}' 2>/dev/null)
        [ "$cmd" = "claude" ] && break
        sleep 0.1
    done
    [ "$cmd" = "claude" ] || { echo "h1_remote_bench: $s reports '$cmd', not claude"; exit 2; }
done

start_stemd() { # which: a|b
    # `env ... python3 &` directly, not through ea/eb (a shell function would background a subshell, and $! would be its pid,
    # not stemd's: the kill below and the cleanup would leave stemd running)
    if [ "$1" = a ]; then env CC_COCKPIT_STATE="$SA" GB_STATE="$SA" STEM_CONTROL_PORT="$PORT_A" python3 "$BIN/stemd" --no-http --no-nudge --no-watch > "$WORK/stemd-a.log" 2>&1 & PID_A=$!
    else env CC_COCKPIT_STATE="$SB" GB_STATE="$SB" STEM_CONTROL_PORT="$PORT_B" python3 "$BIN/stemd" --no-http --no-nudge --no-watch > "$WORK/stemd-b.log" 2>&1 & PID_B=$!; fi
    for _ in $(seq 1 100); do
        if [ "$1" = a ]; then ea python3 "$BIN/stemd" --status >/dev/null 2>&1 && return 0
        else eb python3 "$BIN/stemd" --status >/dev/null 2>&1 && return 0; fi
        sleep 0.1
    done
    echo "h1_remote_bench: scratch stemd $1 did not come up"; sed 's/^/    /' "$WORK/stemd-$1.log" | tail -20; return 1
}
start_stemd a || exit 2
start_stemd b || exit 2
start_relay() { python3 "$ROOT/tools/h1_remote_relay.py" "$@" "$SA/events.jsonl" "$SB/events.jsonl" & PID_R=$!; }
start_relay

make_prompt() {
    python3 -I - "$1" "$2" <<'PY'
import sys
k, path = int(sys.argv[1]), sys.argv[2]
head = "H1 bench run %02d: begin." % k
tail = "H1 bench run %02d: end." % k
words = ("café naïve über résumé — the quick brown fox jumps over "
         "the lazy dog; 0123456789 (parens) [brackets] {braces} 'quotes' \"double\" "
         "path/to/file.py:42 a+b=c 50% #hash @at ~tilde ^caret &amp |pipe").split()
out, i, line = [head], 0, []
while True:
    w = words[i % len(words)]
    i += 1
    line.append(w)
    if len(line) == 12:
        out.append(" ".join(line))
        line = []
    body = " ".join(out + ([" ".join(line)] if line else []) + [tail])
    if len(body.encode("utf-8")) >= 4096 - 40:
        break
body = " ".join(out + ([" ".join(line)] if line else []))
pad = 4096 - len((body + " " + tail).encode("utf-8")) - 1
body = body + " " + "z" * pad + " " + tail    # ONE line: a remote send is typed as one line (condition 1 folds CR/LF)
raw = body.encode("utf-8")
assert len(raw) == 4096 and body == body.strip(), len(raw)
open(path, "wb").write(raw)
PY
}


fail=0
note() { printf '%s\n' "$*"; }
subs_count() { ls "$SUBS"/sub-*.bin 2>/dev/null | wc -l | tr -d ' '; }

exact=0; submitted=0
: > "$WORK/secs"
for k in $(seq 1 "$N"); do
    P=$WORK/runs/prompt-$k.bin
    make_prompt "$k" "$P" || { echo "h1_remote_bench: could not build prompt $k"; exit 2; }
    out=$WORK/runs/send-$k.log
    t0=$(python3 -c 'import time;print(time.time())')
    ea python3 "$BIN/stem-send" --host box-b --wait --wait-secs 180 h1target "$(cat "$P")" > "$out" 2>&1
    rc=$?
    t1=$(python3 -c 'import time;print(time.time())')
    sleep 0.5
    sub=$SUBS/sub-$k.bin
    is_sub=0; is_exact=0; extra=0
    [ -f "$sub" ] && is_sub=1
    [ "$is_sub" = 1 ] && cmp -s "$P" "$sub" && is_exact=1
    [ -f "$SUBS/sub-$((k + 1)).bin" ] && extra=1
    [ -s "$SUBS/control.log" ] && extra=1
    [ "$is_sub" = 1 ] && submitted=$((submitted + 1))
    ok=0
    [ "$rc" = 0 ] && [ "$is_sub" = 1 ] && [ "$is_exact" = 1 ] && [ "$extra" = 0 ] && ok=1
    [ "$ok" = 1 ] && exact=$((exact + 1)) && python3 -c "print(round($t1-$t0,1))" >> "$WORK/secs"
    printf 'run %2d: stem-send --host rc %d, submitted %s, byte-exact %s%s\n' "$k" "$rc" \
        "$([ $is_sub = 1 ] && echo yes || echo NO)" "$([ $is_exact = 1 ] && echo yes || echo NO)" \
        "$([ $extra = 1 ] && echo ', EXTRA input reached the composer' || true)"
    [ "$ok" = 1 ] || { grep -E '^stem-send:|SENT|REQUESTED' "$out" | cut -c1-240 | sed 's/^/    | /'; fail=1; }
done
note "H1 remote: $exact/$N byte-exact and submitted ($submitted/$N submitted)"
python3 - "$WORK/secs" <<'PY'
import sys
v = sorted(float(x) for x in open(sys.argv[1]).read().split())
if v:
    print("end-to-end seconds per send (relay is a file copy, add the real mirror's one-way delay): min %.1f, median %.1f, max %.1f" % (v[0], v[len(v) // 2], v[-1]))
PY

# ---- the negatives: each must type nothing new on B ------------------------------------------------------------------
neg() { # name want_rc_regex reason_regex  -- command...
    name=$1; want=$2; why=$3; shift 3
    before=$(subs_count); ctl=$(wc -c < "$SUBS/control.log" 2>/dev/null || echo 0)
    out=$("$@" 2>&1); rc=$?
    sleep 1
    after=$(subs_count); ctl2=$(wc -c < "$SUBS/control.log" 2>/dev/null || echo 0)
    if echo "$rc" | grep -Eq "^($want)$" && echo "$out" | grep -Eiq "$why" && [ "$before" = "$after" ] && [ "$ctl" = "$ctl2" ]; then
        note "PASS  negative: $name (rc $rc, nothing typed)"
    else
        note "FAIL  negative: $name (rc $rc, want $want; reason wanted /$why/; composer $before -> $after submissions)"
        echo "$out" | cut -c1-240 | sed 's/^/    | /'; fail=1
    fi
}
SEND="ea python3 $BIN/stem-send --host box-b --wait --wait-secs 40"

neg "a dialog on the target is refused (a reason code, never the dialog's own text)" 2 "send-refused|refused" $SEND h1dialog "go ahead"
neg "a leading ! is refused before it is recorded (condition 1)" 1 "may not start with" $SEND h1target "!echo pwned"
neg "a leading / is refused before it is recorded" 1 "may not start with" $SEND h1target "/clear"
neg "a session the allow file does not list is refused (condition 5)" 2 "session-not-allowed" $SEND h1other "not listed"
neg "the conductor is refused even when listed (condition 5)" 2 "protected-session" $SEND conductor "listed but protected"
neg "a text over the byte limit is refused before it is recorded" 1 "too long|limit" $SEND h1target "$(python3 -c 'print("x" * 16001)')"
neg "a multi-byte text under the limit in characters, over it in bytes" 1 "too long|limit" $SEND h1target "$(python3 -c 'print(chr(233) * 8001)')"

# not on the allow file: B re-reads send-hosts within 5 s
printf 'box-z h1target\n' > "$SB/send-hosts"; sleep 6.5
neg "a sender not on the target's allow file is refused" 2 "host-not-allowed" $SEND h1target "from nobody"
printf 'box-a h1target,h1dialog,conductor\n' > "$SB/send-hosts"; sleep 6.5
# the opt-out (on the conductor, the fleet kill switch): nothing is recorded; then the target's own opt-out refuses
: > "$SA/remote-send-off"
neg "with the sender's remote-send-off nothing is recorded (the kill switch)" 1 "switched off" $SEND h1target "switch off"
rm -f "$SA/remote-send-off"
: > "$SB/remote-send-off"
neg "with the target's remote-send-off it refuses (the opt-out)" 2 "switched-off" $SEND h1target "target off"
rm -f "$SB/remote-send-off"

# a mirror that redelivers: the same request line appended to B's bus again and again must type once
kill "$PID_R" 2>/dev/null; wait "$PID_R" 2>/dev/null
before=$(subs_count)
start_relay --replay 3
out=$($SEND h1target "replayed once" 2>&1); rc=$?
sleep 3
after=$(subs_count)
if [ "$rc" = 0 ] && [ $((after - before)) = 1 ] && [ "$(grep -c 'replayed once' "$SUBS"/sub-*.bin 2>/dev/null | awk -F: '{s+=$2} END {print s+0}')" = 1 ]; then
    note "PASS  negative: a request redelivered 3 times is typed once"
else
    note "FAIL  negative: replay (rc $rc, submissions $before -> $after)"; echo "$out" | sed 's/^/    | /'; fail=1
fi
kill "$PID_R" 2>/dev/null; wait "$PID_R" 2>/dev/null; start_relay

# the target stemd down: the sender exits 3; the request, inside its life, is delivered once when the target returns
kill "$PID_B" 2>/dev/null; wait "$PID_B" 2>/dev/null
before=$(subs_count)
out=$(ea python3 "$BIN/stem-send" --host box-b --wait --wait-secs 8 h1target "sent while down" 2>&1); rc=$?
after=$(subs_count)
if [ "$rc" = 3 ] && [ "$before" = "$after" ]; then
    note "PASS  negative: target stemd down: the sender exits 3 and nothing was typed"
else
    note "FAIL  negative: target down (rc $rc, submissions $before -> $after)"; echo "$out" | sed 's/^/    | /'; fail=1
fi
start_stemd b || exit 2
for _ in $(seq 1 60); do [ "$(subs_count)" -gt "$before" ] && break; sleep 1; done
sleep 2
if [ "$(subs_count)" = $((before + 1)) ]; then
    note "PASS  the request made while the target was down was delivered once, late, when it came back"
else
    note "FAIL  late delivery (submissions $before -> $(subs_count), want $((before + 1)))"; fail=1
fi

[ "$exact" = "$N" ] && [ "$fail" = 0 ] && { note "H1 remote: PASS"; exit 0; }
note "H1 remote: FAIL"; exit 1
