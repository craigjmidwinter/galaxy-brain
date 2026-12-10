#!/bin/sh
# OSS A3b, the timed two-machine run (rubric bar: 30 minutes or less, 20 commands or fewer).
#
# Run it on MACHINE B (a clean machine; B becomes the runner), with machine A's address (A is
# the conductor: a machine where `sh install.sh` and `gbd` already work):
#
#   sh tools/timed_a3b.sh <A-address> --a-fingerprint SHA256:... [--a-name anode] [--b-name NAME]
#                         [--b-address ADDR] [--port 8787] [--cidr 192.168.0.0/16]
#   sh tools/timed_a3b.sh 127.0.0.1 --a-fingerprint ... --b-address 127.0.0.2 \
#                         --temp-home --local --auto-a /tmp/a-state     # a rehearsal on loopback
#
# It follows galaxy-brain README step 4 and docs/QUICKSTART.md as the CURRENT code requires: each
# machine gives the other its own per-node credential (`gb peer-token create` then `accept`); the
# shared-token form `gb conductor set --token-stdin` is refused by a default install. Stages on B:
#   clone, cd, install, new shell   (the README's first four commands)
#   gb identity ; trusted-networks ; gb admit A ; A's runners line (bearer=lan-http) ; gb conductor set ;
#   gb peer-token create/accept
#   gbd on B ; wait for A's operator ; verify
# The ADMISSION needs a person on A, because admission is a human act (C-6). The script prints
# exactly what to type on A, then waits for A's credential hash to be pasted; THAT WAIT IS TIMED
# SEPARATELY. The final proof is read from A's own bus over HTTP with B's credential: A's bus
# must show `session-started` for the probe session, created on B, with source runner/<B name>.
# Commands are counted on both machines. Output: a table, the totals, a verdict.
#
#   --temp-home   a dry run: temp HOME, env -i, nothing of yours touched
#   --local       clone from THIS checkout, not the README's URL
#   --auto-a DIR  REHEARSAL ONLY: play A's operator automatically against a loopback A whose
#                 state is DIR (the script creates it); the run-day script has no such mode
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
A_ADDR=""; A_FP=""; A_NAME=anode; B_NAME=""; B_ADDR=""; PORT=8787; CIDR=""
TEMP_HOME=0; LOCAL=0; AUTO_A=""
while [ $# -gt 0 ]; do
  case "$1" in
    --a-fingerprint) A_FP=$2; shift 2 ;;   --a-name) A_NAME=$2; shift 2 ;;
    --b-name) B_NAME=$2; shift 2 ;;        --b-address) B_ADDR=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;            --cidr) CIDR=$2; shift 2 ;;
    --temp-home) TEMP_HOME=1; shift ;;     --local) LOCAL=1; shift ;;
    --auto-a) AUTO_A=$2; shift 2 ;;
    -h|--help) sed -n 2,31p "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "timed_a3b: unknown argument '$1'" >&2; exit 2 ;;
    *) A_ADDR=$1; shift ;;
  esac
