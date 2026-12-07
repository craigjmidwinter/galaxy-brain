#!/bin/sh
# install.sh: the whole Galaxy Brain stack from one clone, on macOS or Linux.
#
#   sh install.sh               galaxy-brain, then brainstem, then minds-eye
#   sh install.sh --rc FILE     the shell rc file brainstem adds its helpers to
#   sh install.sh --uninstall   undo it: restore what each layer backed up
#   sh install.sh --help
#
# It runs each layer's own installer, in dependency order, and stops at the
# first one that fails. Each one is idempotent and backs up what it edits, so a
# re-run is safe. It needs no sudo and reaches no network; brainstem's installer starts its daemon (see README).
# On Windows, run the three install.ps1 scripts instead (README.md, "Install").
set -eu
# Tells each layer's installer it runs under this one, so a warning this script
# handles itself (PATH, below) is printed as a note instead.
GALAXY_BRAIN_STACK_INSTALL=1
export GALAXY_BRAIN_STACK_INSTALL

HERE=$(cd "$(dirname "$0")" && pwd)
RC=""
DO_UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --rc) [ $# -ge 2 ] || { echo "install.sh: --rc needs a file" >&2; exit 2; }
          RC=$2; shift 2 ;;
    --uninstall) DO_UNINSTALL=1; shift ;;
    -h|--help) sed -n 2,12p "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown argument '$1' (try --help)" >&2; exit 2 ;;
  esac
done

# brainstem adds shell helpers to ONE rc file. Use the shell you actually run,
# not a guess: zsh -> ~/.zshrc, bash -> ~/.bashrc. Anything else: say so.
if [ -z "$RC" ]; then
  case "${SHELL:-}" in
    */zsh) RC="$HOME/.zshrc" ;;
    */bash) RC="$HOME/.bashrc" ;;
    *) echo "install.sh: your shell (${SHELL:-unset}) is not zsh or bash;" >&2
       echo "  name the rc file to edit:  sh install.sh --rc ~/.profile" >&2
       exit 2 ;;
  esac
fi

if [ "$DO_UNINSTALL" -eq 1 ]; then
  # Reverse order. Each layer restores what it changed from its own backups; the
  # PATH block below is inside the rc file brainstem restores, and is stripped
  # here too for an rc brainstem never backed up.
  sh "$HERE/minds-eye/install.sh" --uninstall || true
  (cd "$HERE/brainstem" && bash ./install.sh --uninstall) || true
  sh "$HERE/galaxy-brain/install/install.sh" --uninstall || true
  if [ -f "$RC" ] && grep -qF '# >>> galaxy-brain stack: ~/.local/bin on PATH >>>' "$RC"; then
    sed '/# >>> galaxy-brain stack: ~\/.local\/bin on PATH >>>/,/# <<< galaxy-brain stack <<</d' "$RC" > "$RC.new" \
      && cat "$RC.new" > "$RC" && rm -f "$RC.new" && echo "removed the PATH block from $RC"
  fi
  exit 0
fi
# pkg_hint <tool>: the command that installs <tool> here, with the package manager this
# machine really has (brew on macOS; apt, dnf, yum, pacman, zypper or apk on Linux). No
# brew hint on Linux. Prints nothing useful it cannot back: an unknown manager gets the
# tool's name and a plain instruction.
pkg_hint() {
  _t="$1"
  if [ "$(uname -s)" = "Darwin" ]; then
    case "$_t" in
      ssh-keygen) echo "ssh-keygen ships with macOS; if it is missing: brew install openssh" ;;
      python3)    echo "brew install python" ;;
      fd)         echo "brew install fd" ;;
      *)          echo "brew install $_t" ;;
    esac
    return 0
  fi
  if   command -v apt-get >/dev/null 2>&1; then _pm="sudo apt-get install -y"; _py=python3; _ssh=openssh-client; _fd=fd-find
  elif command -v dnf     >/dev/null 2>&1; then _pm="sudo dnf install -y";     _py=python3; _ssh=openssh;        _fd=fd-find
  elif command -v yum     >/dev/null 2>&1; then _pm="sudo yum install -y";     _py=python3; _ssh=openssh;        _fd=fd-find
  elif command -v pacman  >/dev/null 2>&1; then _pm="sudo pacman -S --needed"; _py=python;  _ssh=openssh;        _fd=fd
  elif command -v zypper  >/dev/null 2>&1; then _pm="sudo zypper install -y";  _py=python3; _ssh=openssh;        _fd=fd
  elif command -v apk     >/dev/null 2>&1; then _pm="sudo apk add";            _py=python3; _ssh=openssh-keygen; _fd=fd
  else echo "install $_t with your distribution's package manager"; return 0
  fi
  case "$_t" in
    python3)    _p=$_py ;;
    ssh-keygen) _p=$_ssh ;;
    fd)         _p=$_fd ;;
    *)          _p=$_t ;;
  esac
  echo "$_pm $_p"
}

for need in git python3 tmux; do
  command -v "$need" >/dev/null 2>&1 || {
    echo "install.sh: '$need' is required and is not on your PATH." >&2
    echo "  Install it:  $(pkg_hint "$need")" >&2
    exit 1; }
done
command -v ssh-keygen >/dev/null 2>&1 || {
  echo "install.sh: note: ssh-keygen is not on your PATH; \`gb identity\` needs it." >&2
  echo "  Install it:  $(pkg_hint ssh-keygen)" >&2; }

step() {
  echo ""
  echo "== $1"
}

step "1/3 galaxy-brain (jobs, runners, the bus)"
sh "$HERE/galaxy-brain/install/install.sh" || {
  echo "install.sh: galaxy-brain's installer failed; nothing after it was run." >&2; exit 1; }

step "2/3 brainstem (sessions, the daemon, asks), shell helpers in $RC"
(cd "$HERE/brainstem" && bash ./install.sh "$RC") || {
  echo "install.sh: brainstem's installer failed; minds-eye was not run." >&2; exit 1; }

step "3/3 minds-eye (the interface)"
(cd "$HERE/minds-eye" && sh ./install.sh) || {
  echo "install.sh: minds-eye's installer failed." >&2; exit 1; }

# Every layer links its commands into ~/.local/bin, and none of them puts that
# on PATH, so without this "open a new shell" finds no `gb`. One marked block,
# added once, with the rc file backed up first.
MARK="# >>> galaxy-brain stack: ~/.local/bin on PATH >>>"
if ! grep -qF "$MARK" "$RC" 2>/dev/null; then
  [ -f "$RC" ] && cp -p "$RC" "$RC.bak-stack-$(date +%Y%m%d%H%M%S)"
  cat >> "$RC" <<'EOB'
# >>> galaxy-brain stack: ~/.local/bin on PATH >>>
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac
# <<< galaxy-brain stack <<<
EOB
  echo ""
  echo "== PATH: added ~/.local/bin to $RC"
fi

cat <<EOF

== Installed: galaxy-brain, brainstem and minds-eye.

Next:
  1. Open a new shell (or: . "$RC"), so ~/.local/bin is on your PATH.
  2. gb identity        this machine's identity and token (once per machine)
  3. gb preflight       what this machine still needs, one line per item
  4. eye --help         the interface
EOF
