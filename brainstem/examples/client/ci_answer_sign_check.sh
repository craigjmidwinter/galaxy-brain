#!/bin/sh
# CI check for stem-answer-sign (Operator Console slice C, option (a): a LOCAL key holder), in a
# throwaway stemd and state home. Proves, end to end:
#   - a WRONG key (not in answer-keys.json) is refused (422 bad_attest) and the ask stays open;
#   - a seed file that is not private (mode 0640), a symlink or a FIFO makes the tool refuse BEFORE any
#     request: the ask stays open and stemd saw no respond;
#   - a wrong respond token is refused;
#   - the RIGHT key resolves the ask (200) and `stem-ask --verify` agrees;
#   - no secret (seed bytes, token) is in any output the tool printed.
# Nothing touches a real ~/.cockpit; tmux, if anything starts it, is on a private socket dir.
set -u
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
tmp=$(mktemp -d); stop_stemd() { # stop the throwaway stemd and WAIT for it (its shutdown writes into $tmp; removing $tmp first re-creates it), then KILL it if it ignores TERM
  [ -n "${pid:-}" ] || return 0
  kill "$pid" 2>/dev/null
  n=0; while kill -0 "$pid" 2>/dev/null && [ "$n" -lt 50 ]; do n=$((n + 1)); sleep 0.1; done
  kill -9 "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 0; }
trap 'stop_stemd; [ -n "${rpid:-}" ] && kill "$rpid" 2>/dev/null; rm -rf "$tmp"' EXIT
export HOME="$tmp" CC_COCKPIT_STATE="$tmp" TMUX_TMPDIR="$tmp"
unset GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE TMUX STEM_ANSWER_SEED_FILE STEM_ANSWER_TOKEN_FILE
fail() { echo "ci_answer_sign_check: FAIL: $1"; [ -f "$tmp/stemd.log" ] && tail -5 "$tmp/stemd.log"; exit 1; }
py() { python3 -I "$@"; }
command -v openssl >/dev/null 2>&1 || { echo "ci_answer_sign_check: SKIPPED (no openssl)"; exit 0; }

mkdir -p "$tmp/keys" && chmod 700 "$tmp/keys"
openssl genpkey -algorithm ED25519 -out "$tmp/keys/good.pem" 2>/dev/null || fail "openssl could not make a key"
openssl genpkey -algorithm ED25519 -out "$tmp/keys/bad.pem" 2>/dev/null || fail "openssl could not make a key"
chmod 600 "$tmp/keys/good.pem" "$tmp/keys/bad.pem"
token=$(py -c 'import secrets; print(secrets.token_urlsafe(32))')
py - "$tmp" "$token" <<'PYEOF' || fail "could not write the operator config"
import base64, hashlib, json, os, subprocess, sys
tmp, token = sys.argv[1:3]
der = subprocess.run(["openssl", "pkey", "-in", tmp + "/keys/good.pem", "-pubout", "-outform", "DER"],
                     capture_output=True, check=True).stdout[-32:]
b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
def put(name, text):
    fd = os.open(os.path.join(tmp, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
put("operator.json", json.dumps({"version": 1, "name": "ada", "board_login": "ada", "overview_actor": "ada-overview"}))
put("answer-keys.json", json.dumps({"version": 1, "keys": {hashlib.sha256(der).hexdigest()[:16]:
    {"alg": "ed25519", "status": "active", "pub": b64(der)}}}))
put("requests-respond-token", "sha256:" + hashlib.sha256(token.encode()).hexdigest() + "\n")
put("answer-token", token + "\n")
PYEOF

# a free port from the kernel, never one derived from the pid (that can be a live daemon's), and refuse to start on one that answers
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') || { echo "$0: no free port"; exit 1; }
if python3 -c "import socket,sys; socket.create_connection(('127.0.0.1', $port), 0.5).close()" 2>/dev/null; then
  echo "$0: port $port already answers; not starting" >&2; exit 1
fi
python3 -I "$root/bin/stemd" --port "$port" >"$tmp/stemd.log" 2>&1 & pid=$!
i=0; until py -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$port/api/health', timeout=1)" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 50 ] && fail "stemd did not come up"; sleep 0.2
done
health=$(py -c "import json,urllib.request as u; d=json.load(u.urlopen('http://127.0.0.1:$port/api/health')); print(d['operator'], '|', d['answer_keys'])")
echo "health: $health"
case "$health" in "ok | ok"*) ;; *) fail "answering is not configured: $health" ;; esac

id=$(py "$root/bin/stem-ask" demo "Ship it?" --for ada --option yes --option no | sed -n 's/.*\[ask:\([0-9a-f-]*\)\].*/\1/p')
[ -n "$id" ] || fail "stem-ask minted nothing"
export STEMD_URL="http://127.0.0.1:$port"
sign() { py "$root/bin/stem-answer-sign" "$id" 0; }
open_ids() { py -c "import json,urllib.request as u; print(' '.join(i['id'] for i in json.load(u.urlopen('http://127.0.0.1:$port/api/requests'))['requests']))"; }
no_secret() { # $1 = output; the token and the seed's base64 body must not be in it
  echo "$1" | grep -qF "$token" && fail "the respond token was printed"
  body=$(sed -n '2p' "$tmp/keys/good.pem"); echo "$1" | grep -qF "$body" && fail "the seed was printed"
  return 0; }

# 1) a key the operator did not list: 422, the ask stays open
export STEM_ANSWER_SEED_FILE="$tmp/keys/bad.pem"
out=$(sign 2>&1); echo "$out"; no_secret "$out"
echo "$out" | grep -q " -> 422 " || fail "a key the operator did not list was not refused with 422"
echo "$out" | grep -q "bad_attest" || fail "the refusal was not bad_attest"
open_ids | grep -q "$id" || fail "the ask closed on a wrong key"

# 2) a seed that is not private is refused BEFORE any request
export STEM_ANSWER_SEED_FILE="$tmp/keys/good.pem"
chmod 640 "$tmp/keys/good.pem"
out=$(sign 2>&1); rc=$?; echo "$out"; no_secret "$out"
[ "$rc" = 2 ] || fail "a group-readable seed was not refused (rc $rc)"
echo "$out" | grep -q "not private" || fail "the refusal did not say why"
chmod 600 "$tmp/keys/good.pem"
ln -s "$tmp/keys/good.pem" "$tmp/keys/link.pem"
STEM_ANSWER_SEED_FILE="$tmp/keys/link.pem" sign >"$tmp/o" 2>&1; rc=$?; [ "$rc" = 2 ] || fail "a symlinked seed was not refused"
mkfifo "$tmp/keys/fifo.pem"
STEM_ANSWER_SEED_FILE="$tmp/keys/fifo.pem" timeout 10 python3 -I "$root/bin/stem-answer-sign" "$id" 0 >"$tmp/o" 2>&1; rc=$?
[ "$rc" = 2 ] || fail "a FIFO seed was not refused or it hung (rc $rc)"
open_ids | grep -q "$id" || fail "the ask closed on an unsafe seed"

# 3) a wrong respond token is refused
cp "$tmp/answer-token" "$tmp/answer-token.good"
printf 'not-the-token-not-the-token\n' > "$tmp/answer-token"; chmod 600 "$tmp/answer-token"
out=$(sign 2>&1); echo "$out"
echo "$out" | grep -Eq " -> (401|403) " || fail "a wrong respond token was not refused"
open_ids | grep -q "$id" || fail "the ask closed on a wrong token"
mv "$tmp/answer-token.good" "$tmp/answer-token"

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
out=$(STEMD_URL="$rurl" sign 2>&1); echo "$out"; no_secret "$out"
echo "$out" | grep -q " -> 302 " || fail "stem-answer-sign did not stop at the redirect"
[ ! -s "$tmp/redirect-target.log" ] || fail "a redirect was followed: $(cut -c1-9 "$tmp/redirect-target.log" | head -1)"
open_ids | grep -q "$id" || fail "the ask closed through a redirect"
kill "$rpid"; wait "$rpid" 2>/dev/null; rpid=""
# 4) the right key resolves it, and the tool's own --check says what is configured
py "$root/bin/stem-answer-sign" --check | grep -q "^seed: ok" || fail "--check does not say the seed is ok"
out=$(sign 2>&1); echo "$out"; no_secret "$out"
echo "$out" | grep -q " -> 200 " || fail "the right key was not accepted"
open_ids | grep -q "$id" && fail "the answered ask is still open"
py "$root/bin/stem-ask" --verify "$id" >/dev/null || fail "stem-ask --verify did not accept the signed answer"
echo "stem-ask --verify $id: ok"
echo "ci_answer_sign_check: ok (wrong key 422, unsafe seed refused before any request, wrong token refused, a redirect not followed, right key resolved and verified, no secret printed)"