done
[ -n "$A_ADDR" ] || { echo "timed_a3b: machine A's address is required (try --help)" >&2; exit 2; }
[ -n "$B_NAME" ] || B_NAME=$(hostname | tr 'A-Z.' 'a-z-' | tr -cd 'a-z0-9-')
[ -n "$B_ADDR" ] || B_ADDR=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -n "$B_ADDR" ] || { echo "timed_a3b: could not find this machine's address; pass --b-address" >&2; exit 2; }
[ -n "$CIDR" ] || CIDR=$(python3 -c "import ipaddress,sys; print(ipaddress.ip_network(sys.argv[1]+'/24', strict=False))" "$A_ADDR")
# A listener left on the port makes a daemon die on bind while the health probe still answers (it
# reaches the OLD process): say so up front instead of failing 60 s later at the proof.
port_busy() { python3 -c 'import socket,sys
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try: s.bind((sys.argv[1], int(sys.argv[2])))
except OSError: sys.exit(0)
sys.exit(1)' "$1" "$2"; }
now() { python3 -c 'import time; print("%.3f" % time.time())'; }
secs() { python3 -c "print('%.1f' % ($2 - $1))"; }

T=$(mktemp -d "${TMPDIR:-/tmp}/gb-a3b.XXXXXX") || exit 1
PIDS=""
cleanup() {
  for p in $PIDS; do kill "$p" 2>/dev/null; done
  # not our children (their pids come from files), so poll rather than wait: a daemon's shutdown writes after the kill
  for p in $PIDS; do for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do kill -0 "$p" 2>/dev/null || break; sleep 0.25; done; done
  # A --temp-home rehearsal: B's probe session lives on a tmux server under the temp HOME, which
  # outlived the run (found rehearsing, 2026-11-29). End the PROBE SESSION only, by exact name, on
  # THAT server (its socket path, TMUX unset so nothing can reach the caller's own server); tmux's
  # default exit-empty then ends that server, since the probe was its only session.
  if [ "$TEMP_HOME" = 1 ] && [ -n "${H:-}" ] && [ -S "$H/tmp/tmux-$(id -u)/default" ]; then
    env -u TMUX tmux -S "$H/tmp/tmux-$(id -u)/default" kill-session -t "=a3b-probe" 2>/dev/null || true
  fi
  sleep 1; rm -rf "$T" 2>/dev/null || { sleep 2; rm -rf "$T"; }     # a daemon may still be writing
}
trap cleanup EXIT
if [ "$TEMP_HOME" = 1 ]; then
  H="$T/home"
  # B's tmux socket will be $H/tmp/tmux-<uid>/default, and a unix socket path is capped near 104-108
  # bytes: a long TMPDIR made B refuse the probe session 60 s later with a truncated tmux error.
  sock="$H/tmp/tmux-$(id -u)/default"
  if [ ${#sock} -gt 100 ]; then
    echo "timed_a3b: TMPDIR is too long for a tmux socket (${#sock} bytes: $sock); rerun with a short TMPDIR, e.g. TMPDIR=/tmp" >&2
    exit 2
  fi
  mkdir -p "$H/tmp" "$H/.claude" "$H/.local/bin"
  printf '#!/bin/sh\necho "2.0.0 (stand-in)"\n' > "$H/.local/bin/claude"; chmod +x "$H/.local/bin/claude"
  printf '{"claudeAiOauth":{"accessToken":"x","expiresAt":%s}}\n' "$(( ($(date +%s) + 86400 * 30) * 1000 ))" > "$H/.claude/.credentials.json"
  RUN="env -i HOME=$H PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin SHELL=/bin/bash TMPDIR=$H/tmp TMUX_TMPDIR=$H/tmp"
  RCFILE="$H/.bashrc"
else
  H="$HOME"; RUN="env"; RCFILE="${RC:-$H/.bashrc}"
  echo "REAL HOME: this installs into $H. Ctrl-C now if this is not a clean machine." >&2; sleep 5
fi
if [ -n "$AUTO_A" ]; then   # REHEARSAL: a loopback A, created here (its identity exists before B admits it)
  mkdir -p "$AUTO_A"; chmod 700 "$AUTO_A"
  AX="env -i HOME=$T PATH=/usr/bin:/bin:/usr/local/bin PYTHONPATH=$HERE/galaxy-brain GB_STATE=$AUTO_A FABRIC_STATE=$AUTO_A"
  agb() { $AX python3 -I "$HERE/galaxy-brain/bin/gb" "$@"; }
  A_FP=$(agb identity | awk '/^fingerprint/{print $2}')
fi
WORK="$T/work"; mkdir -p "$WORK"; : > "$T/log"; : > "$T/env"
printf '%-4s %-4s %-64s %3s %9s\n' "#" "on" "command" "rc" "seconds" > "$T/table"
n=0; active=0; failed=0; waitsec=0
row() { printf '%-4s %-4s %-64s %3s %9s\n' "$1" "$2" "$(printf '%s' "$3" | cut -c1-64)" "$4" "$5" >> "$T/table"; }
# bstep <label> <command>: one command on B, timed, counted, stops the run on a non-zero rc
bstep() {
  [ "$failed" = 0 ] || return 1
  n=$((n+1)); t0=$(now)
  (cd "$WORK" && $RUN sh -c ". '$T/env'; cd '$WORK'; [ -d galaxy-brain ] && cd galaxy-brain; $2") >> "$T/log" 2>&1; rc=$?
  t1=$(now); s=$(secs "$t0" "$t1"); active=$(python3 -c "print('%.1f' % ($active + $s))")
  row "$n" B "$1" "$rc" "$s"
  [ "$rc" = 0 ] || { failed=1; echo "FAIL  B command $n exited $rc: $1" >&2; tail -8 "$T/log" >&2; return 1; }
}
gbB() { (cd "$WORK/galaxy-brain" 2>/dev/null; $RUN sh -c ". '$T/env'; $*") 2>&1; }

# ---- 1. the One machine block's setup commands (clone, cd, install, a new shell) -----------
# docs/INSTALL.md's block also runs `gb selftest` before installing (and more after the new shell); B needs only these
# four, so they are picked by kind, in the block's order, and the block must hold each exactly once, in this order.
awk '/^##+ One machine/{f=1;next} f&&/^```sh/{b=1;next} b&&/^```/{exit} b{print}' "$HERE/docs/INSTALL.md" > "$T/block"
awk '/^git clone /||/^cd /||/^sh install\.sh/||/^exec \$SHELL/' "$T/block" > "$T/setup"
head -4 "$T/setup" > "$T/first4"
[ "$(sed 's/ .*//' "$T/setup" | tr '\n' ' ')" = "git cd sh exec " ] \
  || { echo "timed_a3b: docs/INSTALL.md One machine block changed shape (want clone, cd, install, exec \$SHELL)" >&2; exit 1; }
T_START=$(now)
while IFS= read -r line; do
  cmd=$(printf '%s' "$line" | sed 's/[[:space:]]*#.*$//; s/[[:space:]]*$//'); run="$cmd"
  case "$cmd" in
    "git clone "*) [ "$LOCAL" = 1 ] && run="git clone -q '$HERE' galaxy-brain" ;;
    'exec $SHELL')
      n=$((n+1)); t0=$(now)
      # an INTERACTIVE bash, as the new shell is (Ubuntu's .bashrc returns early otherwise; the 11-30 A3a run)
      echo "export PATH='$($RUN bash --rcfile "$RCFILE" -ic 'echo "$PATH"' 2>/dev/null | tail -1)'" > "$T/env"
      t1=$(now); row "$n" B "$cmd" 0 "$(secs "$t0" "$t1")"; continue ;;
  esac
  bstep "$cmd" "$run" || break
done < "$T/first4"

# ---- 2. B's identity, LAN, admission of A, conductor record, B's credential for A -----------
B_FP=""
if [ "$failed" = 0 ]; then
  bstep "gb identity" "gb identity" && B_FP=$(gbB gb identity | awk '/^fingerprint/{print $2}')
fi
[ "$failed" != 0 ] || [ -n "$A_FP" ] || { echo "timed_a3b: --a-fingerprint is required" >&2; failed=1; }
if [ "$failed" = 0 ]; then
  bstep "echo $CIDR > ~/.fabric/trusted-networks" "mkdir -p ~/.fabric && echo $CIDR > ~/.fabric/trusted-networks"
  bstep "gb admit $A_FP $A_NAME --yes" "gb admit $A_FP $A_NAME --yes"
  bstep "echo \"$A_FP $A_NAME ...,bearer=lan-http\" >> ~/.fabric/runners" \
        "mkdir -p ~/.fabric && echo \"$A_FP $A_NAME os=linux,host=$A_ADDR,bearer=lan-http\" >> ~/.fabric/runners"
  bstep "gb conductor set --name $A_NAME --host $A_ADDR --port $PORT --fingerprint ..." \
        "gb conductor set --name $A_NAME --host $A_ADDR --port $PORT --fingerprint $A_FP"
  bstep "gb peer-token create --for $A_NAME" "gb peer-token create --for $A_NAME"
  H_B=$(grep ' accept ' "$T/log" | tail -1 | awk '{print $5}')   # the line `create` just printed
  [ -n "$H_B" ] || { echo "timed_a3b: no credential hash from gb peer-token create" >&2; failed=1; }
fi

# ---- 3. A's operator: admission is a human act. Print exactly what to type, time the wait ----
H_A=""; A_CMDS=0
if [ "$failed" = 0 ]; then
  cat > "$T/a-steps" <<EOF
ON MACHINE A (the conductor), type these five, in order. Check the fingerprint on the admit
line against B's own \`gb identity\` before pressing Enter: that comparison is the admission.

  mkdir -p ~/.fabric && echo $CIDR > ~/.fabric/trusted-networks   # A declares its LAN too (README "More machines": EACH machine)
  gb admit $B_FP $B_NAME --yes                 # B's fingerprint, as B printed it
  echo "$B_FP $B_NAME os=linux,host=$B_ADDR,bearer=lan-http" >> ~/.fabric/runners   # README step 4: CLEARTEXT, trusted LAN only
  gb peer-token accept $B_NAME $H_B --role runner
  gb peer-token create --for $B_NAME            # prints "gb peer-token accept ... sha256:<64 hex>"
  (restart A's gbd so it binds the LAN and mirrors B: systemctl --user restart fabricd)   # sixth command
  # Without the LAN line A's gbd stays on 127.0.0.1 and B's connections are refused (the 2026-11-30 A3b attempt 2).

Then paste, here, the sha256:... hash that last create printed on A.
EOF
  w0=$(now)
  if [ -n "$AUTO_A" ]; then
    # REHEARSAL: the same steps, typed by this script against a loopback A.
    echo "$CIDR" > "$AUTO_A/trusted-networks"
    agb admit "$B_FP" "$B_NAME" --yes >> "$T/log" 2>&1
    echo "$B_FP $B_NAME os=linux,host=$B_ADDR,bearer=lan-http" >> "$AUTO_A/runners"
    agb peer-token accept "$B_NAME" "$H_B" --role runner >> "$T/log" 2>&1
    H_A=$(agb peer-token create --for "$B_NAME" --rotate | awk '/accept/{print $5}')
    if port_busy "$A_ADDR" "$PORT"; then echo "FAIL  $A_ADDR:$PORT is already in use (a leftover gbd?): free it, then rerun" >&2; exit 1; fi
    ($AX python3 -I "$HERE/galaxy-brain/bin/gbd" --bind "$A_ADDR" --port "$PORT" --foreground > "$T/a.log" 2>&1 & echo $! > "$T/a.pid")
    PIDS="$PIDS $(cat "$T/a.pid")"; A_CMDS=6
    echo "  (rehearsal: A's operator steps were typed by the script)"
  else
    cat "$T/a-steps"
    printf 'A credential hash (sha256:...): '
    read -r H_A < /dev/tty
    A_CMDS=6
  fi
  w1=$(now); waitsec=$(secs "$w0" "$w1")
  row "-" A "A's operator: LAN, admit, runners line, accept, create, restart ($A_CMDS commands; WAIT)" 0 "$waitsec"
  case "$H_A" in sha256:*) ;; *) echo "timed_a3b: that is not a sha256: hash" >&2; failed=1 ;; esac
