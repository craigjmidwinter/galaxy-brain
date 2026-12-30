#!/bin/sh
# eye_a10_check.sh: A10, the minimum loop (EPIC-read-only RO-90; PLAN-r1's RO-17 gate, kept here).
#
#   tools/eye_a10_check.sh [--tags tag[,tag]]
#
# One line per capability, from tests against the fake, then `A10 PASS` only when no line is
# BLOCKED or FAIL (a DEFERRED line carries its ruling and does not block), else
# `A10 BLOCKED <lines>` (exit 3) or `A10 FAIL <lines>` (exit 1). A write that still waits on its
# prerequisite is printed BLOCKED with the story or question it waits on, never PASS: in the
# read-only epic the answer lines are BLOCKED by construction, since no read-only build can answer.
# Never run this on a machine whose stemd is in use; Go runs on a test machine.
set -eu

tags=""
case "${1:-}" in
"") ;;
--tags) tags=${2:?eye_a10_check: --tags needs a list} ;;
*) echo "eye_a10_check: unknown argument $1" >&2; exit 2 ;;
esac

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root/minds-eye/eye-go"
command -v go >/dev/null 2>&1 || { echo "eye_a10_check: no go on PATH" >&2; exit 2; }
py=$(command -v python3 || command -v python) || { echo "eye_a10_check: no python3 on PATH" >&2; exit 2; }
export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

out=$(mktemp)
trap 'rm -f "$out"' EXIT
# Every test a line reads, in one run; their verdicts are read from -v's `--- PASS: <name>` lines.
go test -count=1 -v -tags "$tags" \
	-run '^(TestA10SessionState|TestA10NeedsYou|TestA10AsksList|TestA10BoardPins|TestKindsAndKeys|TestOrderAndMarks|TestOpenImageAndRequestLog|TestNoHTTP|TestWriteKeysDoNothing)$' \
	./cmd/eye-go ./internal/ui/asks >"$out" 2>&1 || true

failed="" blocked=""
# line <name> <test>...: PASS when every named test passed in this run, FAIL otherwise.
line() {
	name=$1; shift
	for t in "$@"; do
		if ! grep -q -- "--- PASS: $t " "$out"; then
			echo "FAIL $name ($t did not pass)"
			grep -A15 -- "--- FAIL: $t " "$out" | sed 's/^/    /' | head -30
			failed="$failed $name"
			return
		fi
	done
	echo "PASS $name"
}
# waits <name> <prerequisites>: a write half not built in this epic.
waits() {
	echo "BLOCKED $1 $2"
	blocked="$blocked $1"
}

line "L1 session-state" TestA10SessionState
line "L1 needs-you" TestA10NeedsYou
line "L2 asks-list" TestA10AsksList TestKindsAndKeys TestOrderAndMarks TestOpenImageAndRequestLog TestNoHTTP
waits "L2 asks-answer" "WR-08"
echo "DEFERRED L2 asks-snooze (Bosun Q42): no snooze from the eye in v1"
waits "L3 signed-answer" "SC-11, EC-14, WR-08"
waits "L4 dialog-typed" "WR-05"
line "L5 board-pins" TestA10BoardPins TestKindsAndKeys TestWriteKeysDoNothing
# EC-90's grep rule: no artifact, status-page or board-feed code path.
if "$py" "$root/tools/eye_grep_gate.py" >"$out" 2>&1; then
	echo "PASS no-overview-path"
else
	sed 's/^/    /' "$out"
	echo "FAIL no-overview-path"
	failed="$failed no-overview-path"
fi

if [ -n "$failed" ]; then
	echo "A10 FAIL${failed}${blocked:+ (BLOCKED$blocked)}"
	exit 1
fi
if [ -n "$blocked" ]; then
	echo "A10 BLOCKED${blocked}" | sed 's/ L/, L/g; s/BLOCKED, /BLOCKED /'
	exit 3
fi
echo "A10 PASS"
