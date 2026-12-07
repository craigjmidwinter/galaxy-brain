#!/usr/bin/env bash
# tools/h1_send_bench.sh [N] — measure rubric row H1, local half:
#   "stem-send delivers a 4 kB prompt byte-exact and submitted, 20 of 20".
#
# Everything runs in scratch, and nothing here can reach a real session:
#   * a PRIVATE tmux server (tmux -L h1-scratch-<pid>-<rand> -f /dev/null), reached
#     only through a wrapper named in $COCKPIT_TMUX, which every brainstem tmux
#     call uses; TMUX/TMUX_PANE are unset and TMUX_TMPDIR points into scratch, so
#     even a bare `tmux` would find no server;
#   * a scratch CC_COCKPIT_STATE and HOME, and stemd with --no-http --no-nudge
#     --no-watch; STEM_CONTROL_PORT is a scratch port for the tcp transport;
#   * one pane running tools/h1_fake_composer.py as `claude`: a raw-mode
#     composer that writes what it holds at each Enter to sub-<n>.bin, shows a
#     long multi-line text as a paste chip (as Claude Code does), and shows a
#     turn spinner for 3 s after each Enter.
#
# For each run k it builds a distinct 4096-byte UTF-8 prompt (several lines,
# multi-byte characters), sends it with `stem-send --wait` through stemd's
# queue, and checks: stem-send exited 0 (`sent`), sub-<k>.bin exists (the
# submitted marker), it is byte-identical to the prompt (cmp), there is no
# sub-<k+1>.bin (no second Enter) and no control byte reached the composer.
#
#   H1_N=3 tools/h1_send_bench.sh     or     tools/h1_send_bench.sh 3
#   H1_KEEP=1 keeps the scratch directory and prints its path; H1_TMP picks its
#   parent (default /tmp, kept short for the unix socket paths under it).
#
# Exit 0 only when every run is byte-exact AND submitted. stemd spaces sends to
# one pane by SEND_GAP (4.5 s), so N=20 takes about two minutes.
# The remote half of H1 (a runner across the federation) is not measured here.
set -u

N=${1:-${H1_N:-20}}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
BIN=$ROOT/bin
if ! command -v tmux >/dev/null 2>&1; then
    echo "h1_send_bench: tmux is not installed; nothing measured"
    exit 2
fi
case "$N" in ''|*[!0-9]*) echo "h1_send_bench: N must be a number"; exit 2;; esac

