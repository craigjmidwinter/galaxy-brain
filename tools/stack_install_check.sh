#!/bin/sh
# OSS A6: install, then uninstall, in a temp HOME. Pre-existing user files must come
# back byte-identical (sha256), and the install must name every file it changed.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/gb-stack-install.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
H="$T/home"; mkdir -p "$H/.claude" "$H/tmp"
printf '{\n  "theme": "dark",\n  "hooks": {}\n}\n' > "$H/.claude/settings.json"
printf 'set -g mouse on\n' > "$H/.tmux.conf"
printf 'export EDITOR=vi\n' > "$H/.bashrc"
sums() { (cd "$H" && sha256sum .claude/settings.json .tmux.conf .bashrc); }
sums > "$T/before"
pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  PASS  $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; }
run() { env -i HOME="$H" PATH="$PATH" SHELL=/bin/bash TMPDIR="$H/tmp" sh "$HERE/install.sh" --rc "$H/.bashrc" "$@" 2>&1; }

out=$(run); rc=$?
[ "$rc" = 0 ] && ok "install succeeded" || bad "install failed (rc=$rc): $(echo "$out" | tail -3)"
sums > "$T/during"
cmp -s "$T/before" "$T/during" && bad "install changed none of the seeded files" || ok "install did change them"
for f in "$H/.claude/settings.json" "$H/.tmux.conf" "$H/.bashrc"; do
  echo "$out" | grep -qF "$f" && ok "summary names $(basename "$f")" || bad "summary does not name $f"
done
echo "$out" | grep -q "(backup: " && ok "summary gives backup paths" || bad "summary gives no backup path"

out=$(run --uninstall); rc=$?
[ "$rc" = 0 ] && ok "uninstall succeeded" || bad "uninstall failed (rc=$rc)"
sums > "$T/after"
cmp -s "$T/before" "$T/after" && ok "settings.json, .tmux.conf and .bashrc byte-identical (sha256)" \
  || { bad "files differ after uninstall"; diff "$T/before" "$T/after"; }
n=$(find "$H/.local/bin" -type l 2>/dev/null | wc -l)
[ "$n" = 0 ] && ok "no command links left in ~/.local/bin" || bad "$n links left in ~/.local/bin"

echo; echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
