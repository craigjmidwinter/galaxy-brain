#!/bin/sh
# Exercise install/install.sh and install/fabricd.service on a Linux box that REALLY RUNS
# systemd — activation, not template rendering — and emit a receipt that can be graded
# without trusting anyone's summary.
#
#     sh tests/linux_systemd_check.sh            # refuses a dirty tree
#     GB_ALLOW_DIRTY=1 sh tests/linux_systemd_check.sh
#
# WHY THIS EXISTS. The launchd side was proved on 2026-08-28 by booting the agent out and back
# in on a real Mac. The systemd side had no equivalent: the unit was RENDERED by the installer
# and read by humans, and `tests/install_service_dest.sh` checks WHERE it is written, not
# whether systemd can start it. READINESS-REPORT gap 5d is what a wrong-but-plausible unit
# costs — a daemon that looks healthy and cannot survive a reboot.
#
# WHY IT COPIES VIA `git archive` AND REFUSES A DIRTY TREE. An earlier version tarred the live
# working tree minus `.git` and printed no SHA, so the bytes it executed were not bound to any
# commit — a receipt that could not be re-derived. Independent review called that out and was
# right. `git archive "$SHA"` extracts the COMMIT, so what runs in the container is exactly
# what the SHA contains, and a dirty tree is refused so the SHA is not a half-truth.
#
# NOT part of CI and not part of `unittest discover`, for the same reason as
# `tests/install_guard.sh`: it needs Docker and several minutes. DESTRUCTIVE ONLY INSIDE ITS
# OWN CONTAINER — it never touches the operator's real service, prefix or state.
set -eu

IMAGE=gb-systemd-test
NAME=gb-systemd-check
BIND=172.17.0.2
PORT=9443
UID_T=1001
RUNTIME="/run/user/$UID_T"
REPO=$(cd "$(dirname "$0")/.." && pwd)

pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  PASS  $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; }
uexec() { docker exec -u you -e HOME=/home/you -e "XDG_RUNTIME_DIR=$RUNTIME" "$NAME" "$@"; }

command -v docker >/dev/null 2>&1 || { echo "docker is required"; exit 2; }
[ -f "$REPO/install/install.sh" ] || { echo "not a Galaxy Brain checkout: $REPO"; exit 2; }

# --- the SHA this run is bound to -------------------------------------------------------
DIRTY=$(git -C "$REPO" status --porcelain)
if [ -n "$DIRTY" ] && [ "${GB_ALLOW_DIRTY:-0}" != "1" ]; then
    echo "REFUSING: the working tree is dirty, so a SHA on this receipt would be a half-truth."
    echo "$DIRTY" | sed 's/^/    /'
    echo "Commit first, or re-run with GB_ALLOW_DIRTY=1 and do not call the result a receipt."
    exit 2
fi
SHA=$(git -C "$REPO" rev-parse HEAD)
TREE_STATE=$([ -n "$DIRTY" ] && echo "DIRTY (GB_ALLOW_DIRTY=1)" || echo "clean")

echo "=== provenance ==="
echo "  source SHA        $SHA"
echo "  working tree      $TREE_STATE"
echo "  bytes under test  git archive $SHA  (the COMMIT, not the live tree)"

echo
echo "=== 0. a Linux box that really runs systemd ==="
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker build -q -f "$REPO/tests/Dockerfile.systemd" -t "$IMAGE" "$REPO/tests" >/dev/null
docker run -d --name "$NAME" --privileged --cgroupns=host \
    -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock "$IMAGE" >/dev/null
i=0; while [ $i -lt 20 ]; do
    case "$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)" in
        running|degraded) break ;;
    esac
    i=$((i+1)); sleep 2
done
[ "$(docker exec "$NAME" ps -p 1 -o comm=)" = "systemd" ] \
    && ok "systemd is PID 1" || bad "systemd is not PID 1"

