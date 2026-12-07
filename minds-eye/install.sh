#!/bin/sh
# install.sh — install Mind's Eye, the workspace composer.
#
# Mind's Eye is the THIRD source deploying into one prefix (Galaxy Brain's binaries, Galaxy Brain's library, and
# this). That situation already caused one silent incident: a whole-tree install from one repo
# deleted another's work from the PATH with no warning. Galaxy Brain's installer grew per-binary
# ownership and refuse-to-regress stamps in response; this follows the same discipline so the
# three sources cannot clobber each other.
#
#   * it writes ONLY `bin/eye` (plus the legacy `bin/perch` symlink) and `lib/mindseye/` —
#     never Galaxy Brain's binaries or library;
#   * it stamps what it deployed (commit + branch + time) beside Galaxy Brain's stamps;
#   * it REFUSES to overwrite a deployment this tree does not contain, unless --force.
#
# Nothing here needs sudo and nothing reaches the network.
#
# ----- the installed paths are mid-migration, on the SAME three-release rule as the
# ----- tmux option namespace (see mindseye/cli.py's namespace block, AGENTS.md).
#
# This installer used to lay down `lib/perch/`, a stamp called `perch`, and a layout file
# called `perch-layout.json`. The project has been `eye` for long enough that those are dead
# names, and the installer is where a stranger MEETS a dead name: they read `eye` in every
# doc, run this, and find a directory named after a project that no longer exists.
#
# They are not renamed in place, because a rename strands a machine mid-upgrade — bin symlinks,
# tmux keybindings and the sibling repo's default layout all resolve through the old path today.
# So, release 1 (here):
#
#   lib/       CANONICAL `lib/mindseye/`. `lib/perch` becomes a SYMLINK to it, so every path
#              already baked into a running machine still resolves. A real `lib/perch` left by
#              an older install of ours is migrated; one that is not ours is left alone.
#   stamp      CANONICAL `mindseye`. The legacy `perch` stamp is still WRITTEN, so an OLDER
#              copy of this installer still sees a deployment and still refuses to regress it.
#              Removing it first is how the regression guard gets silently disarmed.
#   layout     read new-then-legacy in `mindseye/workspace.py`; nothing here writes it.
#
# Release 2 drops the legacy stamp write, release 3 the `lib/perch` symlink. Neither goes
# until no machine in the fleet predates release 1.
set -eu

PROG=eye
PREFIX="${MINDSEYE_PREFIX:-${PERCH_PREFIX:-${FABRIC_PREFIX:-$HOME/.local}}}"
FORCE=0
DO_UNINSTALL=0

SRC=$(cd "$(dirname "$0")" && pwd)
BINDIR="$PREFIX/bin"
LIBDIR="$PREFIX/lib/mindseye"
LEGACY_LIBDIR="$PREFIX/lib/perch"
STAMP_DIR="$PREFIX/lib/agentfabric/.install-stamps"

usage() {
    cat <<EOF
$PROG — install the workspace composer

  sh install.sh [--prefix DIR] [--force] [--uninstall]

  --prefix DIR   install root (default: \$MINDSEYE_PREFIX, \$PERCH_PREFIX, \$FABRIC_PREFIX,
                 else \$HOME/.local)
  --force        install even when it would REGRESS a newer/divergent deployment
  --uninstall    remove eye's binary and library. Never touches Galaxy Brain or your layout.

Mind's Eye depends on Galaxy Brain for session enumeration but runs without it (layout and
command slots still work). It installs beside Galaxy Brain and never writes Galaxy Brain's files.
EOF
}

# EVERY path is derived from PREFIX in ONE place, re-run after option parsing. They used to be
# recomputed inline in each `--prefix` arm, which is how `LEGACY_LIBDIR` would have been added
# to the top of the file and quietly not to the flag.
_repath=0
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)     PREFIX=$2; shift 2; _repath=1 ;;
        --prefix=*)   PREFIX=${1#--prefix=}; shift; _repath=1 ;;
        --force)      FORCE=1; shift ;;
        --uninstall)  DO_UNINSTALL=1; shift ;;
        -h|--help)    usage; exit 0 ;;
        *)            echo "$PROG: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [ "$_repath" = 1 ]; then
    BINDIR="$PREFIX/bin"
    LIBDIR="$PREFIX/lib/mindseye"
    LEGACY_LIBDIR="$PREFIX/lib/perch"
    STAMP_DIR="$PREFIX/lib/agentfabric/.install-stamps"
