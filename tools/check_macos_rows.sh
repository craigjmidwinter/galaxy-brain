#!/bin/sh
# check_macos_rows.sh: measure the macOS-unknown rows of the platform matrix on a real Mac, all in scratch.
#
#   row 1   the root install.sh: docs/INSTALL.md's "One machine" commands, run as written by
#           tools/readme_quickstart_check.sh (temp HOME, env -i), install.sh included
#   row 30  stem-grant: its --selftest
#   row 31  the worker-panes adapter: its selftest runs inside stem-sweep --selftest
#   procStart (W1's _stem.proc_start darwin half waits on it): tools/procstart_probe.py on the real Claude Code
#           session records, read-only; a measurement, printed beside the rows, never a failure
#   row 35  the remote pane view: tools/h2_remote_screen.sh on keystrokes.py's two-machine rig, with the
#           README's pairing (per-node credentials + bearer=lan-http). macOS has only 127.0.0.1 on lo0
#           without sudo, so B runs on A's address with its own gbd port.
#   client  brainstem/examples/client/ci_answer_check.sh: the example client answers an ask over HTTP
#           against a throwaway stemd (wrong key 422, wrong token refused, right key resolved), the step
#           CI runs on its macOS cell whose output nobody here reads (examples/client/README.md)
#
# NOTHING WRITTEN OUTSIDE THE TEMP DIR (the procStart step READS the real ~/.claude/sessions, below): every HOME, state, bus and tmux server is under one short temp dir (tmux
# sockets live there). launchctl is a recording STUB (STEM_LAUNCHCTL), so install.sh loads nothing into the
# real gui/<uid> domain, and systemctl is stubbed the same way (STEM_SYSTEMCTL). No Keychain: nothing here
# calls `security`. The real ~/Library/LaunchAgents and the default tmux server's session count are read
# before and after (names never printed) and must be unchanged. Output: key=value lines, then a verdict.
#
# usage, on a Mac, from the repository root (python3 3.8+, tmux, curl, git on PATH):
#   sh tools/check_macos_rows.sh
#   sh tools/check_macos_rows.sh --allow-non-darwin    # the same steps elsewhere (a plumbing check)
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
cd "$HERE" || exit 1
say() { printf '%s=%s\n' "$1" "$2"; }
say check macos-rows
if [ "$(uname -s)" != Darwin ] && [ "${1:-}" != --allow-non-darwin ]; then
  say verdict "FAIL not macOS (use --allow-non-darwin for a plumbing check elsewhere)"; exit 2
fi
say os "$(uname -s) $(uname -r)"
say python "$(python3 -c 'import sys; print(sys.version.split()[0])' 2>&1)"
say tmux "$(tmux -V 2>/dev/null || echo none)"
say gb_sha "$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"

T=$(mktemp -d /tmp/gbmac.XXXXXX) || exit 1
cleanup() { rm -rf "$T"; }
trap cleanup EXIT
fail=0

# the default tmux server and the real LaunchAgents dir, before (counts only; read-only)
agents_list() { ls "$HOME/Library/LaunchAgents" 2>/dev/null | sort | tr '\n' ' '; }
tmux_count() { env -u TMUX tmux ls 2>/dev/null | wc -l | tr -d ' '; }
AG_BEFORE=$(agents_list); TM_BEFORE=$(tmux_count)

# the stubs: launchctl remembers what was bootstrapped, so `print <label>` answers like launchd would;
# systemctl only records
STUB="$T/stub"; mkdir -p "$STUB" "$T/loaded"
cat > "$STUB/launchctl" <<EOF
#!/bin/sh
echo "\$*" >> "$T/launchctl.calls"
case "\$1" in
  bootstrap) l=\$(basename "\$3" .plist); : > "$T/loaded/\$l" ;;
  bootout)   l=\${2##*/}; rm -f "$T/loaded/\$l" ;;
  print)     l=\${2##*/}; [ -f "$T/loaded/\$l" ] || exit 113 ;;
esac
exit 0
EOF
printf '#!/bin/sh\necho "$*" >> "%s/systemctl.calls"\nexit 0\n' "$T" > "$STUB/systemctl"
chmod +x "$STUB/launchctl" "$STUB/systemctl"

# ---- row 1: the README quickstart, install.sh included ---------------------------------------------
out=$(TMPDIR="$T" STEM_LAUNCHCTL="$STUB/launchctl" STEM_SYSTEMCTL="$STUB/systemctl" \
      sh tools/readme_quickstart_check.sh 2>&1); rc=$?
say row1_rc "$rc"
say row1_commands_rc0 "$(printf '%s\n' "$out" | grep -c '^rc=0$')"
say row1_tail "$(printf '%s\n' "$out" | tail -1)"
boots=$(grep -c '^bootstrap ' "$T/launchctl.calls" 2>/dev/null); say row1_launchd_bootstraps_stubbed "${boots:-0}"
outside=$(grep '^bootstrap ' "$T/launchctl.calls" 2>/dev/null | grep -vc " $T/" ); say row1_launchd_bootstraps_outside_temp "${outside:-0}"
[ "$rc" = 0 ] && [ "${outside:-0}" = 0 ] || fail=1

# ---- rows 30 and 31: selftests in a scratch state ---------------------------------------------------
S="$T/self"; mkdir -p "$S/home" "$S/tmux"
run_self() {
  env -u TMUX -u TMUX_PANE -u STEM_CONTROL_PORT -u GB_TMUX_SOCKET HOME="$S/home" CC_COCKPIT_STATE="$S/state" \
      GB_STATE="$S/gb" FABRIC_STATE="$S/gb" GB_BUS="$S/bus.jsonl" FABRIC_BUS="$S/bus.jsonl" TMUX_TMPDIR="$S/tmux" \
      TMPDIR="$S" python3 "$@" 2>&1
}
o=$(run_self brainstem/bin/stem-grant --selftest); rc=$?
say row30_stem_grant_rc "$rc"; say row30_tail "$(printf '%s\n' "$o" | tail -1)"; [ "$rc" = 0 ] || fail=1
o=$(run_self brainstem/bin/stem-sweep --selftest); rc=$?
say row31_stem_sweep_rc "$rc"; say row31_tail "$(printf '%s\n' "$o" | tail -1)"; [ "$rc" = 0 ] || fail=1

# ---- row 35: H2 on the two-machine rig, README pairing, B on A's address ----------------------------
cat > "$T/h2.py" <<'PYEOF'
import os, socket, subprocess, sys
here, run = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.join(here, "tools"))
import keystrokes as k

