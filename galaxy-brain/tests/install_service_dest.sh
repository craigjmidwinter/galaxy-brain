#!/bin/sh
# Prove that --prefix/--state SANDBOX the service write (READINESS-REPORT gap 5b).
#
# The defect this guards: install.sh wrote the launchd plist / systemd --user unit to the
# platform loader directory unconditionally, so a trial install into a throwaway prefix
# replaced the operator's REAL unit — and `--prefix ... --uninstall` DELETED it. Found on
# 2026-08-25 by causing it on this machine.
#
# Every run here happens under a FAKE $HOME, so the loader directory under test is inside a
# temp dir and this script cannot touch the operator's real unit even when it fails. That is
# not politeness: a regression test for "it overwrote the real unit" that runs against the
# real unit would do the damage it is testing for.
#
# Laptop-local, like tests/install_guard.sh — not part of CI.
set -u

SRC=$(cd "$(dirname "$0")/.." && pwd -P)
T=$(mktemp -d "${TMPDIR:-/tmp}/gb-svc-dest.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT

case "$(uname -s)" in
    Darwin) LOADER_REL="Library/LaunchAgents"; UNIT=org.galaxybrain.fabricd.plist ;;
    Linux)  LOADER_REL=".config/systemd/user"; UNIT=fabricd.service ;;
    *)      echo "unsupported platform"; exit 1 ;;
esac

pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  PASS  $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; }

# A fresh fake home with a sentinel standing in for the operator's real, loaded unit.
fresh_home() {
    H="$T/home"
    rm -rf "$H"
    mkdir -p "$H/$LOADER_REL"
    printf 'SENTINEL-REAL-UNIT\n' > "$H/$LOADER_REL/$UNIT"
    LOADER="$H/$LOADER_REL/$UNIT"
}

# Run the installer under the fake home with nothing inherited from this shell's GB_*/FABRIC_*.
run() {
    env -u GB_PREFIX -u GB_STATE -u GB_PYTHON \
        -u FABRIC_PREFIX -u FABRIC_STATE -u FABRIC_PYTHON \
        HOME="$H" sh "$SRC/install/install.sh" "$@" 2>&1
}

sentinel_intact() { grep -q SENTINEL-REAL-UNIT "$LOADER" 2>/dev/null; }

echo "=== 1. sandboxed install (--prefix + --state) leaves the real unit alone ==="
fresh_home
out=$(run --prefix "$T/p1" --state "$T/s1" --no-preflight); rc=$?
[ "$rc" = 0 ] && ok "install succeeded (rc=0)" || bad "install failed (rc=$rc)"
sentinel_intact \
    && ok "real unit untouched" || bad "REAL UNIT OVERWRITTEN — the 5b defect"
[ -f "$T/p1/lib/galaxybrain/service/$UNIT" ] \
    && ok "unit written inside the sandbox" || bad "no unit under the sandbox prefix"
echo "$out" | grep -q "INERT" \
    && ok "said the unit is inert" || bad "did not say the unit is inert"
grep -q "$T/s1" "$T/p1/lib/galaxybrain/service/$UNIT" 2>/dev/null \
    && ok "sandbox unit carries the sandbox state dir" || bad "sandbox unit has wrong paths"

echo
echo "=== 2. --state ALONE sandboxes it too (the unit carries GB_STATE) ==="
fresh_home
out=$(run --state "$T/s2" --no-preflight); rc=$?
sentinel_intact \
    && ok "real unit untouched by --state alone" || bad "REAL UNIT REPOINTED at temp state"
echo "$out" | grep -q "INERT" && ok "said inert" || bad "did not say inert"

echo
echo "=== 3. --service-dir overrides, and is the way to write a real unit ==="
fresh_home
out=$(run --prefix "$T/p3" --state "$T/s3" --service-dir "$H/$LOADER_REL" --no-preflight)
sentinel_intact \
    && bad "override did NOT write the loader directory" || ok "override replaced the real unit"
grep -q "$T/s3" "$LOADER" 2>/dev/null \
    && ok "and it carries this install's paths" || bad "wrote something else"

echo
echo "=== 4. a DEFAULT install still writes the loader directory ==="
fresh_home
out=$(run --no-preflight); rc=$?
[ "$rc" = 0 ] && ok "install succeeded (rc=0)" || bad "install failed (rc=$rc)"
sentinel_intact \
    && bad "default install did NOT write the unit — over-corrected" \
    || ok "default install wrote the real unit"
grep -q "$H/.fabric" "$LOADER" 2>/dev/null \
    && ok "default unit carries the default state dir" || bad "default unit has wrong paths"

echo
echo "=== 5. sandboxed --uninstall does not delete the real unit ==="
fresh_home
run --prefix "$T/p5" --state "$T/s5" --no-preflight >/dev/null 2>&1
# Assert the thing being removed EXISTS first. Without this, "removed its own unit" passes
# on an installer that never wrote one — a check that is green for the wrong reason, which
# is the failure mode this repo names as measuring a proxy instead of the claim.
[ -f "$T/p5/lib/galaxybrain/service/$UNIT" ] \
    && ok "sandbox unit present before the uninstall" || bad "nothing to uninstall"
out=$(run --prefix "$T/p5" --state "$T/s5" --uninstall)
sentinel_intact \
    && ok "real unit survived a sandboxed uninstall" || bad "SANDBOXED UNINSTALL DELETED IT"
[ ! -f "$T/p5/lib/galaxybrain/service/$UNIT" ] \
    && ok "removed its own unit" || bad "left its own unit behind"
# The colon matters: the uninstall step also prints "State is NOT touched." unconditionally,
# and matching that instead would pass against the pre-fix installer. Measured 2026-08-27 —
# this check DID pass for that reason before it named the unit.
echo "$out" | grep -q "NOT touched: .*$UNIT" \
    && ok "named the real unit it did not remove" || bad "silent about the real unit"

echo
echo "=== 6. a DEFAULT --uninstall still removes the real unit ==="
fresh_home
run --no-preflight >/dev/null 2>&1
out=$(run --uninstall)
[ -f "$LOADER" ] && bad "default uninstall left the unit" || ok "default uninstall removed it"

echo
echo "=== 7. (macOS) an upgrade retires the legacy com.midwinter.fabricd plist ==="
if [ "$(uname -s)" = Darwin ]; then
    fresh_home
    LEGACY="$H/$LOADER_REL/com.midwinter.fabricd.plist"
    printf 'LEGACY-UNIT\n' > "$LEGACY"
    run --no-preflight >/dev/null 2>&1
    [ -f "$LEGACY" ] && bad "legacy plist left beside the new one (two daemons)" \
        || ok "legacy plist removed on upgrade"
    [ -f "$LOADER" ] && ok "new-label plist written" || bad "no new-label plist"
else
    echo "  SKIP  not macOS (the legacy label is a launchd fact)"
fi

echo
echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
