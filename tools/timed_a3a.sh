#!/bin/sh
# OSS A3a, the timed one-machine run (rubric bar: 10 minutes or less, 8 commands or fewer).
#
#   sh tools/timed_a3a.sh                 run on a CLEAN machine, in the real HOME (the maintainer's run day)
#   sh tools/timed_a3a.sh --temp-home     a dry run: temp HOME, env -i, nothing of yours touched
#   sh tools/timed_a3a.sh --local         clone from THIS checkout instead of the README's URL
#                                         (no network); the only substitution, announced below
#
# It runs docs/INSTALL.md's "One machine" commands VERBATIM (extracted from the sh block, not
# retyped), each timed by wall clock, from a fresh clone in a new directory. `exec $SHELL`, which
# cannot run in a script, becomes sourcing the rc file the installer edited, in this shell.
# BEFORE the first command it starts an agent-like tmux pane: a stand-in `claude` process under a
# shell, whose screen shows a recorded idle-prompt capture from brainstem/fixtures/panes, so the pane
# classifier has a real footer to read. That is the "existing tmux session". The README's LAST command, `eye pick --list-only`, lists it: that is
# where the run stops, and every README command is counted against the bar of 8. `eye`'s list
# shows the session's STATE (the bus-folded index's word, the same one `stem-sessions` prints; no
# daemon is needed), and the script FAILS when the listed session's state is `-`: the listing must
# say what the session is doing. The state is read from that very command's output.
#
# The table gives command, rc, seconds; then the totals against the bar.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
TEMP_HOME=0; LOCAL=0
for a in "$@"; do
  case "$a" in
    --temp-home) TEMP_HOME=1 ;; --local) LOCAL=1 ;;
    -h|--help) sed -n 2,19p "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "timed_a3a: unknown argument '$a'" >&2; exit 2 ;;
  esac
done
now() { python3 -c 'import time; print("%.3f" % time.time())'; }

T=$(mktemp -d "${TMPDIR:-/tmp}/gb-a3a.XXXXXX") || exit 1
# Cleanup runs INSIDE the run's own environment ($RUN), never the caller's: a bare `tmux` here would
# reach the caller's tmux server. The server is killed only in --temp-home mode, where `env -i` and a
# -L shim under $T make it ours alone (the shim's -L label); otherwise only our one session is removed.
trap '$RUN tmux kill-session -t a3a-agent 2>/dev/null; [ "$TEMP_HOME" = 1 ] && $RUN tmux kill-server 2>/dev/null; rm -rf "$T"' EXIT
if [ "$TEMP_HOME" = 1 ]; then
  H="$T/home"; mkdir -p "$H/tmp" "$H/.claude" "$H/.local/bin"
  # The README's prerequisite is a logged-in agent CLI; a dry run stands in for both.
  printf '#!/bin/sh\necho "2.0.0 (stand-in)"\n' > "$H/.local/bin/claude"; chmod +x "$H/.local/bin/claude"
  printf '{"claudeAiOauth":{"accessToken":"x","expiresAt":%s}}\n' "$(( ($(date +%s) + 86400 * 30) * 1000 ))" > "$H/.claude/.credentials.json"
  # The fleet rule: tmux only on a private `-L <unique> -f /dev/null` server. Everything the run starts (the
  # README's eye, the stand-in pane) calls a bare `tmux`, so a shim first on PATH adds the flags.
  REAL_TMUX=$(command -v tmux) || { echo "timed_a3a: tmux is required" >&2; exit 1; }
  SHIMDIR="$T/shim"; mkdir -p "$SHIMDIR"; TMUX_LABEL="a3a-$$-$(date +%s)"
  printf '#!/bin/sh\nexec "%s" -L %s -f /dev/null "$@"\n' "$REAL_TMUX" "$TMUX_LABEL" > "$SHIMDIR/tmux"
  chmod +x "$SHIMDIR/tmux"; PATHPREFIX="$SHIMDIR:"
  RUN="env -i HOME=$H PATH=${PATHPREFIX}/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin SHELL=/bin/bash TMPDIR=$H/tmp TMUX_TMPDIR=$H/tmp"
  RCFILE="$H/.bashrc"
else
  H="$HOME"; RUN="env"; RCFILE="${RC:-$H/.bashrc}"; PATHPREFIX=""
  echo "REAL HOME: this installs into $H. Ctrl-C now if this is not a clean machine." >&2
  sleep 5
