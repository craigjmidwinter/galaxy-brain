#!/bin/sh
# The operator console against a REAL stemd: a throwaway daemon in a temp state home, one ask minted through the
# CLI, and one stand-in agent session on a PRIVATE tmux server (`tmux -L <unique> -f /dev/null`, by a PATH shim:
# the fleet rule, never the default socket). Proves:
#   slice A  stemd serves the console files; the page's script, run in node against the real stemd, reads
#            exactly the documented routes with GET and renders the minted ask;
#   slice B  the chat button's POST /api/send reaches the real daemon and the message is TYPED into the pane;
#            and every gate refuses what it should, by EFFECT: a cross-origin POST, a cross-site fetch, a
#            missing X-Stem-Client, a simple-request content type, a foreign Host, an unknown session, an
#            oversized and a non-object body are all refused with the right status and NONE of their text
#            ever reaches the pane.
set -u
root=$(cd "$(dirname "$0")/.." && pwd); b="$root/brainstem"
command -v node >/dev/null 2>&1 || { echo "console_live_check: node is required"; exit 1; }
real_tmux=$(command -v tmux) || { echo "console_live_check: tmux is required"; exit 1; }
tmp=$(mktemp -d); label="clc-$$-$(date +%s)"
mkdir -p "$tmp/shim" "$tmp/agentbin"
printf '#!/bin/sh\nexec "%s" -L %s -f /dev/null "$@"\n' "$real_tmux" "$label" > "$tmp/shim/tmux"; chmod +x "$tmp/shim/tmux"
# The fake agent: a symlink named claude to the REAL python (not a copy of sleep: GitHub's ubuntu runners ship sleep as a
# Rust coreutils multicall binary that refuses to run under another name; not a copy at all: macOS kills a copied system
# binary at exec). Its process name (comm, from the symlink's own name) and argv0 both read claude, which is what
# stemd (tree_agent) and the observer (argv0) recognise.
py=$(python3 -c 'import os, sys; print(os.path.realpath(sys.executable))') || { echo "console_live_check: python3 is required"; exit 1; }
ln -s "$py" "$tmp/agentbin/claude"
printf 'import sys, time\ntime.sleep(float(sys.argv[1]))\n' > "$tmp/agentbin/sleeper.py"
cleanup() { if [ -n "$pid" ]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; fi; "$real_tmux" -L "$label" kill-server 2>/dev/null; rm -rf "$tmp"; }
pid=""; trap cleanup EXIT
export HOME="$tmp" CC_COCKPIT_STATE="$tmp" TMUX_TMPDIR="$tmp" PATH="$tmp/shim:$tmp/agentbin:$PATH"
unset GB_BUS FABRIC_BUS GB_STATE FABRIC_STATE
unset TMUX   # its own line: tests/test_tmux_isolation.py looks for exactly this evidence
fixture="$b/fixtures/panes/prompt-idle-orchard.txt"
tmux new-session -d -x 160 -y 50 -s chat-target "sh -c 'cat \"$fixture\"; claude \"$tmp/agentbin/sleeper.py\" 3600; :'" \
  || { echo "console_live_check: could not start the private tmux session"; exit 1; }
# a free port from the kernel, never one derived from the pid (that can be a live daemon's), and refuse to start on one that answers
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') || { echo "$0: no free port"; exit 1; }
if python3 -c "import socket,sys; socket.create_connection(('127.0.0.1', $port), 0.5).close()" 2>/dev/null; then
  echo "$0: port $port already answers; not starting" >&2; exit 1
