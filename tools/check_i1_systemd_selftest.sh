#!/bin/sh
# Drives tools/check_i1_systemd.sh with a stub systemctl: the before/after-reboot logic, the
# same-boot refusal, a unit that is down, and linger off. Touches no real unit.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/gb-i1-selftest.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
cat > "$T/systemctl" <<'EOF'
#!/bin/sh
# usage: systemctl [--user] <verb> [unit] [...]; states come from $T_STATES (lines "unit state"),
# activation times from $T_TIMES (lines "unit microseconds-since-boot"; user@<uid>.service is one too)
[ "$1" = --user ] && shift; verb=$1; unit=${2:-}
case "$verb" in
  show) awk -v u="$unit" '$1==u{print $2}' "$T_TIMES" ;;
  is-system-running|list-units) exit 0 ;;
  is-active) s=$(awk -v u="$unit" '$1==u{print $2}' "$T_STATES"); echo "${s:-inactive}"; [ "$s" = active ] ;;
  is-enabled) echo enabled ;;
esac
EOF
chmod +x "$T/systemctl"
cat > "$T/loginctl" <<'STUB'
#!/bin/sh
# usage: loginctl list-sessions --no-legend | show-session ID -p TimestampMonotonic --value;
# sessions come from $T_SESS (lines "id uid user start-microseconds")
case "$1" in
  list-sessions) [ -n "${T_LOGINCTL_FAIL:-}" ] && exit 1; awk '{print $1, $2, $3, "seat0", "pts/0"}' "$T_SESS" ;;
  show-session) awk -v s="$2" '$1==s{print $4}' "$T_SESS" ;;
  show-user) echo "Linger=yes" ;;
esac
STUB
chmod +x "$T/loginctl"
ME=$(id -u)
# activation times: user@ and the three units (all at boot by default); login sessions: none by default
activations() { printf 'user@%s.service %s\nstemd.service %s\nstem-sweep.timer %s\nfabricd.service %s\n' "$ME" "$1" "$2" "$3" "$4" > "$T/times"; }
activations 4000000 6000000 6100000 6200000
: > "$T/sess"
pass=0; fail=0
ok() { pass=$((pass+1)); echo "  PASS  $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; }
states() { printf 'stemd.service %s\nstem-sweep.timer %s\nfabricd.service %s\n' "$1" "$2" "$3" > "$T/states"; }
run() { T_STATES="$T/states" T_TIMES="$T/times" T_SESS="$T/sess" I1_SYSTEMCTL="$T/systemctl" \
          I1_LOGINCTL="$T/loginctl" I1_STATE_FILE="$T/state" sh "$HERE/check_i1_systemd.sh" "$@" 2>&1; }

states active active active
out=$(I1_BOOT_ID=boot-1 I1_LINGER=yes run); rc=$?
[ $rc = 0 ] && ok "before: all active + linger -> rc 0" || bad "before all-active rc=$rc"
echo "$out" | grep -q "sudo systemctl reboot" && ok "before: prints the reboot instruction" || bad "no reboot instruction"
grep -q "^boot_id=boot-1" "$T/state" && ok "before: boot id recorded" || bad "boot id not recorded"

out=$(I1_BOOT_ID=boot-1 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "SAME boot" && ok "after: the same boot is refused" || bad "same boot accepted (rc=$rc)"

out=$(I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "PASS" && ok "after: new boot, all active -> PASS" || bad "after new boot rc=$rc: $out"

states active active inactive
out=$(I1_BOOT_ID=boot-1 I1_LINGER=yes run); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "enable --now fabricd" && ok "before: gbd down -> rc 1 with the enable --now hint" || bad "gbd down not caught (rc=$rc)"

states active active active
out=$(I1_BOOT_ID=boot-1 I1_LINGER=no run); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "enable-linger" && ok "linger off -> rc 1 with the enable-linger command" || bad "linger off not caught (rc=$rc)"

# started at boot, not by a login (the gate reviewer's guard): units before the first login pass, a late
# user@ or a late unit fails, an unreadable time fails, and no session at all passes
states active active active
I1_BOOT_ID=boot-1 I1_LINGER=yes run >/dev/null
printf '7 %s you 9000000\n3 %s you 8000000\n5 99999 other 1000\n' "$ME" "$ME" > "$T/sess"
out=$(I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "before the first login" && ok "after: all active before the first login -> PASS (another user's earlier session ignored)" || bad "units-before-login rc=$rc: $out"
activations 8500000 8600000 8700000 8800000
out=$(I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "started by a login, not at boot" && echo "$out" | grep -q "user@$ME.service" \
  && ok "after: user@ entered active after the first login -> FAIL" || bad "late user@ accepted (rc=$rc): $out"
activations 4000000 6000000 6100000 8100000
out=$(I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "fabricd.service" && ok "after: a unit started after the first login -> FAIL" || bad "late unit accepted (rc=$rc)"
activations 4000000 "" 6100000 6200000
out=$(I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "unreadable" && ok "after: an unreadable activation time -> FAIL" || bad "unreadable time accepted (rc=$rc)"
activations 4000000 6000000 6100000 6200000; : > "$T/sess"
out=$(I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "no login session" && ok "after: no login session -> PASS" || bad "no-session rc=$rc: $out"
out=$(T_LOGINCTL_FAIL=1 I1_BOOT_ID=boot-2 I1_LINGER=yes run --after-reboot); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "loginctl list-sessions failed" && ! echo "$out" | grep -q "no login session" \
  && ok "after: loginctl fails -> FAIL, not 'no sessions'" || bad "a failing loginctl read as no sessions (rc=$rc): $out"

rm -f "$T/state"
out=$(I1_LINGER=yes run --after-reboot); rc=$?
[ $rc != 0 ] && echo "$out" | grep -q "no record of the pre-reboot run" && ok "after with no pre-reboot record -> refused" || bad "missing record accepted"

echo; echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