fi

# ---- 4. B accepts A's credential, starts gbd, A's operator requests the probe session -------
if [ "$failed" = 0 ]; then
  bstep "gb peer-token accept $A_NAME $H_A --role conductor" "gb peer-token accept $A_NAME $H_A --role conductor"
  # B's daemon (the README's `gbd --bind <this-machine-lan-ip> --port 8787 --foreground`)
  n=$((n+1)); t0=$(now)
  if port_busy "$B_ADDR" "$PORT"; then failed=1; echo "FAIL  $B_ADDR:$PORT is already in use (a leftover gbd?): free it, then rerun" >&2; fi
  ($RUN sh -c ". '$T/env'; exec gbd --bind $B_ADDR --port $PORT --name $B_NAME --foreground" > "$T/b.log" 2>&1 & echo $! > "$T/b.pid")
  PIDS="$PIDS $(cat "$T/b.pid")"
  up=0; i=0; while [ $i -lt 60 ]; do
    # Up = gbd answers with its OWN JSON: healthy (loopback), or its refusal of an anonymous caller. B binds only its LAN
    # address and anonymous health is loopback-only, so from $B_ADDR a live gbd says 401 "a bearer token is required"
    # (the 2026-11-30 A3b attempt 1 on two VMs; the 127.0.0.2 rehearsal is loopback and hid it). port_busy above already
    # refused a port someone else held, so that body can only be this gbd.
    curl -s -m 2 "http://$B_ADDR:$PORT/api/health" 2>/dev/null | grep -qE '"ok": true|a bearer token is required' && { up=1; break; }; sleep 0.5; i=$((i+1)); done
  t1=$(now); row "$n" B "gbd --bind $B_ADDR --port $PORT --name $B_NAME --foreground" $((1-up)) "$(secs "$t0" "$t1")"
  active=$(python3 -c "print('%.1f' % ($active + $(secs "$t0" "$t1")))")
  [ "$up" = 1 ] || { failed=1; echo "FAIL  gbd on B did not come up" >&2; cat "$T/b.log" >&2; }
