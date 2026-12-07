#!/bin/sh
# CI check for live_feed.py: a throwaway stemd in a temp state home, one bus line appended through the
# CLI, and the client must print it within FEED_WAIT seconds (default 10). Proves four things:
#   - off loopback, a client with no token is refused (401) and says so;
#   - with STEMD_TOKEN it prints the appended line;
#   - after stemd restarts it reconnects with Last-Event-ID: the next line arrives, the first is not repeated;
#   - the token is never printed (it travels in the environment and the Authorization header only);
#   - a redirect is never followed: a 302 to a second server is final, and that server never sees the token.
# The throwaway stemd holds a LAN token, so it binds 0.0.0.0 on a kernel-chosen port, guarded by that
# token, for the few seconds this runs. The client reaches it on this machine's own non-loopback
# address, so the socket peer is not loopback and the token is really checked. A host with no such
# address runs the same steps over loopback and says so. Nothing touches a real ~/.cockpit.
set -u
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
wait_s=${FEED_WAIT:-10}
tmp=$(mktemp -d); stop() { # TERM a pid and WAIT for it, then KILL it if it ignores TERM
  [ -n "${1:-}" ] || return 0
  kill "$1" 2>/dev/null
  n=0; while kill -0 "$1" 2>/dev/null && [ "$n" -lt 50 ]; do n=$((n + 1)); sleep 0.1; done
  kill -9 "$1" 2>/dev/null; wait "$1" 2>/dev/null; return 0; }
trap 'stop "${cpid:-}"; stop "${pid:-}"; stop "${rpid:-}"; rm -rf "$tmp"' EXIT
export HOME="$tmp" CC_COCKPIT_STATE="$tmp" TMUX_TMPDIR="$tmp"
unset GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE TMUX STEMD_TOKEN
fail() { echo "ci_feed_check: FAIL: $1"; for f in client.err stemd.log; do [ -f "$tmp/$f" ] && tail -5 "$tmp/$f"; done; exit 1; }
py() { python3 -I "$@"; }

