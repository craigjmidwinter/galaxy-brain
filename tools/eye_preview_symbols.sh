#!/bin/sh
# eye_preview_symbols.sh: the preview's legacy transport is never in a gated build (EPIC-read-only RO-16).
#
#   tools/eye_preview_symbols.sh
#
# legacy7431.go (internal/stemd, build tag `preview`) is the one place eye-go dials 127.0.0.1:7431.
# This builds eye-go as the `default` and `readonly` builds, unstripped, and reads their symbols with
# `go tool nm`: no symbol may match legacy7431 (any case). It also builds them stripped, with
# eye_build.sh's flags, and searches the bytes (a stripped Go binary keeps function names in its
# pclntab). The positive control is the `preview` build of internal/stemd's tests: its symbols must
# match, so the pattern is known to work.
#
# The preview binary itself (`--tags readonly,preview`, RO-16c) is checked the other way: it must
# carry legacy7431 (the control), and no symbol of internal/sign, internal/cred, internal/ui/send or
# internal/ui/term, and no write method on internal/stemd's types, where every request is made (a
# `(*Client).Post`-style method: Post, Put, Patch, Delete, Send, Press, Type, Answer, Respond,
# Snooze, Enqueue, alone or as a prefix; a view's key handler such as mirror's `(*Model).Press` is
# not a request and not matched). A forbidden package that does not exist in this tree passes trivially and says so.
# One line per check, then PASS or FAIL.
# Offline, like eye_build.sh. Never run this on a machine whose stemd is in use; Go runs on a test machine.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root/minds-eye/eye-go"
command -v go >/dev/null 2>&1 || { echo "eye_preview_symbols: no go on PATH" >&2; exit 2; }
export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
failed=0

for tags in "" readonly; do
	name=${tags:-default}
	bin="$tmp/eye-go-$name"
	go build -trimpath -tags "$tags" -o "$bin" ./cmd/eye-go
	go tool nm "$bin" >"$tmp/nm-$name"
	n=$(wc -l <"$tmp/nm-$name" | tr -d ' ')
	hits=$(grep -ci legacy7431 "$tmp/nm-$name" || true)
	if [ "$n" -lt 1000 ]; then
		echo "FAIL symbols $name: go tool nm read only $n lines"; failed=1
	elif [ "$hits" -ne 0 ]; then
		echo "FAIL symbols $name: $hits legacy7431 symbols"; grep -i legacy7431 "$tmp/nm-$name" | head -5; failed=1
	else
		echo "PASS symbols $name: $n symbols, no legacy7431"
	fi
	go build -trimpath -tags "$tags" -ldflags "-s -w" -o "$bin-stripped" ./cmd/eye-go
	if grep -aqi -e legacy7431 -e not-on-live-pin "$bin-stripped"; then
		echo "FAIL bytes $name: the stripped build carries the preview transport"; failed=1
	else
		echo "PASS bytes $name: stripped build has no legacy7431"
	fi
done

# The preview binary (readonly,preview).
pbin="$tmp/eye-go-preview"
go build -trimpath -tags readonly,preview -o "$pbin" ./cmd/eye-go
go tool nm "$pbin" >"$tmp/nm-bin-preview"
n=$(wc -l <"$tmp/nm-bin-preview" | tr -d ' ')
mine="galaxy-brain.invalid/minds-eye/eye-go"
pl=$(grep -ci legacy7431 "$tmp/nm-bin-preview" || true)
if [ "$n" -lt 1000 ]; then
	echo "FAIL symbols preview: go tool nm read only $n lines"; failed=1
elif [ "$pl" -gt 0 ]; then
	echo "PASS control preview-binary: $pl legacy7431 symbols in the readonly,preview build"
else
	echo "FAIL control preview-binary: no legacy7431 symbol in the readonly,preview build"; failed=1
fi
for pkg in internal/sign internal/cred internal/ui/send internal/ui/term; do
	exists="exists"
	[ -d "$pkg" ] || exists="does not exist yet: trivially"
	hits=$(grep -c -e "$mine/$pkg\." -e "$mine/$pkg/" "$tmp/nm-bin-preview" || true)
	if [ "$hits" -ne 0 ]; then
		echo "FAIL symbols preview: $hits symbols from $pkg"; grep -e "$mine/$pkg\." -e "$mine/$pkg/" "$tmp/nm-bin-preview" | head -5; failed=1
	else
		echo "PASS symbols preview: no $pkg ($exists)"
	fi
done
writes='\.\(?\*?[A-Za-z0-9_]+\)?\.(Post|Put|Patch|Delete|Send|Press|Type|Answer|Respond|Snooze|Enqueue)([A-Z][A-Za-z0-9_]*)?(\.[a-z0-9_.]+)?$'
hits=$(grep -F "$mine/internal/stemd." "$tmp/nm-bin-preview" | grep -cE "$writes" || true)
methods=$(grep -F "$mine/internal/stemd." "$tmp/nm-bin-preview" | grep -cE '\)\.[A-Z]' || true)
if [ "$hits" -ne 0 ]; then
	echo "FAIL symbols preview: $hits write-method symbols in internal/stemd"
	grep -F "$mine/internal/stemd." "$tmp/nm-bin-preview" | grep -E "$writes" | head -10; failed=1
elif [ "$methods" -lt 20 ]; then
	echo "FAIL symbols preview: only $methods methods of internal/stemd read; the pattern is wrong"; failed=1
else
	echo "PASS symbols preview: no write method among $methods methods of internal/stemd"
fi

go test -c -tags preview -o "$tmp/stemd-preview.test" ./internal/stemd
go tool nm "$tmp/stemd-preview.test" >"$tmp/nm-preview"
ctl=$(grep -ci legacy7431 "$tmp/nm-preview" || true)
if [ "$ctl" -gt 0 ]; then
	echo "PASS control preview: $ctl legacy7431 symbols in the preview build of internal/stemd"
else
	echo "FAIL control preview: no legacy7431 symbol in the preview build; the pattern is wrong"; failed=1
fi

[ "$failed" -eq 0 ] && { echo "PASS preview-symbols"; exit 0; }
echo "FAIL preview-symbols"
exit 1