fi
PROBE="a3b-probe"
if [ "$failed" = 0 ]; then
  w0=$(now)
  if [ -n "$AUTO_A" ]; then
    $AX python3 -I "$HERE/galaxy-brain/bin/gb" session request "$PROBE" --select os=linux -- sleep 600 >> "$T/log" 2>&1
    echo "  (rehearsal: A's operator requested the probe session)"
  else
    printf '\nON MACHINE A, type this one command (it asks B to create a session):\n\n  gb session request %s --select os=linux -- sleep 600\n\nPress Enter here when you have typed it. ' "$PROBE"
    read -r _ < /dev/tty
  fi
  w1=$(now); w=$(secs "$w0" "$w1"); waitsec=$(python3 -c "print('%.1f' % ($waitsec + $w))")
  row "-" A "A's operator: gb session request $PROBE (1 command; WAIT)" 0 "$w"; A_CMDS=$((A_CMDS+1))

  # ---- 5. the proof: A's own bus, read from B with B's credential -----------------------------
  cat > "$T/proof.py" <<'PYEOF'
import json, sys, time, urllib.request
from galaxybrain import transport
afp, host, port, probe, bname = sys.argv[1:6]
secret = transport.read_peer_cred(afp)
deadline = time.time() + 60
while time.time() < deadline:
    try:
        req = urllib.request.Request("http://%s:%s/api/bus?from=0" % (host, port),
                                     headers={"Authorization": "Bearer " + secret})
        text = urllib.request.urlopen(req, timeout=10).read().decode()
    except Exception as exc:
        text = ""
    for line in text.splitlines():
        try: e = json.loads(line)
        except ValueError: continue
        if e.get("state") == "session-started" and probe in (e.get("session") or "") \
           and (e.get("source") or "") == "runner/" + bname:
            print("A's bus shows %s %s from %s" % (e["state"], e["session"], e["source"])); sys.exit(0)
    time.sleep(1)
