#!/bin/sh
# OSS A5: no fleet jargon in what a new user reads. Runs the stack install and
# `gb preflight` (and the --help of the main commands) in a temp HOME and greps the
# captured output for the names of one fleet's people, roles, hosts and products.
# `stem-ask --for <operator name>` is a functional flag value, tracked separately; stem-ask is not
# captured here.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/gb-stack-output.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
H="$T/home"; mkdir -p "$H/tmp"
# The pattern is assembled from parts so that this file itself holds no term whole.
TERMS="stew""ard|sta""sis|bo""sun|dai""sy|cra""ig|mid""winter|feren""ginar|op""al-|overv""iew"
if [ "${1:-}" = "--selftest" ]; then   # the gate must fire on a planted term, and stay quiet on clean text
  printf 'a clean line\n' | grep -q -i -E "$TERMS" && { echo "FAIL  selftest: matched clean text"; exit 1; }
  printf 'ask the %s\n' "stew""ard" | grep -q -i -E "$TERMS" || { echo "FAIL  selftest: did not fire"; exit 1; }
  echo "PASS  selftest: fires on a planted term, quiet on clean text"; exit 0
fi
# A MINIMAL PATH, the same on every host: the caller's own PATH would let a binary under the
# caller's home (a claude, say) put that home into the output.
REAL_HOME=${HOME:-}
run() { env -i HOME="$H" PATH="$H/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin" \
        SHELL=/bin/bash TMPDIR="$H/tmp" "$@" 2>&1; }

{ run sh "$HERE/install.sh" --rc "$H/.bashrc"; echo "== gb preflight"; run gb preflight
  for c in "gb --help" "eye --help" "stem --help" "stemd --help"; do echo "== $c"; run $c; done
} > "$T/out" 2>&1
# Command names (stem-steward is a shipped command) and paths are not prose.
sed -e "s|$H|<home>|g" -e "s|$HERE|<repo>|g" ${REAL_HOME:+-e "s|$REAL_HOME|<realhome>|g"} "$T/out" | grep -v "^  linked " > "$T/prose"
bytes=$(wc -c < "$T/prose")
if [ "$bytes" -lt 2000 ]; then echo "FAIL  captured only $bytes bytes: the install did not run"; sed -n 1,20p "$T/prose"; exit 1; fi
if grep -n -i -E "$TERMS" "$T/prose"; then echo "FAIL  fleet terms in the output above"; exit 1; fi
echo "PASS  $bytes bytes of install, preflight and --help output, no fleet terms"
