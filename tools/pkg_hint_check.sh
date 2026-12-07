#!/bin/sh
# OSS A4: the installer names this machine's package manager, and never brew on Linux.
# pkg_hint is cut out of install.sh and run against a PATH holding only stubs.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/gb-pkg-hint.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
sed -n '/^pkg_hint() {/,/^}/p' "$HERE/install.sh" > "$T/fn.sh"
[ -s "$T/fn.sh" ] || { echo "FAIL  pkg_hint not found in install.sh"; exit 1; }
pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  PASS  $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; }
hint() {  # <os> <package manager stub or -> <tool>
  rm -rf "$T/bin"; mkdir "$T/bin"
  printf '#!/bin/sh\necho %s\n' "$1" > "$T/bin/uname"; chmod +x "$T/bin/uname"
  [ "$2" = "-" ] || { printf '#!/bin/sh\n' > "$T/bin/$2"; chmod +x "$T/bin/$2"; }
  env -i PATH="$T/bin" /bin/sh -c ". '$T/fn.sh'; pkg_hint $3" 2>&1
}
check() {  # <label> <expected substring> <os> <pm> <tool>
  out=$(hint "$3" "$4" "$5")
  case "$out" in *"$2"*) ok "$1: $out" ;; *) bad "$1: wanted '$2', got '$out'" ;; esac
}
check "apt: tmux"        "sudo apt-get install -y tmux"        Linux apt-get tmux
check "apt: ssh-keygen"  "openssh-client"                      Linux apt-get ssh-keygen
check "dnf: python3"     "sudo dnf install -y python3"         Linux dnf python3
check "pacman: python3"  "sudo pacman -S --needed python"      Linux pacman python3
check "apk: ssh-keygen"  "sudo apk add openssh-keygen"         Linux apk ssh-keygen
check "zypper: tmux"     "sudo zypper install -y tmux"         Linux zypper tmux
check "macOS: tmux"      "brew install tmux"                   Darwin - tmux
for pm in apt-get dnf yum pacman zypper apk -; do
  out=$(hint Linux "$pm" fd)
  case "$out" in *brew*) bad "brew hint on Linux ($pm): $out" ;; *) ok "no brew on Linux ($pm)" ;; esac
done
echo; echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