print("A's bus never showed session-started for " + probe); sys.exit(1)
PYEOF
  n=$((n+1)); t0=$(now)
  $RUN sh -c ". '$T/env'; cd '$WORK/galaxy-brain'; PYTHONPATH='$WORK/galaxy-brain/galaxy-brain' python3 '$T/proof.py' '$A_FP' '$A_ADDR' '$PORT' '$PROBE' '$B_NAME'" > "$T/proof.out" 2>&1; rc=$?
  t1=$(now); s=$(secs "$t0" "$t1"); active=$(python3 -c "print('%.1f' % ($active + $s))")
  row "$n" B "verify on A's bus (GET /api/bus with B's credential)" "$rc" "$s"
  [ "$rc" = 0 ] || { failed=1; cat "$T/proof.out" >&2; }
fi
T_END=$(now)

echo; cat "$T/table"
total=$(secs "$T_START" "$T_END"); min=$(python3 -c "print('%.1f' % ($total / 60.0))")
mins_active=$(python3 -c "print('%.1f' % (($total - $waitsec) / 60.0))")
echo
echo "commands on B       : $n"
echo "commands on A       : $A_CMDS   (typed by A's operator)"
echo "commands total      : $((n + A_CMDS))   (bar: 20 or fewer)"
echo "wall clock total    : ${total}s = ${min} min   (bar: 30 min or less)"
echo "operator wait on A  : ${waitsec}s   (timed separately; without it: ${mins_active} min)"
[ -f "$T/proof.out" ] && echo "proof               : $(cat "$T/proof.out")"
verdict=PASS; [ "$failed" = 0 ] || verdict=FAIL
[ $((n + A_CMDS)) -le 20 ] || verdict="$verdict (commands over the bar)"
python3 -c "import sys; sys.exit(0 if $total <= 1800 else 1)" || verdict="$verdict (time over the bar)"
echo "verdict             : $verdict"
[ "$TEMP_HOME" = 1 ] || echo "cleanup on B (this machine), when you are done: gb session end --reason a3b-measured $PROBE"
[ "$failed" = 0 ]
