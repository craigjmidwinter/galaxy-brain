#!/bin/sh
# eye_gate.sh: the eye-go gate (EPIC-eye-core EC-90; EPIC-read-only RO-90; acceptance A6, A7, A9, A10).
#
#   tools/eye_gate.sh [--tags tag[,tag]]
#
# One result line per check, `PASS|FAIL|BLOCKED <check> ...`, then `EYE-GATE PASS <sha>`,
# `EYE-GATE FAIL <sha>` (exit 1) or `EYE-GATE BLOCKED <sha>` (exit 3). A BLOCKED check is not a
# pass. The startup number is that of the host the gate runs on; run it on each OS (A7).
#
# Offline, like eye_build.sh. Never run this on a machine whose stemd is in use; Go runs on a test
# machine.
set -eu

SIZE_LIMIT=20000000 # A7: each binary under 20 MB
TARGETS="linux/amd64 linux/arm64 darwin/arm64 windows/amd64"

tags=""
case "${1:-}" in
'') ;;
--tags) tags=${2:?eye_gate: --tags needs a list} ;;
-h|--help) sed -n 2,13p "$0"; exit 0 ;;
*) echo "eye_gate: unknown argument $1" >&2; exit 2 ;;
esac

root=$(cd "$(dirname "$0")/.." && pwd)
mod="$root/minds-eye/eye-go"
command -v go >/dev/null 2>&1 || { echo "eye_gate: no go on PATH" >&2; exit 2; }
py=$(command -v python3 || command -v python) || { echo "eye_gate: no python3 on PATH" >&2; exit 2; }
export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

sha=$(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)
log=$(mktemp)
trap 'rm -f "$log"' EXIT # replaced below, once the fake's log directory exists
failed=0
blocked=0

pass() { echo "PASS $*"; }
fail() { echo "FAIL $*"; failed=1; }
block() { echo "BLOCKED $*"; blocked=1; }

# check <name> <command...>: one line; the command's output is shown only when it fails.
check() {
	name=$1; shift
	if "$@" >"$log" 2>&1; then
		pass "$name"
	else
		cat "$log"
		fail "$name"
	fi
}

gofmt_clean() (
	cd "$mod" && out=$(gofmt -l cmd internal) && [ -z "$out" ] || { echo "$out"; exit 1; }
)
go_in_mod() ( cd "$mod" && go "$@" )

# 1. the four builds
built=0
if [ -n "$tags" ]; then
	sh "$root/tools/eye_build.sh" --all --tags "$tags" >"$log" 2>&1 || built=1
else
	sh "$root/tools/eye_build.sh" --all >"$log" 2>&1 || built=1
fi
builds=$(cat "$log")
tagset=$(printf '%s' "$tags" | tr ',' '+')
[ -n "$tagset" ] || tagset=default
[ "$built" -eq 0 ] || cat "$log"
for t in $TARGETS; do
	os=${t%/*}; arch=${t#*/}
	if printf '%s\n' "$builds" | grep -q "^BUILT .*/$tagset/$os-$arch/"; then
		pass "build $t"
	else
		fail "build $t"
	fi
done