echo
echo "=== environment, measured inside the container ==="
OS_NAME=$(docker exec "$NAME" sh -c '. /etc/os-release; printf "%s" "$PRETTY_NAME"')
SYSTEMD_V=$(docker exec "$NAME" sh -c 'systemctl --version | head -1')
PY_V=$(docker exec "$NAME" sh -c 'python3 --version 2>&1')
KERNEL=$(docker exec "$NAME" sh -c 'uname -srm')
echo "  OS                $OS_NAME"
echo "  systemd           $SYSTEMD_V"
echo "  python            $PY_V"
echo "  kernel/arch       $KERNEL"
echo "  tmux              $(docker exec "$NAME" sh -c 'command -v tmux || echo ABSENT')"

docker exec "$NAME" systemctl start systemd-logind >/dev/null 2>&1 || true
docker exec "$NAME" loginctl enable-linger you >/dev/null 2>&1 || true
i=0; while [ $i -lt 20 ]; do
    uexec systemctl --user is-system-running >/dev/null 2>&1 && break
    i=$((i+1)); sleep 2
done
uexec systemctl --user is-system-running >/dev/null 2>&1 \
    && ok "the user systemd instance is up" || bad "no user systemd instance"

echo
echo "=== 1-2. a DEFAULT install writes a loader unit carrying a NON-DEFAULT bind/port ==="
git -C "$REPO" archive --format=tar "$SHA" \
  | docker exec -i "$NAME" sh -c \
      "mkdir -p /home/you/src && tar -xf - -C /home/you/src; \
       chown -R you:you /home/you/src"
uexec sh -c "cd /home/you/src && sh install/install.sh --bind $BIND --port $PORT --no-preflight" >/dev/null 2>&1
UNIT=/home/you/.config/systemd/user/fabricd.service
uexec test -f "$UNIT" \
    && ok "unit written to the systemd --user loader directory" \
    || bad "no unit in the loader directory"
uexec grep -q -- "--bind $BIND --port $PORT" "$UNIT" \
    && ok "unit carries --bind $BIND --port $PORT" \
    || bad "unit does not carry the stated bind/port"
uexec grep -q "ExecStart=/home/you/.local/bin/gbd" "$UNIT" \
    && ok "ExecStart names a persistent installed path" \
    || bad "ExecStart does not name the installed binary"

echo
echo "=== 3. systemd ACTIVATES it and the daemon binds that exact address ==="
# The CIDR is the operator's act; install.sh deliberately refuses to write it (gap 5a).
uexec sh -c "echo 172.17.0.0/16 > /home/you/.fabric/trusted-networks"
uexec systemctl --user daemon-reload
uexec systemctl --user enable --now fabricd.service >/dev/null 2>&1
sleep 2
[ "$(uexec systemctl --user is-active fabricd.service || true)" = "active" ] \
    && ok "fabricd.service is active under systemd" || bad "unit did not activate"
docker exec "$NAME" ss -ltn 2>/dev/null | grep -q "$BIND:$PORT" \
    && ok "listening on $BIND:$PORT" || bad "not listening on $BIND:$PORT"

echo
echo "=== 3b. the bearer boundary holds on that socket ==="
# Both directions. A check that only proved the refusal would pass against a daemon that
# refuses everyone, which is not the property being claimed.
uexec /home/you/.local/bin/gb identity >/dev/null 2>&1 || true
uexec test -f /home/you/.fabric/token \
    && ok "gb identity created a token (mode $(uexec stat -c '%a' /home/you/.fabric/token))" \
    || bad "no token was created"
UNAUTH=$(docker exec "$NAME" curl -s --max-time 5 "http://$BIND:$PORT/api/health" || true)
echo "    unauthenticated -> $(printf '%s' "$UNAUTH" | cut -c1-72)"
case "$UNAUTH" in
    *"bearer token is required"*) ok "unauthenticated non-loopback peer is REFUSED" ;;
    *) bad "unauthenticated peer was NOT refused: $UNAUTH" ;;
esac
AUTH=$(uexec sh -c "curl -s --max-time 5 -H \"Authorization: Bearer \$(cat /home/you/.fabric/token)\" http://$BIND:$PORT/api/health" || true)
echo "    authenticated   -> $(printf '%s' "$AUTH" | cut -c1-72)"
case "$AUTH" in
    *'"ok": true'*) ok "authenticated peer is SERVED (ok: true)" ;;
    *) bad "authenticated peer was not served: $AUTH" ;;
