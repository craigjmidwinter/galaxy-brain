#!/bin/sh
# eye_build.sh: build eye-go offline from the vendored tree (EPIC-eye-core EC-01, decision 3).
#
#   tools/eye_build.sh [--target os/arch | --all] [--tags tag[,tag] | --preview]
#
# --preview is the preview (EPIC-read-only RO-16): the readonly build plus the live pin's transport,
# `--tags readonly,preview`. A tag list that names `preview` without `readonly` is refused.
#
# With no target it builds for the host. Output goes to minds-eye/eye-go/dist/ (git-ignored):
#   dist/<tagset>/<os>-<arch>/eye-go[.exe]     tagset is the tags joined with '+', or 'default'
# and one line per target: BUILT <path> <bytes>.
#
# A build that needs the network fails: CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local.
# Never run this on a machine whose stemd is in use; Go runs on a test machine.
set -eu

ALL_TARGETS="linux/amd64 linux/arm64 darwin/arm64 windows/amd64"

root=$(cd "$(dirname "$0")/.." && pwd)
mod="$root/minds-eye/eye-go"

targets=""
tags=""
while [ $# -gt 0 ]; do
	case "$1" in
	--all) targets="$ALL_TARGETS"; shift ;;
	--target)
		[ $# -ge 2 ] || { echo "eye_build: --target needs os/arch" >&2; exit 2; }
		targets="$targets $2"; shift 2 ;;
	--tags)
		[ $# -ge 2 ] || { echo "eye_build: --tags needs a list" >&2; exit 2; }
		tags="$2"; shift 2 ;;
	--preview) tags="readonly,preview"; shift ;;
	-h|--help) sed -n 2,14p "$0"; exit 0 ;;
	*) echo "eye_build: unknown argument $1" >&2; exit 2 ;;
	esac
done

command -v go >/dev/null 2>&1 || { echo "eye_build: no go on PATH" >&2; exit 2; }
[ -n "$targets" ] || targets="$(go env GOOS)/$(go env GOARCH)"

case "$tags" in
*[!a-z0-9_,]*) echo "eye_build: tags may hold only a-z, 0-9, _ and ," >&2; exit 2 ;;
esac
case ",$tags," in
*,preview,*)
	case ",$tags," in
	*,readonly,*) ;;
	*) echo "eye_build: the preview is the readonly build plus one transport: use --preview (readonly,preview)" >&2; exit 2 ;;
	esac ;;
esac
tagset=$(printf '%s' "$tags" | tr ',' '+')
[ -n "$tagset" ] || tagset=default

version=$(tr -d ' \n' < "$root/VERSION")
commit=$(git -C "$root" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)

export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off

status=0
for t in $targets; do
	goos=${t%/*}; goarch=${t#*/}
	case " $ALL_TARGETS " in
	*" $t "*) ;;
	*) echo "eye_build: unsupported target $t (supported: $ALL_TARGETS)" >&2; exit 2 ;;
	esac
	ext=""; [ "$goos" = windows ] && ext=".exe"
	out="$mod/dist/$tagset/$goos-$goarch/eye-go$ext"
	mkdir -p "$(dirname "$out")"
	if (cd "$mod" && GOOS=$goos GOARCH=$goarch go build -trimpath -tags "$tags" \
		-ldflags "-s -w -X main.version=$version -X main.commit=$commit" \
		-o "$out" ./cmd/eye-go); then
		echo "BUILT $out $(wc -c < "$out" | tr -d ' ')"
	else
		echo "FAILED $goos/$goarch" >&2
		status=1
	fi
done
exit $status