fi
python3 "$b/bin/stemd" --port "$port" >"$tmp/stemd.log" 2>&1 & pid=$!
i=0; until python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$port/api/health', timeout=1)" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 50 ] && { echo "console_live_check: stemd did not come up"; cat "$tmp/stemd.log"; exit 1; }; sleep 0.2
done
i=0; until python3 -c "
import json,urllib.request as u
a=json.load(u.urlopen('http://127.0.0.1:$port/api/fleet'))['agents']
raise SystemExit(0 if any(x['session']=='chat-target' and x.get('pane')=='prompt-idle' for x in a) else 1)" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 60 ] && { echo "console_live_check: stemd never saw chat-target at a prompt"; exit 1; }; sleep 0.5
done
id=$(python3 "$b/bin/stem-ask" demo-project "Ship the console?" 2>/dev/null | sed -n 's/.*\[ask:\([0-9a-f-]*\)\].*/\1/p')
[ -n "$id" ] || { echo "console_live_check: no ask minted"; exit 1; }
for f in console.html console.css console.js console-model.js; do
  code=$(python3 -c "import urllib.request as u; r=u.urlopen('http://127.0.0.1:$port/ui/$f'); print(r.status, r.headers['Content-Type'].split(';')[0])") \
    || { echo "console_live_check: /ui/$f not served"; exit 1; }
  echo "served /ui/$f -> $code"
done

# ---- the page itself, live: reads (GET) render, and the chat button posts for real -------------------------
STEMD="http://127.0.0.1:$port" ASK="Ship the console?" node - "$b/web/ui" <<'JSEOF' || { echo "console_live_check: the page did not behave live"; exit 1; }
const fs = require("fs"), path = require("path"), vm = require("vm");
const ui = process.argv[2], base = process.env.STEMD;
const M = require(path.join(ui, "console-model.js"));
function node(tag) { return { tag, className: "", _t: "", value: "", disabled: false, children: [], hidden: false,
  get textContent() { return this._t + this.children.map(c => c.textContent).join(""); },
  set textContent(v) { this._t = String(v); this.children = []; }, appendChild(c) { this.children.push(c); return c; }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; },
  addEventListener(ev, fn) { this.handlers = this.handlers || {}; this.handlers[ev] = fn; } }; }
const ids = {}, secs = {};
for (const i of ["stat-working", "stat-needs", "stat-silent", "stat-asks", "stat-runners", "updated", "banner",
                 "chat-session", "chat-text", "chat-send", "chat-status", "chat-queue"]) ids[i] = node("x");