esac

echo
echo "=== 4. a restart keeps the bind ==="
PID1=$(uexec systemctl --user show fabricd.service -p MainPID --value || true)
uexec systemctl --user restart fabricd.service
sleep 2
PID2=$(uexec systemctl --user show fabricd.service -p MainPID --value || true)
[ -n "$PID1" ] && [ -n "$PID2" ] && [ "$PID1" != "$PID2" ] \
    && ok "restarted into a new process ($PID1 -> $PID2)" || bad "process did not restart"
docker exec "$NAME" ss -ltn 2>/dev/null | grep -q "$BIND:$PORT" \
    && ok "still listening on $BIND:$PORT after restart" || bad "bind lost across restart"

echo
echo "=== 5. a full reboot brings it back BY ITSELF (lingering) ==="
docker restart "$NAME" >/dev/null
i=0; while [ $i -lt 25 ]; do
    case "$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)" in
        running|degraded) break ;;
    esac
    i=$((i+1)); sleep 2
done
# logind is what honours lingering at boot. The image trims most units, so start it explicitly
# rather than discovering later that this step measured the trimming instead of the unit.
docker exec "$NAME" systemctl start systemd-logind >/dev/null 2>&1 || true
i=0; while [ $i -lt 25 ]; do
    [ "$(uexec systemctl --user is-active fabricd.service 2>/dev/null || true)" = "active" ] && break
    i=$((i+1)); sleep 2
done
[ "$(uexec systemctl --user is-active fabricd.service 2>/dev/null || true)" = "active" ] \
    && ok "unit self-started after reboot (nobody ran start)" || bad "unit did not come back"
docker exec "$NAME" ss -ltn 2>/dev/null | grep -q "$BIND:$PORT" \
    && ok "bound to $BIND:$PORT after reboot" || bad "wrong bind after reboot"

echo
echo "=== 6. preflight agrees, against the running configuration ==="
uexec /home/you/.local/bin/gb preflight 2>&1 | grep "service-unit" | sed 's/^/    /'
uexec /home/you/.local/bin/gb preflight 2>&1 | grep -q "PASS service-unit" \
    && ok "gb preflight reports PASS service-unit" || bad "preflight does not pass the unit check"

echo
echo "=== 7. targeted regression, in THIS environment ==="
echo "    \$ python3 -m unittest tests.test_sessions.SpecIsValidatedBeforeTmuxIsRequiredTest \\"
echo "                           tests.test_sessions.CreateRefusesAnUnusableSpecTest"
TARGETED=$(uexec sh -c "cd /home/you/src && python3 -m unittest \
    tests.test_sessions.SpecIsValidatedBeforeTmuxIsRequiredTest \
    tests.test_sessions.CreateRefusesAnUnusableSpecTest 2>&1 | tail -3" || true)
echo "$TARGETED" | sed 's/^/    /'
case "$TARGETED" in
    *OK*) ok "targeted regression OK" ;;
    *) bad "targeted regression did not pass" ;;
esac

echo
echo "=== 8. full suite, same PID-1 environment ==="
echo "    \$ python3 -m unittest discover -s tests -q"
FULL=$(uexec sh -c "cd /home/you/src && python3 -m unittest discover -s tests -q 2>&1 | tail -3" || true)
echo "$FULL" | sed 's/^/    /'
case "$FULL" in
    *OK*) ok "full suite OK in the PID-1 systemd environment" ;;
    *) bad "full suite did not pass" ;;
esac
uexec test -e /home/you/.galaxy-brain \
    && bad "canary: ~/.galaxy-brain was created" \
    || ok "canary: ~/.galaxy-brain was never created"

echo
echo "================ RECEIPT ================"
echo "  source SHA   $SHA ($TREE_STATE)"
echo "  OS           $OS_NAME"
echo "  systemd      $SYSTEMD_V"
echo "  python       $PY_V"
echo "  kernel       $KERNEL"
echo "  bind         $BIND:$PORT"
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ] || exit 1
echo "container left running as '$NAME'; remove with: docker rm -f $NAME"
