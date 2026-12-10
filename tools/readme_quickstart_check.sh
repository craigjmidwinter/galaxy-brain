#!/bin/sh
# OSS A2: the "One machine" quickstart runs as written (Linux, temp HOME, env -i). It lives in docs/INSTALL.md
# (the README links to it); the commands are EXTRACTED from the sh block under "## One machine", not retyped.
# Two lines cannot run literally in a script and are replaced, announced below:
#   git clone <url> ...   the clone comes from this checkout (no network), same target dir
#   exec $SHELL           a new shell: source the rc file the installer edited, in a fresh bash
# Each command's rc is recorded; the check stops at the first non-zero.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/gb-readme.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
H="$T/home"; mkdir -p "$H/tmp" "$T/work" "$H/.claude" "$H/.local/bin"
# The README lists the agent CLI as a prerequisite; a CI runner has none. Stand-in for the
# BINARY (preflight finds it in ~/.local/bin), so the result does not depend on the host.
printf '#!/bin/sh\necho "2.0.0 (stand-in for the README prerequisite)"\n' > "$H/.local/bin/claude"
chmod +x "$H/.local/bin/claude"
# The README lists a logged-in agent CLI as a prerequisite; CI cannot log in, so it stands in
# a credentials file for the LOGIN (preflight reads its presence and expiry, never its contents).
printf '{"claudeAiOauth":{"accessToken":"x","expiresAt":%s}}\n' "$(( ($(date +%s) + 86400 * 30) * 1000 ))" > "$H/.claude/.credentials.json"

# the block: first ```sh fence after the "## One machine" heading of docs/INSTALL.md
awk '/^##+ One machine/{f=1;next} f&&/^```sh/{b=1;next} b&&/^```/{exit} b{print}' "$HERE/docs/INSTALL.md" > "$T/block"
[ -s "$T/block" ] || { echo "FAIL  no sh block under '## One machine' in docs/INSTALL.md"; exit 1; }

: > "$T/script"
echo "cd '$T/work'" >> "$T/script"
n=0
while IFS= read -r line; do
  cmd=${line%%  #*}; cmd=$(printf '%s' "$cmd" | sed 's/[[:space:]]*#.*$//; s/[[:space:]]*$//')
  [ -n "$cmd" ] || continue
  n=$((n+1))
  run="$cmd"
  case "$cmd" in
    "git clone "*) run="git clone -q '$HERE' galaxy-brain" ;;
    # a new shell: the PATH a REAL interactive bash ends up with, the form timed_a3a/a3b use (cdaf9d9e). Sourcing
    # ~/.bashrc from a script is wrong on a stock Ubuntu one, which returns at once when not interactive
    'exec $SHELL') run='export PATH="$(bash --rcfile "$HOME/.bashrc" -ic '"'"'echo "$PATH"'"'"' 2>/dev/null | tail -1)"' ;;
  esac
  printf '%s\n' "echo '--- [$n] $cmd'" "$run" 'rc=$?; echo "rc=$rc"; [ $rc = 0 ] || { echo "FAIL  command '"$n"' exited $rc"; exit $rc; }' >> "$T/script"
done < "$T/block"
echo "  $n commands from the docs/INSTALL.md block"
# a throwaway identity for git (a clone needs none) and a bash rc so the PATH block has a home
# STEM_LAUNCHCTL / STEM_SYSTEMCTL, when the caller sets them, reach install.sh: a recording stub, so a run on a
# machine with a user manager or launchd (a Mac: tools/check_macos_rows.sh) installs nothing into either. CI
# sets neither.
SVC=""
[ -n "${STEM_LAUNCHCTL:-}" ] && SVC="$SVC STEM_LAUNCHCTL=$STEM_LAUNCHCTL"
[ -n "${STEM_SYSTEMCTL:-}" ] && SVC="$SVC STEM_SYSTEMCTL=$STEM_SYSTEMCTL"
# shellcheck disable=SC2086
env -i HOME="$H" PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin" SHELL=/bin/bash TMPDIR="$H/tmp" $SVC \
    bash "$T/script" > "$T/log" 2>&1
rc=$?
grep -E '^(--- \[|rc=|FAIL)' "$T/log"
grep -E '^PASS claude' "$T/log" | head -1 | sed "s|$H|<home>|"
if [ $rc != 0 ]; then echo; tail -15 "$T/log"; echo "FAIL  the README quickstart does not run as written"; exit 1; fi
echo "PASS  $n README commands ran as written (rc 0 each)"
