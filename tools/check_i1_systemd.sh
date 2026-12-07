#!/bin/sh
# OSS I1: the daemons come back after a reboot, as systemd --user units (Linux).
#
#   sh tools/check_i1_systemd.sh                 AFTER install: the three units, before the reboot
#   sh tools/check_i1_systemd.sh --after-reboot  AFTER the reboot: the same check, plus proof a reboot happened
#
# Units checked (what the installers write):
#   stemd.service        brainstem's daemon          (brainstem/install.sh enables and starts it)
#   stem-sweep.timer     brainstem's 5-minute sweep  (the .service it fires is oneshot, idle between runs)
#   fabricd.service      gbd, galaxy-brain's daemon  (galaxy-brain/install/install.sh WRITES it and does not
#                        start it; start it with `systemctl --user enable --now fabricd`)
# Each is asked `systemctl --user is-active` and `is-enabled`. Lingering must be on, or the user's
# manager (and so every unit) does not start at boot until someone logs in: the check reports it
# and prints the one command that fixes it.
#
# Before the reboot it records the boot id and the states in a small file, then prints the reboot
# instruction. A maintainer runs the reboot. After it, --after-reboot refuses to pass unless the boot id
# CHANGED, so a re-run on the same boot cannot be mistaken for a reboot survived. Exit 0 only when
# all three units are active (after-reboot: within 120 s of boot being noticed) and lingering is on.
#
# STARTED AT BOOT, NOT BY A LOGIN (--after-reboot only). An ssh login starts user@<uid>.service through
# pam_systemd even with lingering off, and then the units start too, so "active" after a reboot proves
# nothing on its own. So --after-reboot also compares, in the monotonic clock of this boot, when
# user@<uid>.service and each unit entered active (ActiveEnterTimestampMonotonic) with when this user's
# OLDEST login session started (loginctl, TimestampMonotonic). It passes only if all of them came first;
# otherwise it fails "started by a login, not at boot (is lingering on?)". No login session: nothing to
# compare against, so that part passes. A time that cannot be read fails, and so does a loginctl that
# fails outright: neither can prove the order.
#
# Test hooks: I1_SYSTEMCTL (a stub in place of systemctl), I1_LOGINCTL (a stub in place of loginctl),
# I1_BOOT_ID, I1_STATE_FILE, I1_LINGER.
# tools/check_i1_systemd_selftest.sh drives them.
set -u
MODE=before
case "${1:-}" in
  "") ;; --after-reboot) MODE=after ;;
  -h|--help) sed -n 2,22p "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "check_i1_systemd: unknown argument '$1' (try --help)" >&2; exit 2 ;;
esac
SYSTEMCTL=${I1_SYSTEMCTL:-systemctl}
LOGINCTL=${I1_LOGINCTL:-loginctl}
STATE_FILE=${I1_STATE_FILE:-${XDG_STATE_HOME:-$HOME/.local/state}/gb-i1-systemd.state}
UNITS="stemd.service stem-sweep.timer fabricd.service"
boot_id() { [ -n "${I1_BOOT_ID:-}" ] && { echo "$I1_BOOT_ID"; return; }; cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo unknown; }

command -v "$SYSTEMCTL" >/dev/null 2>&1 || { echo "FAIL  no systemctl: this check is for Linux with systemd --user"; exit 1; }
"$SYSTEMCTL" --user is-system-running >/dev/null 2>&1 || "$SYSTEMCTL" --user list-units >/dev/null 2>&1 \
  || { echo "FAIL  the systemd user manager does not answer (systemctl --user): no linger, or no login session?"; exit 1; }

if [ "$MODE" = after ]; then
  [ -f "$STATE_FILE" ] || { echo "FAIL  no record of the pre-reboot run ($STATE_FILE): run this script without --after-reboot first"; exit 1; }
  before_boot=$(sed -n 's/^boot_id=//p' "$STATE_FILE")
  if [ "$before_boot" = "$(boot_id)" ]; then
    echo "FAIL  this is the SAME boot as the pre-reboot run (boot id unchanged): the machine has not been rebooted"
    exit 1
  fi
  echo "reboot confirmed: boot id changed; up since $(uptime -s 2>/dev/null || echo '?')"
fi