def free():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return str(p)
k.B_ADDR = k.A_ADDR
k.GBD_PORTS = {"A": free(), "B": free()}
k.STEMD_PORTS = {"A": free(), "B": free()}
k.CONFIG["legacy"] = False          # the README's pairing: per-node credentials ...
k.CONFIG["bearer_label"] = True     # ... and bearer=lan-http on the runners line
procs, rc = [], 1
try:
    procs, notes = k.build_remote(run)
    if notes is None:
        print("row35_setup=FAIL the rig did not come up"); sys.exit(1)
    runners = os.path.join(run, "A", "runners")
    fp, name, labels = open(runners).read().rstrip("\n").split(" ", 2)
    open(runners, "w").write("%s %s %s,h2=worker\n" % (fp, name, labels))   # a label only B carries
    env = k.env_m(run, "A")
    env.update({"H2_RUNNER": "bnode", "H2_SELECT": "h2=worker", "H2_WAIT": "60",
                "STEMD_URL": "http://%s:%s" % (k.A_ADDR, k.STEMD_PORTS["A"])})
    r = subprocess.run(["sh", os.path.join(here, "tools", "h2_remote_screen.sh")], env=env,
                       capture_output=True, text=True, timeout=240)
    for line in (r.stdout + r.stderr).splitlines():
        if line.startswith(("H2 screen:", "H2 PASS", "H2 FAIL")):
            print("row35_h2=" + line)
    rc = r.returncode
finally:
    k.teardown_remote(run, procs)   # the rig's daemons, its private tmux servers, its directory
sys.exit(rc)
PYEOF
o=$(python3 "$T/h2.py" "$HERE" "$T/rig" 2>&1); rc=$?
printf '%s\n' "$o" | grep '^row35_'
say row35_rc "$rc"; [ "$rc" = 0 ] || fail=1

# ---- the example client: answer an ask over HTTP, on this Mac ---------------------------------------
# The script makes its own temp state home (HOME, CC_COCKPIT_STATE, TMUX_TMPDIR) under TMPDIR, so TMPDIR=$T keeps
# it inside this run's directory; it starts stemd on a kernel-picked free port and stops it before it exits.
o=$(TMPDIR="$T" sh brainstem/examples/client/ci_answer_check.sh 2>&1); rc=$?
say client_answer_rc "$rc"; say client_answer_tail "$(printf '%s\n' "$o" | tail -1)"; [ "$rc" = 0 ] || fail=1

# ---- procStart on macOS: what Claude Code writes, and which ps spelling reproduces it ---------------------
# brainstem matches a session record to its process by procStart; on Linux that is /proc ticks, on Windows the
# creation FILETIME (measured), and on macOS it is unmeasured, so _stem.proc_start's darwin half waits on this.
# THE ONE READ OUTSIDE THE TEMP DIR, and only a read: the real Claude Code session records,
# ${CLAUDE_CONFIG_DIR:-~/.claude}/sessions/<pid>.json. tools/procstart_probe.py prints the pid, procStart's value
# and type, startedAt's type and digit count, pidDomain's shape (its hash redacted), and each darwin start-time
# candidate (ps lstart / etime / start, lstart as epoch s and ms) with MATCH / near / no; never sessionId, cwd
# or a name, never a *.key file, nothing written. A MEASUREMENT, not a pass/fail: it needs a Claude Code
# session running in this account to have anything to measure.
CL="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
o=$(python3 tools/procstart_probe.py "$CL" 2>&1)
printf '%s\n' "$o" | sed 's/^/procstart: /'
say procstart_live_records "$(printf '%s\n' "$o" | sed -n 's/^probe: \([0-9]*\) live.*/\1/p')"
say procstart_matching_sources "$(printf '%s\n' "$o" | grep ' MATCH$' | sed 's/^ *//; s/  .*//' | sort -u | tr '\n' ';')"

# ---- after: nothing outside the temp dir changed ------------------------------------------------------
AG_AFTER=$(agents_list); TM_AFTER=$(tmux_count)
[ "$AG_BEFORE" = "$AG_AFTER" ] && say launch_agents_unchanged yes || { say launch_agents_unchanged NO; fail=1; }
[ "$TM_BEFORE" = "$TM_AFTER" ] && say default_tmux_sessions_unchanged yes || { say default_tmux_sessions_unchanged NO; fail=1; }
if [ "$fail" = 0 ]; then say verdict PASS; else say verdict FAIL; fi
exit "$fail"
