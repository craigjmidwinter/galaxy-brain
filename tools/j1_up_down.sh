#!/usr/bin/env bash
# J1: `gb up` twice, then `gb down` twice, on one machine, all in a scratch directory.
#
# What it asserts (and nothing else):
#   1. `gb up --dry-run` writes nothing to the bus, and prints the same rows each time.
#   2. `gb up` twice leaves ONE live session: the second request folds into the first
#      (same session key; the runner refuses a name that is already live).
#   3. `gb down` ends that session; a second `gb down` exits 0 and ends nothing ("already gone").
# The example file declares a session only. A job in .fabric.yml is posted AGAIN by every
# `gb up` (new job id each time), so it is not idempotent and is not asserted here.
#
# Scratch only: its own HOME and state dir, a loopback gbd on a free port, a private tmux
# server (GB_TMUX_SOCKET, never the default server), all removed on exit.
# Usage: tools/j1_up_down.sh        exit 0 = every check passed
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
gb="$here/galaxy-brain/bin/gb"
gbd="$here/galaxy-brain/bin/gbd"
example="$here/galaxy-brain/examples/fabric.yml"
T=$(mktemp -d); sock="j1ud$$"; pid=""; fails=0
cleanup() {
  if [ -n "$pid" ]; then
    kill "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null          # gbd writes "runner offline" as it exits; rm only after that
  fi
  env -u TMUX tmux -L "$sock" -f /dev/null kill-server 2>/dev/null   # private server only
  rm -rf "$T"
}
trap cleanup EXIT
export HOME="$T/home" GB_STATE="$T/s" GB_TMUX_SOCKET="$sock" TMUX_TMPDIR="$T/tm"
unset TMUX STEM_CONTROL_PORT GB_BUS FABRIC_BUS FABRIC_STATE CC_COCKPIT_STATE
mkdir -p "$HOME" "$GB_STATE" "$TMUX_TMPDIR" "$T/proj"
cp "$example" "$T/proj/.fabric.yml"
check() { if [ "$2" = ok ]; then echo "PASS $1"; else echo "FAIL $1 -- $3"; fails=$((fails+1)); fi; }
nlines() { [ -f "$GB_STATE/events.jsonl" ] && wc -l < "$GB_STATE/events.jsonl" || echo 0; }

fp=$("$gb" identity --json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["fingerprint"])')
[ -n "$fp" ] || { echo "FAIL identity -- no fingerprint"; exit 1; }
echo "$fp j1runner os=linux" > "$GB_STATE/runners"
port=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')

cd "$T/proj" || exit 1
n0=$(nlines)
d1=$("$gb" up --dry-run 2>&1); d2=$("$gb" up --dry-run 2>&1)
[ "$(nlines)" = "$n0" ] && [ "$d1" = "$d2" ] \
  && check "dry-run writes nothing, repeats identically" ok \
  || check "dry-run writes nothing, repeats identically" bad "bus grew or output differed"

"$gbd" --bind 127.0.0.1 --port "$port" >"$T/gbd.log" 2>&1 & pid=$!
u1=$("$gb" up 2>&1); u2=$("$gb" up 2>&1)
echo "$u1" | grep -q requested && echo "$u2" | grep -q requested \
  && check "up twice: both requests accepted" ok || check "up twice: both requests accepted" bad "$u1 / $u2"

live() { env -u TMUX tmux -L "$sock" list-sessions -F '#{session_name}' 2>/dev/null | grep -c '^manager$'; }
for _ in $(seq 1 40); do [ "$(live)" -ge 1 ] && break; sleep 0.5; done
sleep 2   # let the second request be seen and refused
[ "$(live)" = 1 ] && check "one live session after two ups" ok \
  || check "one live session after two ups" bad "live=$(live); $(tail -3 "$T/gbd.log")"

dn=$("$gb" down 2>&1); rc1=$?
[ $rc1 = 0 ] && [ "$(live)" = 0 ] && check "down ends it" ok || check "down ends it" bad "rc=$rc1 $dn"
dn2=$("$gb" down 2>&1); rc2=$?
[ $rc2 = 0 ] && echo "$dn2" | grep -Eq "no local sessions|already" \
  && check "second down is a no-op" ok || check "second down is a no-op" bad "rc=$rc2 $dn2"

echo "J1 up/down: $([ $fails = 0 ] && echo PASS || echo "FAIL ($fails)")"
[ $fails = 0 ]