linger=${I1_LINGER:-$("$LOGINCTL" show-user "$(id -un)" --property=Linger 2>/dev/null | sed 's/^Linger=//')}
poll=0; [ "$MODE" = after ] && poll=120
fail=0; report=""
for u in $UNITS; do
  i=0; state=""
  while :; do
    state=$("$SYSTEMCTL" --user is-active "$u" 2>/dev/null || true); [ -n "$state" ] || state=unknown
    [ "$state" = active ] && break
    [ "$poll" -gt 0 ] || break
    i=$((i+2)); [ "$i" -gt "$poll" ] && break
    sleep 2
  done
  enabled=$("$SYSTEMCTL" --user is-enabled "$u" 2>/dev/null || true); [ -n "$enabled" ] || enabled=unknown
  [ "$state" = active ] || fail=1
  report="$report
$u|$state|$enabled|$i"
done

printf '\n%-22s %-10s %-10s %s\n' "unit" "active" "enabled" "waited(s)"
echo "$report" | sed 1d | while IFS='|' read -r u s e w; do printf '%-22s %-10s %-10s %s\n' "$u" "$s" "$e" "$w"; done
echo
echo "$report" | sed 1d | while IFS='|' read -r u s e w; do
  [ "$s" = active ] && continue
  case "$u" in
    fabricd.service) echo "  $u is $s: the installer writes it but does not start it. Run: systemctl --user enable --now fabricd" ;;
    *)               echo "  $u is $s: see: systemctl --user status ${u%.*}   (and journalctl --user -u ${u%.*})" ;;
  esac
done
if [ "$linger" = yes ]; then echo "linger: yes (the user manager starts at boot without a login)"
else echo "linger: ${linger:-unknown}  -> the units will NOT start at boot until you log in. Run: loginctl enable-linger \"\$(id -un)\""; fail=1; fi

# Started at boot, not by a login (the header): after a reboot only, and only once the units are up.
if [ "$MODE" = after ] && [ "$fail" = 0 ]; then
  uid=$(id -u)
  # this user's oldest login session start, in microseconds since boot (empty when there is none)
  first_login=""
  # a loginctl that FAILS is not "no sessions": it could not tell, so the order is unproven
  if ! sessions=$("$LOGINCTL" list-sessions --no-legend 2>/dev/null); then
    echo "FAIL  loginctl list-sessions failed: cannot tell whether a login started the units (not the same as no sessions)"
    fail=1
    sessions=""
  fi
  for sid in $(printf '%s\n' "$sessions" | awk -v u="$uid" '$2==u{print $1}'); do
    t=$("$LOGINCTL" show-session "$sid" -p TimestampMonotonic --value 2>/dev/null)
    case "$t" in ''|*[!0-9]*) continue ;; esac
    if [ -z "$first_login" ] || [ "$t" -lt "$first_login" ]; then first_login=$t; fi
  done
  if [ "$fail" != 0 ]; then
    :   # reported above
  elif [ -z "$first_login" ]; then
    echo "started at boot: no login session for this user, so nothing was started by one"
  else
    late=""
    t=$("$SYSTEMCTL" show "user@$uid.service" -p ActiveEnterTimestampMonotonic --value 2>/dev/null)
    case "$t" in ''|0|*[!0-9]*) late="$late user@$uid.service(unreadable)" ;;
      *) [ "$t" -lt "$first_login" ] || late="$late user@$uid.service" ;; esac
    for u in $UNITS; do
      t=$("$SYSTEMCTL" --user show "$u" -p ActiveEnterTimestampMonotonic --value 2>/dev/null)
      case "$t" in ''|0|*[!0-9]*) late="$late $u(unreadable)" ;;
        *) [ "$t" -lt "$first_login" ] || late="$late $u" ;; esac
    done
    if [ -n "$late" ]; then
      echo "FAIL  started by a login, not at boot (is lingering on?):$late entered active after this user's first login session began, or its time could not be read"
      fail=1
    else
      echo "started at boot: user@$uid.service and all three units were active before the first login session began"
    fi
  fi
fi

if [ "$MODE" = before ]; then
  mkdir -p "$(dirname "$STATE_FILE")"
  { echo "boot_id=$(boot_id)"; echo "recorded=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "$report" | sed 1d | sed 's/^/unit=/'; } > "$STATE_FILE"
  echo
  if [ "$fail" = 0 ]; then
    echo "BEFORE REBOOT: all three units active, linger on. Recorded the boot id in $STATE_FILE."
    echo "NOW (on this machine): reboot this machine:   sudo systemctl reboot"
    echo "Then log in (ssh is fine) and run:  sh tools/check_i1_systemd.sh --after-reboot"
  else
    echo "BEFORE REBOOT: not ready; fix the lines above and re-run before rebooting."
  fi
else
  echo
  [ "$fail" = 0 ] && echo "AFTER REBOOT: PASS: all three units came back active on a new boot." \
                  || echo "AFTER REBOOT: FAIL: see the lines above."
fi
exit "$fail"
