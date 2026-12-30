#!/bin/sh
# eye_a9_check.sh: the A9 navigation gate (EPIC-eye-core EC-09).
#
#   tools/eye_a9_check.sh [--tags tag[,tag]]
#   tools/eye_a9_check.sh --selftest      plant the harness's stub output and see it cover nothing
#
# Runs every Go test named TestA9* (a view's package runs internal/ui/navtest from one) and prints one
# line per check and view, then `PASS nav n/n` or `FAIL nav <id:view>...`. A BLOCKED check is not a
# pass. A view linked by cmd/eye-go/view_<name>.go that reports nothing fails. Lines of the harness's
# own stub view, navstub, are dropped: they cover no view and are not counted.
# Never run this on a machine whose stemd is in use; Go runs on a test machine.
set -eu

# selftest runs a copy of this script on a tree that links one view, fleet, with a "go" that only
# prints the planted lines.
selftest() (
	tmp=$(mktemp -d)
	trap 'rm -rf "$tmp"' EXIT
	mkdir -p "$tmp/bin" "$tmp/tools" "$tmp/minds-eye/eye-go/cmd/eye-go"
	: >"$tmp/minds-eye/eye-go/cmd/eye-go/view_fleet.go"
	cp "$1" "$tmp/tools/eye_a9_check.sh"
	printf '#!/bin/sh\ncat "$A9_PLANTED"\nexit "$A9_STATUS"\n' >"$tmp/bin/go"
	chmod +x "$tmp/bin/go"
	bad=0

	# plant <name> <go status> <want status> <want last line> <planted line...>
	plant() {
		name=$1 gostatus=$2 want=$3 last=$4
		shift 4
		printf '%s\n' "$@" >"$tmp/planted"
		rc=0
		got=$(PATH="$tmp/bin:$PATH" A9_PLANTED="$tmp/planted" A9_STATUS="$gostatus" \
			sh "$tmp/tools/eye_a9_check.sh" 2>/dev/null) || rc=$?
		if [ "$rc" -ne "$want" ] || [ "$(printf '%s\n' "$got" | sed -n '$s/ *$//p')" != "$last" ] ||
			printf '%s\n' "$got" | grep -q navstub; then
			printf 'missed %s: exit %s\n%s\n' "$name" "$rc" "$got"
			bad=1
		fi
	}
	plant "the stub covers no view" 0 1 "FAIL nav N1:fleet" \
		"PASS N1 shell" "PASS N1 navstub" "PASS N3 navstub" "BLOCKED N7-l Q13 navstub"
	plant "the stub is not counted" 0 0 "PASS nav 2/2" \
		"PASS N1 shell" "PASS N1 navstub" "PASS N1 fleet"
	plant "a failing stub still fails" 1 1 "FAIL nav go-test" \
		"PASS N1 shell" "FAIL N8 navstub: z acts and is not listed" "PASS N1 fleet"

	[ "$bad" -eq 0 ] || { echo "selftest FAIL"; exit 1; }
	echo "selftest ok: 3 planted outputs"
)

tags=""
case "${1:-}" in
"") ;;
--selftest) selftest "$0"; exit ;;
--tags) tags=${2:?eye_a9_check: --tags needs a list} ;;
*) echo "eye_a9_check: unknown argument $1" >&2; exit 2 ;;
esac

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root/minds-eye/eye-go"
command -v go >/dev/null 2>&1 || { echo "eye_a9_check: no go on PATH" >&2; exit 2; }
export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

out=$(mktemp)
trap 'rm -f "$out"' EXIT
status=0
go test -count=1 -v -tags "$tags" -run '^TestA9' ./... >"$out" 2>&1 || status=$?

lines=$(grep -E '^(PASS|FAIL|BLOCKED) N[0-9]' "$out" |
	grep -Ev '^((PASS|FAIL) N[^ ]+|BLOCKED N[^ ]+ [^ ]+) navstub(:|$)' || true)
for f in cmd/eye-go/view_*.go; do
	[ -e "$f" ] || continue
	case "$f" in *_test.go) continue ;; esac
	name=${f##*/view_}
	name=${name%.go}
	printf '%s\n' "$lines" | grep -Eq "^(PASS|FAIL) N[0-9]+ $name(:|\$)" ||
		lines="$lines
FAIL N1 $name: no TestA9 reports on this view"
done
printf '%s\n' "$lines" | sed '/^$/d'

# id:view for every line that fails, and separately for every line that is blocked on an open question.
bad=$(printf '%s\n' "$lines" | awk '
	$1 == "FAIL" { v = $3; sub(/:$/, "", v); print $2 ":" v }' | tr '\n' ' ')
blocked=$(printf '%s\n' "$lines" | awk '
	$1 == "BLOCKED" { print $2 ":" $4 }' | tr '\n' ' ')
total=$(printf '%s\n' "$lines" | grep -c . || true)
if [ "$status" -ne 0 ] && ! printf '%s\n' "$lines" | grep -q '^FAIL '; then
	cat "$out" >&2
	bad="${bad}go-test"
fi
if [ -n "$bad" ] || [ "$total" -eq 0 ]; then
	echo "FAIL nav ${bad}${blocked% }"
	exit 1
fi
# Only blocked checks remain: A9 does not pass, but nothing is broken (exit 3, the gate's BLOCKED).
if [ -n "$blocked" ]; then
	echo "BLOCKED nav ${blocked% }"
	exit 3
fi
echo "PASS nav $total/$total"