token=$(py -c 'import secrets; print(secrets.token_urlsafe(32))')
( umask 077; printf '%s\n' "$token" >"$tmp/lan-token" )
# this machine's own outbound address (a UDP connect sends nothing); loopback when there is none
addr=$(py -c 'import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])' 2>/dev/null)
case "$addr" in ""|127.*) addr=127.0.0.1; over="loopback (no LAN address here)" ;; *) over="this host's LAN address" ;; esac
port=$(py -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') || fail "no free port"
if py -c "import socket; socket.create_connection(('127.0.0.1', $port), 0.5).close()" 2>/dev/null; then
  fail "port $port already answers; not starting"
fi
url="http://$addr:$port"
start_stemd() { # python3 directly, not py(): a backgrounded function is a subshell and $! would be its pid
  python3 -I "$root/bin/stemd" --port "$port" >>"$tmp/stemd.log" 2>&1 & pid=$!
  i=0; until STEMD_TOKEN="$token" STEMD_URL="$url" py -c "import os, urllib.request as u
u.urlopen(u.Request(os.environ['STEMD_URL'] + '/api/health', headers={'Authorization': 'Bearer ' + os.environ['STEMD_TOKEN']}), timeout=1)" 2>/dev/null; do
    i=$((i + 1)); [ "$i" -gt 50 ] && fail "stemd did not come up on $over"; sleep 0.2
  done; }
start_stemd
# wait_for FILE PATTERN: up to $wait_s seconds for a line matching PATTERN
wait_for() { n=0; until grep -q "$2" "$1" 2>/dev/null; do n=$((n + 1)); [ "$n" -gt $((wait_s * 10)) ] && return 1; sleep 0.1; done; }

if [ "$addr" = 127.0.0.1 ]; then
  no_token="no-token leg skipped, loopback needs none"
else
  STEMD_URL="$url" py "$here/live_feed.py" >"$tmp/anon.out" 2>"$tmp/anon.err" & apid=$!
  wait_for "$tmp/anon.err" "refused: 401" || { stop "$apid"; fail "a client with no token was not refused with 401"; }
  wait "$apid"; [ $? -eq 1 ] || fail "the refused client did not exit 1"
  no_token="no token 401"
fi

STEMD_URL="$url" STEMD_TOKEN="$token" python3 -I "$here/live_feed.py" >"$tmp/client.out" 2>"$tmp/client.err" & cpid=$!
wait_for "$tmp/client.err" "^following " || fail "the client did not open the stream"
t0=$(py -c 'import time; print(time.time())')
py "$root/bin/stem-ask" demo "First line for the feed" >/dev/null 2>&1 || fail "stem-ask could not append a line"
wait_for "$tmp/client.out" "^ask-opened demo First line for the feed$" || fail "the client did not print the line within ${wait_s}s"
secs=$(py -c "import time; print('%.1f' % (time.time() - $t0))")

stop "$pid"; pid=""
start_stemd
wait_for "$tmp/client.err" "disconnected" || fail "the client did not notice stemd stop"
py "$root/bin/stem-ask" demo "Second line after a restart" >/dev/null 2>&1 || fail "stem-ask could not append the second line"
wait_for "$tmp/client.out" "^ask-opened demo Second line after a restart$" \
  || fail "the client did not resume after the restart within ${wait_s}s"
[ "$(grep -c 'First line for the feed' "$tmp/client.out")" -eq 1 ] || fail "the resume repeated the first line"
cat "$tmp/client.out"

# A redirect is final: a server that answers every GET with 302 to a second local server, which records
# each request's Authorization header. Neither client may follow it, so the second server sees nothing.
python3 -I -c '
import http.server, sys, threading
log = open(sys.argv[1], "a")
class Target(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        log.write("hit %s\n" % (self.headers.get("Authorization") or "-")); log.flush()
        self.send_response(200); self.end_headers()
    def log_message(self, *a): pass
target = http.server.HTTPServer(("127.0.0.1", 0), Target)
class Redirect(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302); self.send_header("Location", "http://127.0.0.1:%d/steal" % target.server_port); self.end_headers()
    def log_message(self, *a): pass
first = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
threading.Thread(target=target.serve_forever, daemon=True).start()
open(sys.argv[2] + ".tmp", "w").write(str(first.server_port)); __import__("os").rename(sys.argv[2] + ".tmp", sys.argv[2])
first.serve_forever()
' "$tmp/redirect-target.log" "$tmp/redirect-port" >/dev/null 2>&1 & rpid=$!
wait_for "$tmp/redirect-port" "^[0-9]" || fail "the redirect servers did not start"
rurl="http://127.0.0.1:$(cat "$tmp/redirect-port")"
STEMD_URL="$rurl" STEMD_TOKEN="$token" py "$here/live_feed.py" >"$tmp/redir.out" 2>"$tmp/redir.err" & lpid=$!
n=0; while kill -0 "$lpid" 2>/dev/null && [ "$n" -lt $((wait_s * 10)) ]; do n=$((n + 1)); sleep 0.1; done
kill -0 "$lpid" 2>/dev/null && { stop "$lpid"; fail "live_feed.py kept going after a redirect"; }
wait "$lpid"; [ $? -eq 1 ] || fail "live_feed.py did not exit 1 on a redirect"
grep -q "redirect" "$tmp/redir.err" || fail "live_feed.py did not say it refused a redirect"
STEMD_URL="$rurl" STEMD_TOKEN="$token" py "$here/sessions_and_asks.py" >"$tmp/redir2.out" 2>"$tmp/redir2.err" \
  && fail "sessions_and_asks.py succeeded through a redirect"
[ ! -s "$tmp/redirect-target.log" ] || fail "a redirect was followed: $(cut -c1-9 "$tmp/redirect-target.log" | head -1)"
stop "$rpid"; rpid=""

if grep -qF "$token" "$tmp/client.out" "$tmp/client.err" "$tmp"/anon.* "$tmp"/redir* 2>/dev/null; then fail "the token was printed"; fi
echo "ci_feed_check: ok (over $over: $no_token, right token printed the line in ${secs}s, resumed after a restart with no repeat, a redirect not followed by either client, token never printed)"