# A SHORT base, not $TMPDIR: the tmux socket and stemd's unix socket live under
# it, and a unix socket path is capped near 104 bytes (sun_path).
WORK=$(mktemp -d "${H1_TMP:-/tmp}/h1b.XXXXXX") || exit 2
if [ ${#WORK} -gt 60 ]; then
    echo "h1_send_bench: $WORK is too long for a unix socket path; set H1_TMP shorter"
    rmdir "$WORK"; exit 2
fi
SOCK="h1-scratch-$$-$RANDOM"
SESSION=h1bench
STATE=$WORK/state
SUBS=$WORK/subs
mkdir -p "$STATE" "$SUBS" "$WORK/home" "$WORK/tmuxdir" "$WORK/runs"
chmod 700 "$WORK" "$WORK/tmuxdir"
printf '#!/bin/sh\nexec tmux -L %s -f /dev/null "$@"\n' "$SOCK" > "$WORK/tmux"
chmod 755 "$WORK/tmux"

unset TMUX TMUX_PANE GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE
export COCKPIT_TMUX=$WORK/tmux
export CC_COCKPIT_STATE=$STATE
export HOME=$WORK/home
export TMUX_TMPDIR=$WORK/tmuxdir
export STEM_CONTROL_PORT=$((20000 + RANDOM % 30000))

STEMD_PID=""
cleanup() {
    if [ -n "$STEMD_PID" ]; then
        kill "$STEMD_PID" 2>/dev/null
        wait "$STEMD_PID" 2>/dev/null
    fi
    "$WORK/tmux" kill-server 2>/dev/null
    if [ "${H1_KEEP:-0}" = "1" ]; then
        echo "h1_send_bench: scratch kept at $WORK"
    else
        rm -rf "$WORK"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# The pane: the fake composer, named `claude` so tmux reports it as an agent.
"$WORK/tmux" new-session -d -s "$SESSION" -x 220 -y 60 \
    "exec bash -c 'exec -a claude python3 -I \"\$0\" \"\$1\"' '$ROOT/tools/h1_fake_composer.py' '$SUBS'" \
    || { echo "h1_send_bench: could not start the private tmux server"; exit 2; }
cmd=""
for _ in $(seq 1 50); do
    cmd=$("$WORK/tmux" display-message -p -t "$SESSION" '#{pane_current_command}' 2>/dev/null)
    [ "$cmd" = "claude" ] && break
    sleep 0.1
done
if [ "$cmd" != "claude" ]; then
    echo "h1_send_bench: the pane reports '$cmd', not claude; stemd would not treat it as an agent"
    exit 2
fi

python3 "$BIN/stemd" --no-http --no-nudge --no-watch > "$WORK/stemd.log" 2>&1 &
STEMD_PID=$!
up=0
for _ in $(seq 1 100); do
    if python3 "$BIN/stemd" --status > /dev/null 2>&1; then up=1; break; fi
    kill -0 "$STEMD_PID" 2>/dev/null || break
    sleep 0.1
done
if [ "$up" != 1 ]; then
    echo "h1_send_bench: scratch stemd did not come up; its log:"
    sed 's/^/    /' "$WORK/stemd.log" | tail -20
    exit 2
fi

# A distinct prompt per run, exactly 4096 bytes of UTF-8: several lines, multi-
# byte characters, no edge whitespace (stem-send strips it), no token starting
# with "--" (stem-send reads that as a misplaced flag), no row starting with a
# prompt glyph, no box-drawing rule.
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
    body = "\n".join(out + ([" ".join(line)] if line else []) + [tail])
    if len(body.encode("utf-8")) >= 4096 - 40:
        break
body = "\n".join(out + ([" ".join(line)] if line else []))
pad = 4096 - len((body + "\n" + tail).encode("utf-8")) - 1
body = body + "\n" + "z" * pad + " " + tail
raw = body.encode("utf-8")
assert len(raw) == 4096 and body == body.strip(), len(raw)
open(path, "wb").write(raw)
PY
}

exact=0
submitted=0
confirmed=0
for k in $(seq 1 "$N"); do
    P=$WORK/runs/prompt-$k.bin
    make_prompt "$k" "$P" || { echo "h1_send_bench: could not build prompt $k"; exit 2; }
    out=$WORK/runs/send-$k.log
    python3 "$BIN/stem-send" --wait --wait-secs 120 "$SESSION" "$(cat "$P")" > "$out" 2>&1
    rc=$?
    sub=$SUBS/sub-$k.bin
    # The verdict is on the bus before the turn ends; give the composer a beat
    # to show whether a stray second Enter followed.
    sleep 0.5
    is_sub=0; is_exact=0; extra=0
    [ -f "$sub" ] && is_sub=1
    [ "$is_sub" = 1 ] && cmp -s "$P" "$sub" && is_exact=1
    [ -f "$SUBS/sub-$((k + 1)).bin" ] && extra=1
    [ -s "$SUBS/control.log" ] && extra=1
    verdict=$(grep -o -- '-> SENT[^:]*' "$out" | head -1)
    case "$verdict" in *"NOT CONFIRMED"*) ;; "-> SENT") confirmed=$((confirmed + 1));; esac
    ok=0
    if [ "$rc" = 0 ] && [ "$is_sub" = 1 ] && [ "$is_exact" = 1 ] && [ "$extra" = 0 ]; then ok=1; fi
    [ "$is_sub" = 1 ] && submitted=$((submitted + 1))
    [ "$ok" = 1 ] && exact=$((exact + 1))
    got=$( [ "$is_sub" = 1 ] && wc -c < "$sub" | tr -d ' ' || echo -)
    printf 'run %2d: stem-send rc %d, %s, submitted %s, %s bytes received, byte-exact %s%s\n' \
        "$k" "$rc" "${verdict:-no verdict}" "$([ $is_sub = 1 ] && echo yes || echo NO)" \
        "$got" "$([ $is_exact = 1 ] && echo yes || echo NO)" \
        "$([ $extra = 1 ] && echo ', EXTRA input reached the composer' || true)"
    if [ "$ok" != 1 ]; then
        grep -E '^stem-send:|-> SENT' "$out" | cut -c1-240 | sed 's/^/    | /'
    fi
done

echo "H1 local: $exact/$N byte-exact (submitted $submitted/$N, stemd confirmed $confirmed/$N)"
[ "$exact" = "$N" ]