fi
WORK="$T/work"; mkdir -p "$WORK"

awk '/^##+ One machine/{f=1;next} f&&/^```sh/{b=1;next} b&&/^```/{exit} b{print}' "$HERE/docs/INSTALL.md" > "$T/block"
[ -s "$T/block" ] || { echo "timed_a3a: no sh block under '## One machine' in docs/INSTALL.md" >&2; exit 1; }

# the existing tmux session: an agent-like pane (a process whose name is claude)
mkdir -p "$T/agentbin"; cp "$(command -v sleep)" "$T/agentbin/claude"
$RUN PATH="${PATHPREFIX}$T/agentbin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin" tmux -f /dev/null \
  new-session -d -x 160 -y 50 -s a3a-agent "sh -c 'cat \"$HERE/brainstem/fixtures/panes/prompt-idle-orchard.txt\"; claude 3600; :'" 2>/dev/null \
  || { echo "timed_a3a: tmux is required to start the agent-like pane" >&2; exit 1; }

printf '%-4s %-62s %3s %9s\n' "#" "command" "rc" "seconds" > "$T/table"
n=0; total=0; failed=0
: > "$T/log"; : > "$T/env"
while IFS= read -r line; do
  cmd=$(printf '%s' "$line" | sed 's/[[:space:]]*#.*$//; s/[[:space:]]*$//')
  [ -n "$cmd" ] || continue
  n=$((n+1)); run="$cmd"
  case "$cmd" in
    "git clone "*) [ "$LOCAL" = 1 ] && run="git clone -q '$HERE' galaxy-brain" ;;
    'exec $SHELL') run=":" ;;                       # replaced below: the PATH is picked up from the rc
  esac
  t0=$(now)
  if [ "$cmd" = 'exec $SHELL' ]; then
    # a new shell: its PATH comes from the rc file the installer edited
    # an INTERACTIVE bash, as the new shell is: Ubuntu's stock .bashrc returns early for a non-interactive one, before
    # the PATH line install.sh appends (the 11-30 A3a run on a clean 24.04 VM). --rcfile keeps an RC= override working.
    NEWPATH=$($RUN bash --rcfile "$RCFILE" -ic 'echo "$PATH"' 2>/dev/null | tail -1)
    echo "export PATH='$NEWPATH'" > "$T/env"; rc=0
  else
    (cd "$WORK" && $RUN sh -c ". '$T/env' 2>/dev/null; cd '$WORK' 2>/dev/null; cd galaxy-brain 2>/dev/null; $run") > "$T/out.$n" 2>&1; rc=$?
    cat "$T/out.$n" >> "$T/log"
  fi
  t1=$(now); sec=$(python3 -c "print('%.1f' % ($t1 - $t0))")
  printf '%-4s %-62s %3s %9s\n' "$n" "$(printf '%s' "$cmd" | cut -c1-62)" "$rc" "$sec" >> "$T/table"
  total=$(python3 -c "print('%.1f' % ($total + $sec))")
  [ "$rc" = 0 ] || { failed=1; echo "FAIL  command $n exited $rc: $cmd" >&2; tail -8 "$T/log" >&2; break; }
done < "$T/block"

statecheck=""; listing=""
if [ "$failed" = 0 ]; then
  listing=$(cat "$T/out.$n" 2>/dev/null)          # the LAST README command's own output
  st=$(printf '%s\n' "$listing" | awk '$1=="a3a-agent"{print $3}' | head -1)
  case "$st" in
    ""|-) failed=1; statecheck="FAIL: the listing shows a3a-agent with state '${st:-absent}'; it must say what the session is doing" ;;
    *) statecheck="state shown for a3a-agent: $st" ;;
  esac
fi
echo; cat "$T/table"
min=$(python3 -c "print('%.1f' % ($total / 60.0))")
echo
echo "README commands run : $n, the last one listing the session   (bar: 8 or fewer)"
echo "wall clock total    : ${total}s = ${min} min   (bar: 10 min or less; includes git clone and the installer)"
echo "the last command printed:"; printf '%s\n' "$listing" | sed 's/^/  /'
echo "$statecheck"
verdict=PASS
[ "$failed" = 0 ] || verdict=FAIL
[ "$n" -le 8 ] || verdict="$verdict (commands over the bar: $n > 8)"
python3 -c "import sys; sys.exit(0 if $total <= 600 else 1)" || verdict="$verdict (time over the bar)"
echo "verdict             : $verdict"
[ "$failed" = 0 ]