check gofmt gofmt_clean
check vet go_in_mod vet -tags "$tags" ./...
# The test run, with the fake's request log kept across every test binary (RO-90: the fake's
# request log across the whole test run holds no POST). The log is added to internal/fakestemd by a
# build overlay of this run only, so no shipped binary carries it: one line `<binary> <method>
# <path>` per request. fakestemd's own tests send it writes on purpose (to see them refused), so its
# binary is not counted.
fakelog=$(mktemp -d)
trap 'rm -f "$log"; rm -rf "$fakelog"' EXIT
fake_overlay() (
	src="$mod/internal/fakestemd/fake.go"
	hook='	f.requests = append(f.requests, Request{'
	n=$(grep -c -F "$hook" "$src" || true)
	[ "$n" -eq 1 ] || { echo "fake-log: the hook point is not in fake.go once ($n)"; exit 1; }
	awk -v h="$hook" '{ print } index($0, h) == 1 { print "\trunLog(r.Method, path)" }' "$src" >"$fakelog/fake.go"
	cat >"$fakelog/zz_runlog.go" <<'GO'
package fakestemd

import (
	"os"
	"path/filepath"
)

// runLog appends one request to the gate's log (tools/eye_gate.sh's overlay; never in a build).
func runLog(method, path string) {
	name := os.Getenv("EYE_FAKE_REQUEST_LOG")
	if name == "" {
		return
	}
	f, err := os.OpenFile(name, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	f.WriteString(filepath.Base(os.Args[0]) + " " + method + " " + path + "\n")
}
GO
	printf '{"Replace":{"%s":"%s","%s":"%s"}}\n' "$src" "$fakelog/fake.go" \
		"$mod/internal/fakestemd/zz_runlog.go" "$fakelog/zz_runlog.go" >"$fakelog/overlay.json"
)
if fake_overlay >"$log" 2>&1; then
	check test env EYE_FAKE_REQUEST_LOG="$fakelog/requests.log" sh -c \
		'cd "$1" && shift && go "$@"' sh "$mod" test -count=1 -overlay "$fakelog/overlay.json" -tags "$tags" ./...
	total=$(grep -v '^fakestemd\.test' "$fakelog/requests.log" 2>/dev/null | grep -c . || true)
	writes=$(grep -v '^fakestemd\.test' "$fakelog/requests.log" 2>/dev/null | awk '$2 != "GET"' || true)
	bins=$(grep -v '^fakestemd\.test' "$fakelog/requests.log" 2>/dev/null | awk '{print $1}' | sort -u | wc -l | tr -d ' ')
	if [ "$total" -eq 0 ]; then
		fail "fake-get-only (no request logged: the overlay did not take)"
	elif [ -n "$writes" ]; then
		printf '%s\n' "$writes" | sort | uniq -c | head -20
		fail "fake-get-only ($(printf '%s\n' "$writes" | grep -c .) requests that are not GET)"
	else
		pass "fake-get-only ($total requests from $bins test binaries, every one a GET)"
	fi
else
	cat "$log"
	fail "test (the fake's log overlay)"
fi
if [ -n "$tags" ]; then
	check golden sh "$root/tools/eye_golden.sh" --tags "$tags"
else
	check golden sh "$root/tools/eye_golden.sh"
fi

# A9 prints its own lines; its last one is the result.
if [ -n "$tags" ]; then
	a9=0; sh "$root/tools/eye_a9_check.sh" --tags "$tags" >"$log" 2>&1 || a9=$?
else
	a9=0; sh "$root/tools/eye_a9_check.sh" >"$log" 2>&1 || a9=$?
fi
if [ "$a9" -eq 0 ]; then
	pass "a9 ($(tail -n 1 "$log"))"
elif [ "$a9" -eq 3 ]; then
	cat "$log"
	block "a9 ($(tail -n 1 "$log"))"
else
	cat "$log"
	fail "a9 ($(tail -n 1 "$log"))"
fi

check grep-selftest "$py" "$root/tools/eye_grep_gate.py" --selftest
check a9-selftest sh "$root/tools/eye_a9_check.sh" --selftest
check grep "$py" "$root/tools/eye_grep_gate.py"
check preview-symbols sh "$root/tools/eye_preview_symbols.sh"
check readonly-symbols sh "$root/tools/eye_readonly_symbols.sh"

# A10, the minimum loop: its lines, then its result (BLOCKED while a write half waits).
a10=0
if [ -n "$tags" ]; then
	sh "$root/tools/eye_a10_check.sh" --tags "$tags" >"$log" 2>&1 || a10=$?
else
	sh "$root/tools/eye_a10_check.sh" >"$log" 2>&1 || a10=$?
fi
sed '$d' "$log"
case "$a10" in
0) pass "a10 ($(tail -n 1 "$log"))" ;;
3) block "a10 ($(tail -n 1 "$log"))" ;;
*) fail "a10 ($(tail -n 1 "$log"))" ;;
esac

# Bosun's L14: a fixture typed as a stand-in (testdata/PROVISIONAL lists it) keeps the gate from
# PASS until its story's own fixture replaces it and the line is deleted.
prov=$(cd "$mod" && find cmd internal -path '*/testdata/PROVISIONAL' -type f | sort)
listed=""
for p in $prov; do
	for f in $(grep -v '^[[:space:]]*#' "$mod/$p" | grep -v '^[[:space:]]*$'); do
		listed="$listed${listed:+, }$f"
	done
