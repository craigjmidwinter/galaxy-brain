#!/bin/sh
# CI check for sessions_and_asks.py: a throwaway stemd in a temp state home, one ask minted
# through the CLI, and the example must list it. Nothing touches a real ~/.cockpit.
set -u
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
tmp=$(mktemp -d); stop_stemd() { # stop the throwaway stemd and WAIT for it (its shutdown writes into $tmp; removing $tmp first re-creates it), then KILL it if it ignores TERM
  [ -n "${pid:-}" ] || return 0
  kill "$pid" 2>/dev/null
  n=0; while kill -0 "$pid" 2>/dev/null && [ "$n" -lt 50 ]; do n=$((n + 1)); sleep 0.1; done
  kill -9 "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 0; }
trap 'stop_stemd; rm -rf "$tmp"' EXIT
export HOME="$tmp" CC_COCKPIT_STATE="$tmp" TMUX_TMPDIR="$tmp"
unset GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE TMUX
# a free port from the kernel, never one derived from the pid (that can be a live daemon's), and refuse to start on one that answers
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') || { echo "$0: no free port"; exit 1; }
if python3 -c "import socket,sys; socket.create_connection(('127.0.0.1', $port), 0.5).close()" 2>/dev/null; then
  echo "$0: port $port already answers; not starting" >&2; exit 1
fi
python3 "$root/bin/stemd" --port "$port" >"$tmp/stemd.log" 2>&1 & pid=$!
i=0; until python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$port/api/health', timeout=1)" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 50 ] && { echo "ci_check: stemd did not come up"; cat "$tmp/stemd.log"; exit 1; }; sleep 0.2
done
id=$(python3 "$root/bin/stem-ask" demo "Ship the example client?" | sed -n 's/.*\[ask:\([0-9a-f-]*\)\].*/\1/p')
[ -n "$id" ] || { echo "ci_check: stem-ask minted nothing"; exit 1; }
out=$(STEMD_URL="http://127.0.0.1:$port" python3 -I "$here/sessions_and_asks.py") || { echo "ci_check: client failed"; exit 1; }
echo "$out"
echo "$out" | grep -q "^ask $id Ship the example client?$" || { echo "ci_check: the minted ask $id was not listed"; exit 1; }
echo "ci_check: ok (client listed ask $id over the stable routes)"
