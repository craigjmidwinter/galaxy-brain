#!/bin/sh
# CI check for answer_ask.py (OSS C5): answer an ask over HTTP, signed with a key the operator
# listed, in a throwaway stemd and state home. Proves four things:
#   - a WRONG key (not in answer-keys.json) is refused (422) and the ask stays open;
#   - a wrong respond token is refused (403 from the write gate, or 401);
#   - the RIGHT key resolves the ask (200), `stem-ask --verify` agrees, and it leaves the open list;
# Nothing touches a real ~/.cockpit.
set -u
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
tmp=$(mktemp -d); stop_stemd() { # stop the throwaway stemd and WAIT for it (its shutdown writes into $tmp; removing $tmp first re-creates it), then KILL it if it ignores TERM
  [ -n "${pid:-}" ] || return 0
  kill "$pid" 2>/dev/null
  n=0; while kill -0 "$pid" 2>/dev/null && [ "$n" -lt 50 ]; do n=$((n + 1)); sleep 0.1; done
  kill -9 "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 0; }
trap 'stop_stemd; [ -n "${rpid:-}" ] && kill "$rpid" 2>/dev/null; rm -rf "$tmp"' EXIT
export HOME="$tmp" CC_COCKPIT_STATE="$tmp" TMUX_TMPDIR="$tmp"
unset GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE TMUX
fail() { echo "ci_answer_check: FAIL: $1"; [ -f "$tmp/stemd.log" ] && tail -5 "$tmp/stemd.log"; exit 1; }
py() { python3 -I "$@"; }

# the operator's config: one identity, one listed key, one respond token (only its hash is stored)
good=$(py -c 'import os; print(os.urandom(32).hex())'); bad=$(py -c 'import os; print(os.urandom(32).hex())')
token=$(py -c 'import secrets; print(secrets.token_urlsafe(32))')
py - "$here" "$tmp" "$good" "$token" <<'PYEOF' || fail "could not write the operator config"
import hashlib, json, os, sys
here, tmp, seed, token = sys.argv[1:5]
sys.path.insert(0, here)
import answer_ask as A
pub = A.public_key(bytes.fromhex(seed))
def put(name, text):
    fd = os.open(os.path.join(tmp, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
put("operator.json", json.dumps({"version": 1, "name": "ada", "board_login": "ada", "overview_actor": "ada-overview"}))
put("answer-keys.json", json.dumps({"version": 1, "keys": {A.kid_of(pub): {"alg": "ed25519", "status": "active", "pub": A.b64url(pub)}}}))
put("requests-respond-token", "sha256:" + hashlib.sha256(token.encode()).hexdigest() + "\n")
PYEOF

# a free port from the kernel, never one derived from the pid (that can be a live daemon's), and refuse to start on one that answers
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') || { echo "$0: no free port"; exit 1; }
if python3 -c "import socket,sys; socket.create_connection(('127.0.0.1', $port), 0.5).close()" 2>/dev/null; then
  echo "$0: port $port already answers; not starting" >&2; exit 1
fi
# python3 directly, not through the py() function: a function backgrounded with & is a subshell, so $! would be the
# subshell's pid and stop_stemd would leave stemd itself running
python3 -I "$root/bin/stemd" --port "$port" >"$tmp/stemd.log" 2>&1 & pid=$!
i=0; until py -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$port/api/health', timeout=1)" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 50 ] && fail "stemd did not come up"; sleep 0.2
done
health=$(py -c "import json,urllib.request as u; d=json.load(u.urlopen('http://127.0.0.1:$port/api/health')); print(d['operator'], '|', d['answer_keys'])")
echo "health: $health"
case "$health" in "ok | ok"*) ;; *) fail "answering is not configured: $health" ;; esac

id=$(py "$root/bin/stem-ask" demo "Ship it?" --for ada --option yes --option no | sed -n 's/.*\[ask:\([0-9a-f-]*\)\].*/\1/p')
[ -n "$id" ] || fail "stem-ask minted nothing"
client() { STEMD_URL="http://127.0.0.1:$port" RESPOND_TOKEN="$1" ANSWER_SEED="$2" OPERATOR_NAME=ada BOARD_LOGIN=ada \
           py "$here/answer_ask.py" "$id" 0; }
open_ids() { py -c "import json,urllib.request as u; print(' '.join(i['id'] for i in json.load(u.urlopen('http://127.0.0.1:$port/api/requests'))['requests']))"; }

out=$(client "$token" "$bad"); echo "$out"
echo "$out" | grep -q " -> 422 " || fail "a key the operator did not list was not refused with 422"
echo "$out" | grep -q "bad_attest" || fail "the refusal was not bad_attest"
open_ids | grep -q "$id" || fail "the ask closed on a wrong key"

out=$(client "not-the-token" "$good"); echo "$out"
# the write gate answers a request with no verified bearer 403 (X-Stem-Client) before the token is
# even compared; a token that reaches the comparison and fails is 401. Either way: refused.
echo "$out" | grep -Eq " -> (401|403) " || fail "a wrong respond token was not refused"

# A redirect is final: a server that passes GET /api/requests through to stemd and answers every POST with 302
# to a second local server, which records each request's Authorization header. 302 because that is the one
# urllib follows on a POST (as a GET, Authorization and all); it refuses 307/308 on a POST by itself, so a
# 307 leg could never fail. The client must not follow it: the second server sees nothing, the ask stays open.
python3 -I -c '
import http.server, sys, threading, urllib.request
log, upstream = open(sys.argv[1], "a"), sys.argv[3]
class Target(http.server.BaseHTTPRequestHandler):
    def _hit(self):
        log.write("hit %s\n" % (self.headers.get("Authorization") or "-")); log.flush()
        self.send_response(200); self.end_headers()
    do_GET = do_POST = _hit
    def log_message(self, *a): pass
target = http.server.HTTPServer(("127.0.0.1", 0), Target)
class Redirect(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = urllib.request.urlopen(upstream + self.path, timeout=5).read()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        self.send_response(302); self.send_header("Location", "http://127.0.0.1:%d/steal" % target.server_port)
        self.send_header("Content-Length", "0"); self.end_headers()
    def log_message(self, *a): pass
first = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
threading.Thread(target=target.serve_forever, daemon=True).start()
open(sys.argv[2] + ".tmp", "w").write(str(first.server_port)); __import__("os").rename(sys.argv[2] + ".tmp", sys.argv[2])
first.serve_forever()
' "$tmp/redirect-target.log" "$tmp/redirect-port" "http://127.0.0.1:$port" >/dev/null 2>&1 & rpid=$!
i=0; until [ -s "$tmp/redirect-port" ]; do i=$((i + 1)); [ "$i" -gt 50 ] && fail "the redirect servers did not start"; sleep 0.1; done
rurl="http://127.0.0.1:$(cat "$tmp/redirect-port")"
out=$(STEMD_URL="$rurl" RESPOND_TOKEN="$token" ANSWER_SEED="$good" OPERATOR_NAME=ada BOARD_LOGIN=ada \
      py "$here/answer_ask.py" "$id" 0 2>&1); echo "$out"
echo "$out" | grep -q " -> 302 " || fail "answer_ask.py did not stop at the redirect"
[ ! -s "$tmp/redirect-target.log" ] || fail "a redirect was followed: $(cut -c1-9 "$tmp/redirect-target.log" | head -1)"
open_ids | grep -q "$id" || fail "the ask closed through a redirect"
kill "$rpid"; wait "$rpid" 2>/dev/null; rpid=""
out=$(client "$token" "$good"); echo "$out"
echo "$out" | grep -q " -> 200 " || fail "the right key was not accepted"
open_ids | grep -q "$id" && fail "the answered ask is still open"
py "$root/bin/stem-ask" --verify "$id" >/dev/null || fail "stem-ask --verify did not accept the signed answer"
echo "stem-ask --verify $id: ok"
echo "ci_answer_check: ok (wrong key 422, wrong token refused, a redirect not followed, right key resolved and verified)"