done
[ -z "$listed" ] || listed="$listed: SC-05"
# EC-02's stand-in fixtures (RO-91 F2): every file of that directory, until SC-01's replace them.
standins=""
for f in $(cd "$mod" && find internal/fakestemd/testdata/provisional -type f 2>/dev/null | sort); do
	standins="$standins${standins:+, }$f"
done
[ -z "$standins" ] || listed="$listed${listed:+; }$standins: SC-01"
if [ -n "$listed" ]; then
	block "provisional ($listed)"
else
	pass "provisional (no testdata/PROVISIONAL lists a file, no stand-in fixture)"
fi

# A7: size
for t in $TARGETS; do
	os=${t%/*}; arch=${t#*/}
	ext=""; [ "$os" = windows ] && ext=".exe"
	bin="$mod/dist/$tagset/$os-$arch/eye-go$ext"
	if ! printf '%s\n' "$builds" | grep -q "^BUILT .*/$tagset/$os-$arch/"; then
		fail "size $t (not built)"
		continue
	fi
	bytes=$(wc -c <"$bin" | tr -d ' ')
	if [ "$bytes" -lt "$SIZE_LIMIT" ]; then
		pass "size $t $bytes bytes"
	else
		fail "size $t $bytes bytes, limit $SIZE_LIMIT"
	fi
done

# The preview (RO-16): the readonly build plus the live pin's transport, `--tags readonly,preview`,
# on the two platforms it is run on; its vet and tests (Bosun's test across the UI among them).
prc=0
sh "$root/tools/eye_build.sh" --target linux/amd64 --target darwin/arm64 --preview >"$log" 2>&1 || prc=1
previews=$(cat "$log")
[ "$prc" -eq 0 ] || cat "$log"
for t in linux/amd64 darwin/arm64; do
	os=${t%/*}; arch=${t#*/}
	if ! printf '%s\n' "$previews" | grep -q "^BUILT .*/readonly+preview/$os-$arch/"; then
		fail "build preview $t"
		continue
	fi
	pass "build preview $t"
	bytes=$(wc -c <"$mod/dist/readonly+preview/$os-$arch/eye-go" | tr -d ' ')
	if [ "$bytes" -lt "$SIZE_LIMIT" ]; then
		pass "size preview $t $bytes bytes"
	else
		fail "size preview $t $bytes bytes, limit $SIZE_LIMIT"
	fi
done
check vet-preview go_in_mod vet -tags readonly,preview ./...
check test-preview go_in_mod test -count=1 -tags readonly,preview ./...

# A7: startup on this host, 20 runs, median under 300 ms.
host="$(go env GOOS)/$(go env GOARCH)"
ext=""; [ "$(go env GOOS)" = windows ] && ext=".exe"
bin="$mod/dist/$tagset/$(go env GOOS)-$(go env GOARCH)/eye-go$ext"
rc=0
"$py" - "$bin" >"$log" 2>&1 <<'PY' || rc=$?
import statistics, subprocess, sys, time

times = []
for _ in range(20):
    start = time.monotonic()
    try:
        p = subprocess.run([sys.argv[1], "--demo", "--exit-after-first-frame"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(e)
        sys.exit(1)
    times.append((time.monotonic() - start) * 1000)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace")
        if "flag provided but not defined: -demo" in err:
            sys.exit(3)
        print("exit %d: %s" % (p.returncode, err.strip()))
        sys.exit(1)
median = statistics.median(times)
print("median %.0f ms of 20 runs" % median)
sys.exit(0 if median < 300 else 1)
PY
case "$rc" in
0) pass "startup $host $(cat "$log")" ;;
3) echo "BLOCKED startup (no --demo yet: RO-04)"; blocked=1 ;;
*) fail "startup $host $(cat "$log")" ;;
esac

if [ "$failed" -ne 0 ]; then
	echo "EYE-GATE FAIL $sha"
	exit 1
fi
if [ "$blocked" -ne 0 ]; then
	echo "EYE-GATE BLOCKED $sha"
	exit 3
fi
echo "EYE-GATE PASS $sha"