fi

STAMP="$STAMP_DIR/mindseye"
LEGACY_STAMP="$STAMP_DIR/perch"

say()  { printf '     %s\n' "$1"; }
ok()   { printf 'ok   %s\n' "$1"; }
die()  { printf '%s: %s\n' "$PROG" "$1" >&2; exit 1; }

if [ "$DO_UNINSTALL" = 1 ]; then
    # Only ever removes a symlink that resolves into OUR libdir. A `perch` on the PATH that
    # someone else installed is left exactly where it is.
    # Both names, same ownership test on each: a link that does not resolve
    # into OUR libdir belongs to somebody else and is left alone. An uninstall
    # that removed `eye` and left `perch` behind would be worse than one that
    # removed nothing, because the leftover still resolves to a deleted tree.
    # EITHER LIBDIR COUNTS AS OURS. A machine installed before the path migration has its bin
    # symlinks pointing into `lib/perch`; testing only the new path would declare those somebody
    # else's and leave them behind, dangling over a tree this same run deleted.
    for _n in eye perch; do
        if [ -L "$BINDIR/$_n" ]; then
            _t=$(readlink "$BINDIR/$_n" 2>/dev/null || true)
            case "$_t" in
                "$LIBDIR"/*|"$LEGACY_LIBDIR"/*)
                    rm -f "$BINDIR/$_n"; ok "removed $BINDIR/$_n" ;;
                *)  say "left in place (points outside $LIBDIR): $BINDIR/$_n" ;;
            esac
        fi
    done
    # `if`, not a trailing `&&` chain. An AND-list whose first test fails returns non-zero, and
    # whether `set -e` takes that as an exit is shell-dependent (bash does not, dash may). An
    # uninstall that stops there never reaches the stamps, and a stamp left behind arms the
    # regression guard against a deployment that is gone.
    if [ -d "$LIBDIR" ] && [ ! -L "$LIBDIR" ]; then
        rm -rf "$LIBDIR"
        ok "removed $LIBDIR"
    fi
    # The compat symlink is ours to remove only while it points AT our libdir. A real directory
    # there is either a pre-migration install of ours — which this is the uninstall for — or
    # someone else's, and the two are told apart by the same evidence used to migrate it.
    if [ -L "$LEGACY_LIBDIR" ]; then
        _t=$(readlink "$LEGACY_LIBDIR" 2>/dev/null || true)
        case "$_t" in
            "$LIBDIR") rm -f "$LEGACY_LIBDIR"; ok "removed $LEGACY_LIBDIR (compat link)" ;;
            *)         say "left in place (points outside $LIBDIR): $LEGACY_LIBDIR" ;;
        esac
    elif [ -d "$LEGACY_LIBDIR" ]; then
        if [ -e "$LEGACY_LIBDIR/bin/eye" ] && [ -d "$LEGACY_LIBDIR/mindseye" ]; then
            rm -rf "$LEGACY_LIBDIR"
            ok "removed $LEGACY_LIBDIR (pre-migration install)"
        else
            say "left in place (not a Mind's Eye install): $LEGACY_LIBDIR"
        fi
    fi
    rm -f "$STAMP" "$LEGACY_STAMP"
    say "your layout was NOT removed:"
    say "  $HOME/.fabric/mindseye-layout.json"
    say "  $HOME/.fabric/perch-layout.json (pre-migration; still read when the first is absent)"
    exit 0
fi

[ -f "$SRC/bin/eye" ]   || die "$SRC does not look like a Mind's Eye checkout (no bin/eye)"
[ -d "$SRC/mindseye" ]  || die "$SRC does not look like a Mind's Eye checkout (no mindseye/)"

command -v python3 >/dev/null 2>&1 || die "python3 is required (Debian/Ubuntu: apt-get install python3; Fedora: dnf install python3; Arch: pacman -S python; Alpine: apk add python3; macOS: brew install python)"
command -v tmux >/dev/null 2>&1 || say "warning: tmux is not on PATH; eye composes tmux layouts (Debian/Ubuntu: apt-get install tmux; Fedora: dnf install tmux; Arch: pacman -S tmux; Alpine: apk add tmux; macOS: brew install tmux)"

# ---------------------------------------------------------------------------
# provenance + the regression guard (same rule as Galaxy Brain's installer)
# ---------------------------------------------------------------------------
SRC_COMMIT=""; SRC_BRANCH=""
if command -v git >/dev/null 2>&1 && git -C "$SRC" rev-parse --git-dir >/dev/null 2>&1; then
    SRC_COMMIT=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || echo "")
    SRC_BRANCH=$(git -C "$SRC" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")
fi

# NEW STAMP FIRST, LEGACY AS THE FALLBACK — the same read order as the pane options, for the
# same reason. A machine deployed by a pre-migration installer has ONLY the legacy stamp, and an
# installer that read only the new name would find no deployment, report no guard, and overwrite
# it without a word. That is the exact incident the stamps were added for.
_stamp="$STAMP"
[ -f "$_stamp" ] || _stamp="$LEGACY_STAMP"
if [ -f "$_stamp" ] && [ -n "$SRC_COMMIT" ]; then
    _old=$(sed -n 's/^commit=//p' "$_stamp" | head -1)
    _oldbr=$(sed -n 's/^branch=//p' "$_stamp" | head -1)
    if [ -n "$_old" ] && [ "$_old" != "$SRC_COMMIT" ]; then
        if ! git -C "$SRC" cat-file -e "$_old^{commit}" 2>/dev/null; then
            [ "$FORCE" = 1 ] || die "refusing to install: eye is deployed from ${_oldbr:-?} @ $(echo "$_old" | cut -c1-12),
  a commit this checkout does not have at all. Cannot verify what would be lost.
  Run \`git fetch --all\` first, or --force if you have decided it should go."
        elif ! git -C "$SRC" merge-base --is-ancestor "$_old" "$SRC_COMMIT" 2>/dev/null; then
            if [ -n "$_oldbr" ] && [ "$_oldbr" = "$SRC_BRANCH" ]; then
                say "note: deployed $(echo "$_old" | cut -c1-12) is not in this tree, but both are
       branch '$SRC_BRANCH' — treating as a rebase of your own work."
            else
                [ "$FORCE" = 1 ] || die "refusing to install: this would REGRESS eye.
  deployed from ${_oldbr:-?} @ $(echo "$_old" | cut -c1-12), which this tree
  ($SRC_BRANCH @ $(echo "$SRC_COMMIT" | cut -c1-12)) does not contain.
  Rebase so this tree contains it, or --force."
            fi
        fi
    fi
fi

# ---------------------------------------------------------------------------
# install: stage then swap, so a failure never leaves a half-installed eye
# ---------------------------------------------------------------------------
mkdir -p "$PREFIX/lib" "$BINDIR" "$STAMP_DIR"
STAGE="$LIBDIR.new.$$"
rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$SRC/mindseye" "$STAGE/mindseye"
cp -R "$SRC/bin" "$STAGE/bin"
[ -d "$SRC/docs" ] && cp -R "$SRC/docs" "$STAGE/docs"
find "$STAGE" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$STAGE" -name '*.pyc' -type f -exec rm -f {} + 2>/dev/null || true
# chmod the REAL file, not the back-compat shim. `perch` is a symlink to
# `eye`; chmod follows it, so this worked by accident, and it would have
# broken silently the day the shim is removed.
chmod 755 "$STAGE/bin/eye"

if [ -d "$LIBDIR" ]; then
    OLD="$LIBDIR.old.$$"
    mv "$LIBDIR" "$OLD"; mv "$STAGE" "$LIBDIR"; rm -rf "$OLD"
    ok "replaced $LIBDIR"
else
    mv "$STAGE" "$LIBDIR"
    ok "installed $LIBDIR"
fi

# BOTH NAMES, NEW ONE FIRST. `eye` is what every doc now tells you to type;
# `perch` is what is already on this machine's PATH, in tmux keybindings
# and in the sibling repo's default layout. Installing only the new name
# would break a live workspace on upgrade; installing only the old one
# would ship documentation for a command that does not exist. So: both,
# additively, and the compat name goes when the rename does.
ln -sfn "$LIBDIR/bin/eye" "$BINDIR/eye"
ln -sfn "$LIBDIR/bin/perch" "$BINDIR/perch"
ok "$BINDIR/eye -> $LIBDIR/bin/eye"
ok "$BINDIR/perch -> $LIBDIR/bin/perch (compat)"

# THE OLD LIBDIR PATH, KEPT RESOLVABLE. `lib/perch` is not just a name in this file: it is
# baked into whatever already points at it on a live machine — a hand-written tmux binding, a
# `PYTHONPATH`, a sibling repo's default layout, an operator's muscle memory. Renaming the
# directory and walking away is how those become "no such file" the next time the workspace is
# built. So the dead name survives as a symlink for the length of the migration, and the
# canonical tree lives at the live name.
#
# A real directory there is migrated only on EVIDENCE THAT IT IS OURS (our two files), the same
# ownership rule the bin symlinks use. Anything else — a directory someone else installed, a
# regular file, a link pointing elsewhere — is left exactly where it is and reported.
if [ -L "$LEGACY_LIBDIR" ]; then
    ln -sfn "$LIBDIR" "$LEGACY_LIBDIR"
    ok "$LEGACY_LIBDIR -> $LIBDIR (compat)"
elif [ -d "$LEGACY_LIBDIR" ]; then
    if [ -e "$LEGACY_LIBDIR/bin/eye" ] && [ -d "$LEGACY_LIBDIR/mindseye" ]; then
        _oldlib="$LEGACY_LIBDIR.pre-migration.$$"
        mv "$LEGACY_LIBDIR" "$_oldlib"
        ln -sfn "$LIBDIR" "$LEGACY_LIBDIR"
        rm -rf "$_oldlib"
        ok "migrated $LEGACY_LIBDIR -> $LIBDIR (was a directory, now a compat link)"
    else
        say "note: $LEGACY_LIBDIR is not a Mind's Eye install — left alone."
        say "      eye is installed at $LIBDIR; the old path will not resolve to it."
    fi
elif [ -e "$LEGACY_LIBDIR" ]; then
    say "note: $LEGACY_LIBDIR exists and is not a directory — left alone."
else
    ln -sfn "$LIBDIR" "$LEGACY_LIBDIR"
    ok "$LEGACY_LIBDIR -> $LIBDIR (compat)"
fi

# BOTH STAMPS. The new name is what this installer reads first; the legacy name is what an
# OLDER copy of this installer reads at all, and it is the only thing standing between a
# downgrade and a silent regression. It is written for exactly one release — see the header.
_stamp_body=$(
    echo "commit=$SRC_COMMIT"
    echo "branch=$SRC_BRANCH"
    echo "installed_at=$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || echo unknown)"
    echo "source=$SRC"
)
printf '%s\n' "$_stamp_body" > "$STAMP"
printf '%s\n' "$_stamp_body" > "$LEGACY_STAMP"
ok "stamped $STAMP"

case ":$PATH:" in
    *":$BINDIR:"*) ;;
    *) if [ -n "${GALAXY_BRAIN_STACK_INSTALL:-}" ]; then
           say "note: $BINDIR is not on your PATH yet; the stack installer adds it next"
       else
           say "note: $BINDIR is not on your PATH"
       fi ;;
esac

# `fab` may be installed but not on PATH yet (the stack installer adds PATH
# after this), so its own bin directory counts as found.
if command -v fab >/dev/null 2>&1 || [ -x "$BINDIR/fab" ]; then
    ok "Galaxy Brain's fab found — the navigator pane will run it"
else
    say "note: Galaxy Brain's \`fab\` is not on PATH. eye still runs; the navigator pane"
    say "      will show a command-not-found and session slots will have nothing to list."
fi

printf '\n  eye installed. `eye --help` for the grammar, docs/ for the rest.\n'
printf '  WARNING: a borrowed panel IS the conversation. Run `eye release` before\n'
printf '  killing the workspace by hand — see docs/CONTRACT.md §2.\n\n'
