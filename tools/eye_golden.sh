#!/bin/sh
# eye_golden.sh: run only eye-go's golden tests (EPIC-eye-core EC-08).
#
#   tools/eye_golden.sh [--tags tag[,tag]] [--update]
#
# Every test whose name contains "Golden" is one. --update rewrites the golden files of the
# packages that use internal/golden; review the diff before committing it. --tags runs them under
# build tags (the gate passes its own); a frame that differs under `readonly` has its own typed
# *_readonly.txt file, which is never written by --update.
#
# Offline, like eye_build.sh. Never run this on a machine whose stemd is in use; Go runs on a test
# machine.
set -eu

update="" tags=""
while [ $# -gt 0 ]; do
	case "$1" in
	--update) update="-update" ;;
	--tags) tags=${2:?eye_golden: --tags needs a list}; shift ;;
	-h|--help) sed -n 2,13p "$0"; exit 0 ;;
	*) echo "eye_golden: unknown argument $1" >&2; exit 2 ;;
	esac
	shift
done
[ -z "$update" ] || [ -z "$tags" ] || { echo "eye_golden: --update takes no --tags" >&2; exit 2; }

command -v go >/dev/null 2>&1 || { echo "eye_golden: no go on PATH" >&2; exit 2; }
cd "$(dirname "$0")/../minds-eye/eye-go"

export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

if [ -z "$update" ]; then
	exec go test -count=1 -tags "$tags" -run Golden ./cmd/... ./internal/...
fi

# Only a test binary that imports internal/golden is sure to know -update.
golden=$(go list ./internal/golden)
pkgs=$(go list -f '{{.ImportPath}}{{range .TestImports}} {{.}}{{end}}{{range .XTestImports}} {{.}}{{end}}' ./cmd/... ./internal/... |
	awk -v g="$golden" '{ for (i = 2; i <= NF; i++) if ($i == g) { print $1; next } }')
if [ -z "$pkgs" ]; then
	echo "eye_golden: no package uses internal/golden yet; nothing to update"
	exit 0
fi
# shellcheck disable=SC2086 # one import path per word
exec go test -count=1 -run Golden $pkgs -update
