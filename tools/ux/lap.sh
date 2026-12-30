#!/bin/sh
# lap.sh: a UX lap's light check: tests, the two builds the operator uses, and a playthrough of the real binary.
#
#   tools/ux/lap.sh [--light]
#
# --light is a UX-only lap's ship check: the builds, the read-only boundary's symbols and the playthrough,
# without the test suites (its last line says so). The full run follows and does not hold the ship.
#
# Output: minds-eye/eye-go/dist/ux-lap/ (git-ignored) and dist/ux-lap.tar.gz beside it, with the binaries,
# SHA256SUMS, one log per check, shots/<size>/ and, when goldens are stale, golden.patch. The playthrough is `eye-go --demo`: invented data, no network.
# On a Mac it drives a Mac build of the same commit.
# Linux is the preview (fabric's own 7431). Windows is `readonly` without `preview`: the preview ignores
# config.json, and the desktop's eye reads through the tunnel config.json names (EC-04f).
# Offline, like eye_build.sh. Run it on the test node only.
# One `PASS|FAIL <check>` line each; last line: `UX-LAP PASS|FAIL <sha>`.
set -eu
light=""
case "${1:-}" in
'') ;;
--light) light=1 ;;
*) sed -n 2,18p "$0"; exit 2 ;;
esac
root=$(cd "$(dirname "$0")/../.." && pwd)
mod="$root/minds-eye/eye-go"
out="$mod/dist/ux-lap"
sha=$(git -C "$root" rev-parse HEAD)
export CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off
rm -rf "$out" "$out.tar.gz"
mkdir -p "$out/shots"
lin="$mod/dist/readonly+preview/linux-amd64/eye-go"
win="$mod/dist/readonly/windows-amd64/eye-go.exe"
# The playthrough runs on this machine. Where the Linux binary cannot (a Mac), it drives this machine's own
# build of the same commit, which is not handed over.
host=$(go env GOOS)/$(go env GOARCH)
play="$mod/dist/readonly+preview/${host%/*}-${host#*/}/eye-go"
rm -f "$lin" "$win" "$play" # git-ignored, so an earlier lap's could still be here
failed=0
check() { # name, command...
	name=$1; shift
	if "$@" >"$out/$name.log" 2>&1; then
		echo "PASS $name"
	else
		echo "FAIL $name"; failed=1
		grep -E '^(---|\s+--- FAIL|FAIL|panic|.*\.go:[0-9]+:)' "$out/$name.log" | head -40 || true
	fi
}
unformatted() { cd "$mod" && test -z "$(gofmt -l cmd internal | tee /dev/stderr)"; }
tests() { cd "$mod" && go test -count=1 -timeout 30m -tags "$1" ./...; }
check vet sh -c "cd '$mod' && go vet ./..."
if [ -z "$light" ]; then
	check gofmt unformatted
	check test-default tests ""
	check test-readonly tests readonly
	check test-preview tests readonly,preview
fi
check build-linux sh "$root/tools/eye_build.sh" --preview --target linux/amd64
check build-windows sh "$root/tools/eye_build.sh" --tags readonly --target windows/amd64
[ "$play" = "$lin" ] || check build-host sh "$root/tools/eye_build.sh" --preview --target "$host"
check preview-symbols sh "$root/tools/eye_preview_symbols.sh"

[ ! -f "$lin" ] || cp "$lin" "$out/eye-go-linux-amd64"
[ ! -f "$win" ] || cp "$win" "$out/eye-go-windows-amd64.exe"
(cd "$out" && sha256sum eye-go-* >SHA256SUMS) || failed=1
if [ ! -x "$play" ]; then
	echo "FAIL playthrough: no build for $host"; failed=1
elif ! command -v tmux >/dev/null 2>&1; then
	echo "FAIL playthrough: no tmux on this machine"; failed=1
else
	"$play" --version
	python3 "$root/tools/tui_play.py" --steps "$root/tools/ux/eye.steps" --out "$out/shots" \
		--size 160x48 --size 100x30 --size 80x24 --size 58x20 -- "$play" --demo || failed=1
	python3 "$root/tools/tui_play.py" --steps "$root/tools/ux/nocolor.steps" --out "$out/shots/no-color" \
		--size 100x30 -- env NO_COLOR=1 "$play" --demo || failed=1
	python3 "$root/tools/tui_play.py" --steps "$root/tools/ux/small.steps" --out "$out/shots/small" \
		--size 58x20 -- "$play" --demo || failed=1
fi
# Stale goldens: hand back the rewrite as a patch to review, and leave the tree as it was shipped.
if [ -z "$light" ] && grep -q '^--- FAIL.*Golden' "$out"/test-*.log; then
	sh "$root/tools/eye_golden.sh" --update >"$out/golden-update.log" 2>&1 || true
	# The *_readonly.txt frames, which eye_golden.sh leaves to be typed: rewritten here for the review only.
	(cd "$mod" && go test -count=1 -tags readonly -run Golden ./internal/ui/fleet ./internal/ui/twoup -update) \
		>>"$out/golden-update.log" 2>&1 || true
	git -C "$root" diff -- '*/testdata/*' >"$out/golden.patch"
	git -C "$root" checkout -q -- minds-eye/eye-go
	echo "NOTE golden.patch: $(grep -c '^diff ' "$out/golden.patch" || true) golden files differ; review before committing"
fi
tar -czf "$out.tar.gz" -C "$mod/dist" ux-lap
[ "$failed" = 0 ] && { echo "UX-LAP PASS $sha${light:+ (light: no test suites)}"; exit 0; }
echo "UX-LAP FAIL $sha"
exit 1
