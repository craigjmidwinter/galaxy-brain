#!/bin/sh
# eye_readonly_symbols.sh: a readonly eye-go links nothing that can write (EPIC-read-only RO-11).
#
#   tools/eye_readonly_symbols.sh
#
# Builds eye-go as the `readonly` build and as the preview's `readonly,preview`, unstripped, and
# reads their symbols with `go tool nm`: no write method of internal/stemd's Client, and nothing of
# internal/ui/send, internal/ui/term, internal/sign or internal/cred (packages that may not exist
# yet). Two controls: the Client's read methods must be seen, so the symbol names are what the
# patterns expect, and each pattern must match a planted line. One line per check, then PASS or FAIL.
# Offline, like eye_build.sh. Never run this on a machine whose stemd is in use; Go runs on a test machine.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root/minds-eye/eye-go"
command -v go >/dev/null 2>&1 || { echo "eye_readonly_symbols: no go on PATH" >&2; exit 2; }
export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

write='eye-go/internal/stemd\.(\*\{0,1\}Client)\.\([Pp]ost\|[Pp]ut\|[Pp]atch\|[Dd]elete\|[Ss]end\|[Rr]espond\|[Aa]nswer\)'
pkgs='eye-go/internal/\(ui/send\|ui/term\|sign\|cred\)[./]'

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
failed=0

m=github.com/x/minds-eye/eye-go/internal
for planted in "$m/stemd.(*Client).Post" "$m/stemd.(*Client).PostAnswer" "$m/stemd.(*Client).send" \
	"$m/ui/send.New" "$m/ui/term.(*Model).Keys" "$m/sign.Sign" "$m/cred.Load"; do
	if ! printf '0 T %s\n' "$planted" | grep -q -e "$write" -e "$pkgs"; then
		echo "FAIL control: the patterns miss $planted"; failed=1
	fi
done

for tags in readonly readonly,preview; do
	bin="$tmp/eye-go-$tags"
	go build -trimpath -tags "$tags" -o "$bin" ./cmd/eye-go
	go tool nm "$bin" >"$tmp/nm-$tags"
	reads=$(grep -c 'eye-go/internal/stemd\.(\*Client)\.' "$tmp/nm-$tags" || true)
	hits=$(grep -c -e "$write" -e "$pkgs" "$tmp/nm-$tags" || true)
	if [ "$reads" -eq 0 ]; then
		echo "FAIL symbols $tags: no stemd.Client method seen; the pattern is wrong"; failed=1
	elif [ "$hits" -ne 0 ]; then
		echo "FAIL symbols $tags: $hits write symbols"; grep -e "$write" -e "$pkgs" "$tmp/nm-$tags" | head -5; failed=1
	else
		echo "PASS symbols $tags: $reads stemd.Client symbols, none that writes; no send, term, sign or cred"
	fi
	if "$bin" --version | grep -q "tags: $tags\$"; then
		echo "PASS version $tags: $("$bin" --version)"
	else
		echo "FAIL version $tags: $("$bin" --version)"; failed=1
	fi
done

[ "$failed" -eq 0 ] && { echo "PASS readonly-symbols"; exit 0; }
echo "FAIL readonly-symbols"
exit 1