for (const i of ["tree", "map", "jobs", "asks"]) secs[i] = node("div");
const doc = { createElement: node, getElementById: i => ids[i], querySelector: s => secs[s.replace(/^#/, "").replace(/ \.body$/, "")] };
const seen = [];
const ctx = { window: { location: { search: "" }, ConsoleModel: M, setInterval() {} }, document: doc, Date, Promise, String, JSON,
  fetch: (p, o) => { seen.push([p, o && o.method]); return fetch(base + p, o); } };
vm.runInNewContext(fs.readFileSync(path.join(ui, "console.js"), "utf8"), ctx);
const fail = m => { console.log("FAIL:", m); process.exit(1); };
setTimeout(() => {
  const gets = seen.map(s => s[0]).sort(), want = ["/api/federation", "/api/fleet", "/api/queue", "/api/requests"];
  if (JSON.stringify(gets) !== JSON.stringify(want)) fail("GETs " + gets);
  if (seen.some(s => s[1])) fail("a request carried a method before any click: " + JSON.stringify(seen));
  if (!secs.asks.textContent.includes(process.env.ASK)) fail("asks panel: " + secs.asks.textContent);
  if (!/chat-target/.test(ids["chat-session"].textContent)) fail("chat select: " + ids["chat-session"].textContent);
  ids["chat-session"].value = "chat-target"; ids["chat-text"].value = "console-page-message";
  ids["chat-send"].handlers.click();
  setTimeout(() => {
    const posts = seen.filter(s => s[1]);
    if (posts.length !== 1 || posts[0][0] !== "/api/send" || posts[0][1] !== "POST") fail("posts " + JSON.stringify(posts));
    if (!/queued for chat-target/.test(ids["chat-status"].textContent)) fail("status: " + ids["chat-status"].textContent);
    console.log("page live: GET " + gets.join(" ") + " (no write before the click) | the click made ONE POST /api/send | status: " + ids["chat-status"].textContent.slice(0, 40));
    process.exit(0);
  }, 800);
}, 1500);
JSEOF

# ---- the gates, by effect: refused POSTs never reach the pane ----------------------------------------------
python3 - "$port" <<'PYEOF' || { echo "console_live_check: a gate did not hold"; exit 1; }
import http.client, json, sys
port = int(sys.argv[1])

def post(body, headers=None, host=None, raw=None):
    h = {"Content-Type": "application/json", "X-Stem-Client": "console"}
    h.update(headers or {})
    h = {k: v for k, v in h.items() if v is not None}
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.putrequest("POST", "/api/send", skip_host=True)
    c.putheader("Host", host or "127.0.0.1:%d" % port)
    data = raw if raw is not None else json.dumps(body).encode()
    for k, v in h.items():
        c.putheader(k, v)
    c.putheader("Content-Length", str(len(data)))
    c.endheaders(data)
    r = c.getresponse()
    out = r.read().decode("utf-8", "replace")
    c.close()
    return r.status, out

def ok(want, got, what):
    status, out = got
    assert status == want, "%s: wanted %s, got %s %s" % (what, want, status, out[:120])
    print("  %-52s -> %d" % (what, status))

print("the gates, against the real daemon:")
ok(200, post({"session": "chat-target", "text": "gate-ok-marker"}), "same-origin style POST, JSON, X-Stem-Client")
ok(200, post({"session": "chat-target", "text": "gate-ok-origin"}, {"Origin": "http://127.0.0.1:%d" % port}), "Origin = this host")
ok(403, post({"session": "chat-target", "text": "BAD-xorigin"}, {"Origin": "http://evil.example.test"}), "CROSS-ORIGIN POST (Origin: evil)")
ok(403, post({"session": "chat-target", "text": "BAD-fetchsite"}, {"Sec-Fetch-Site": "cross-site"}), "Sec-Fetch-Site: cross-site")
ok(403, post({"session": "chat-target", "text": "BAD-nocsrf"}, {"X-Stem-Client": None}), "no X-Stem-Client header")
ok(415, post({"session": "chat-target", "text": "BAD-ctype"}, {"Content-Type": "text/plain"}), "simple-request content type (text/plain)")
ok(421, post({"session": "chat-target", "text": "BAD-host"}, host="evil.example.test"), "foreign Host header")
ok(400, post({"session": "no-such-session", "text": "BAD-session"}), "unknown session")
ok(400, post(None, raw=b'["BAD-array"]'), "a JSON array, not an object")
ok(413, post(None, raw=json.dumps({"session": "chat-target", "text": "BAD-big" + "x" * 70000}).encode()), "a body over 64 KiB")
print("the gates held: 2 accepted, 8 refused with the right status")
PYEOF

# the effect. The daemon's own guard HOLDS a message while the composer already holds text, so an accepted
# message is either typed into the pane or still waiting in the queue. A refused one is in NEITHER.
i=0; until tmux capture-pane -p -t chat-target -S -200 | grep -q "gate-ok-marker"; do
  i=$((i + 1)); [ "$i" -gt 60 ] && { echo "console_live_check: the accepted message never reached the pane"; tmux capture-pane -p -t chat-target | tail -8; exit 1; }; sleep 0.5
done
sleep 2
pane=$(tmux capture-pane -p -t chat-target -S -400 -J)
queue=$(python3 -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:$port/api/queue').read().decode())")
for m in console-page-message gate-ok-marker gate-ok-origin; do
  if echo "$pane" | grep -q "$m"; then where=typed
  elif echo "$queue" | grep -q "$m"; then where=queued
  else echo "console_live_check: accepted message $m is in neither the pane nor the queue"; exit 1; fi
  echo "  accepted $m: $where"
done
if echo "$pane$queue" | grep -q "BAD-"; then echo "console_live_check: A REFUSED MESSAGE REACHED THE PANE OR THE QUEUE:"; echo "$pane$queue" | grep -o "BAD-[a-z]*" | sort -u; exit 1; fi
echo "by effect: all 3 accepted messages are typed or queued, and none of the 8 refused texts is in the pane or the queue"
echo "console_live_check: ok (page read live, the chat POST works, every gate refused its case and nothing refused was typed or queued)"
