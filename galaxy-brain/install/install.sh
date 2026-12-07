#!/bin/sh
#
# install.sh — install Galaxy Brain on darwin or linux.
#
# CONTRACT §13. The operator's requirement, verbatim: "something I can install on all the
# targets easily." One honest path per target, and honest includes *refusing* rather
# than half-working.
#
# What this script is deliberately not:
#   - it never downloads anything (no curl-to-pipe, no package manager, no sudo);
#   - it never installs a VPN or node; the transport is the trusted LAN (CONTRACT 16.1),
#     and the network layer is the operator's own act (C-6's shape, applied one level down);
#   - it never starts the service. A runner not yet reachable on the LAN must fail
#     preflight and
#     STAY down and visible, not flap. So the unit/plist is written and left unloaded,
#     and this script prints the one command that starts it once preflight is clean.
#   - it never writes, moves, or deletes anything under $GB_STATE (legacy $FABRIC_STATE)
#     except creating
#     the directory itself at 0700. Identities, tokens, admitted-peers and job history
#     are not this script's property. --uninstall keeps all of it.
#
# POSIX sh. `set -eu` — no pipefail, because there is no pipefail in POSIX sh; every
# pipeline whose failure matters is split into two steps instead.
#
# Measured 2026-08-17 on the real targets, which is why the checks below are what they are:
#   host-a  Ubuntu 20.04.6 (past standard support), python3 3.8.10 — the FLOOR, not a
#              guess; git/docker/tmux/jq present; no `node` on PATH; no `stockfish`;
#              `claude` 2.1.220 at ~/.local/bin/claude (runs without node — bundled) whose
#              OAuth refresh token expired 2026-08-09; public address 203.0.113.10.
#   this Mac   darwin, python 3.14.7, tmux present, roaming NAT LAN.
#   both       the transport is the trusted LAN; the fabric installs no VPN. Preflight
#              reports reachability. This script will not fix it for you and must not
#              pretend it can. (Measured under the SSH-carrier model superseded on
#              2026-08-17; the host facts above still hold, the transport line does not.)

set -eu

# ---------------------------------------------------------------------------
# defaults and argument parsing
# ---------------------------------------------------------------------------

PROG=install.sh
PREFIX="${GB_PREFIX:-${FABRIC_PREFIX:-$HOME/.local}}"
STATE="${GB_STATE:-${FABRIC_STATE:-$HOME/.fabric}}"
PYTHON="${GB_PYTHON:-${FABRIC_PYTHON:-}}"
DO_SERVICE=1
# What the closing summary says about the service. Overwritten by whichever branch of the
# service step actually runs, so the two can never disagree again.
SERVICE_SUMMARY="written, not started"
DO_PREFLIGHT=1
DO_UNINSTALL=0

# Bin names that MUST exist in the source tree. bin/gbd and bin/gb are written
# by other builders in this same wave; if they are absent the checkout is incomplete and
# saying so beats installing a tree with no entry points.
REQUIRED_BINS="gbd gb fab"
# Installed when present. bin/gb-mcp is wave 2 and may not exist yet (CONTRACT §12).
OPTIONAL_BINS="gb-mcp"

# --------------------------------------------------------------------------
# PER-BINARY DEPLOYMENT AND THE REGRESSION GUARD (conductor's ruling, 2026-08-18)
#
# WHAT WENT WRONG. Two sessions develop on two branches and both deploy to one prefix. The
# installer replaced the WHOLE tree from whichever checkout ran it, so the second deploy of the
# day silently deleted the first's work from the operator's PATH: a `main` install removed
# `galaxybrain/tui/observe.py` outright and reverted three more modules, and `fab agents`
# started answering "unknown resource" minutes after they had been told the feature was live.
# Nothing warned. It was caught by accident.
#
# TWO MECHANISMS, because either alone is insufficient:
#
#   `--only <binaries>`  deploy just those binaries and the library paths they OWN, leaving
#                        every other binary's code byte-for-byte as installed. Ownership is the
#                        session split: `fab` owns the TUI, the gb binaries own the rest.
#                        This makes the common case non-conflicting rather than merely detected.
#
#   the STAMP guard      each deployed binary records the commit and branch it came from. A
#                        deploy that would replace a binary with a tree NOT CONTAINING the
#                        commit already installed is a regression, and is refused by name unless
#                        `--force`. This catches the case `--only` cannot: a full-tree deploy
#                        from a branch that is simply behind.
#
# Ownership is deliberately coarse and explicit. `fab` owns ONLY `galaxybrain/tui`; every shared
# module (bus, sessions, labels, runner, transport, federation, projectfile, fabup) belongs to
# the gb binaries, and the TUI consumes them read-only. A path owned by nobody is owned by a
# full deploy, which is what a release install still is.
owned_paths_for() {
    case "$1" in
        fab)                    echo "bin/fab galaxybrain/tui" ;;
        gbd|gb|gb-mcp)
            # The plumbing owns everything under galaxybrain/ EXCEPT the TUI, plus its own bin.
            # Enumerated at deploy time so a new module lands with the binaries that use it
            # rather than being silently left behind by a stale list here.
            echo "bin/$1 __galaxybrain_except_tui__" ;;
        *)                      echo "" ;;
    esac
}

ONLY_BINS=""      # empty means "everything", the release behaviour
FORCE=0
STAMP_DIR=".install-stamps"

usage() {
    cat <<EOF
$PROG — install Galaxy Brain (darwin, linux)

  sh install/install.sh [options]

Options
  --prefix DIR     install root for code and symlinks (default: \$HOME/.local)
  --state DIR      state directory (default: \$GB_STATE / \$FABRIC_STATE, else \$HOME/.fabric)
  --python PATH    python interpreter to record in the service definition
  --bind ADDR      address the installed service listens on (default: lan — loopback plus
                   every address inside \$STATE/trusted-networks, re-bound as they change;
                   with no trusted-networks that is loopback alone).
                   Loopback is single-machine. A fleet member needs its own LAN
                   address here AND that CIDR in \$STATE/trusted-networks, which
                   this script does not write: opting a machine onto the LAN is an
                   operator decision, the same class as admitting a peer.
  --port N         port for the installed service (default: 8787)
  --no-service     do not write the launchd plist / systemd --user unit
  --service-dir DIR
                   write the service definition to DIR. By default the unit goes to
                   the platform loader directory (~/Library/LaunchAgents,
                   ~/.config/systemd/user) ONLY for a DEFAULT install; any --prefix
                   or --state writes it inside the install instead, where nothing
                   will load it. Name a directory here to override that — including
                   to write a real, loadable unit from a non-default prefix.
  --no-preflight   do not run \`gb preflight\` at the end
  --only LIST      deploy only these binaries and the library paths they own
                   (comma or space separated: fab, gb, gbd, gb-mcp).
                   Everything else keeps the code already installed, so two
                   branches can deploy their own surfaces without clobbering.
  --force          install even when it would REGRESS a binary — that is, replace
                   one whose installed commit this tree does not contain. Prints
                   what would be lost either way; without --force it refuses.
  --uninstall      remove installed code, symlinks and the service definition.
                   NEVER removes state. See the note it prints.
  -h, --help       this text

Environment
  GB_PREFIX, GB_STATE, GB_PYTHON — same meanings as the flags. GB_* takes precedence;
  FABRIC_PREFIX, FABRIC_STATE, FABRIC_PYTHON are still accepted as a fallback.

Nothing here needs sudo. Nothing here reaches the network.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)      [ $# -ge 2 ] || { echo "$PROG: --prefix needs a directory" >&2; exit 2; }
                       PREFIX=$2; shift 2 ;;
        --prefix=*)    PREFIX=${1#--prefix=}; shift ;;
        --state)       [ $# -ge 2 ] || { echo "$PROG: --state needs a directory" >&2; exit 2; }
                       STATE=$2; shift 2 ;;
        --state=*)     STATE=${1#--state=}; shift ;;
        --python)      [ $# -ge 2 ] || { echo "$PROG: --python needs a path" >&2; exit 2; }
                       PYTHON=$2; shift 2 ;;
        --python=*)    PYTHON=${1#--python=}; shift ;;
        --bind)        [ $# -ge 2 ] || { echo "$PROG: --bind needs an address" >&2; exit 2; }
                       BIND=$2; shift 2 ;;
        --bind=*)      BIND=${1#--bind=}; shift ;;
        --port)        [ $# -ge 2 ] || { echo "$PROG: --port needs a number" >&2; exit 2; }
                       PORT=$2; shift 2 ;;
        --port=*)      PORT=${1#--port=}; shift ;;
        --no-service)  DO_SERVICE=0; shift ;;
        --service-dir) [ $# -ge 2 ] || { echo "$PROG: --service-dir needs a directory" >&2; exit 2; }
                       SERVICE_DIR=$2; shift 2 ;;
        --service-dir=*) SERVICE_DIR=${1#--service-dir=}; shift ;;
        --no-preflight) DO_PREFLIGHT=0; shift ;;
        --only)        [ $# -ge 2 ] || { echo "$PROG: --only needs a binary list" >&2; exit 2; }
                       ONLY_BINS=$(echo "$2" | tr ',' ' '); shift 2 ;;
        --only=*)      ONLY_BINS=$(echo "${1#--only=}" | tr ',' ' '); shift ;;
        --force)       FORCE=1; shift ;;
        --uninstall)   DO_UNINSTALL=1; shift ;;
        -h|--help)     usage; exit 0 ;;
        *)             echo "$PROG: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

# A trailing slash would double-slash every derived path AND defeat the default-install
# comparison that decides where the service definition goes, so normalise once, here,
# before the first thing derives from either.
while [ "${PREFIX%/}" != "$PREFIX" ] && [ "$PREFIX" != / ]; do PREFIX=${PREFIX%/}; done
while [ "${STATE%/}"  != "$STATE"  ] && [ "$STATE"  != / ]; do STATE=${STATE%/};  done

LIBDIR="$PREFIX/lib/galaxybrain"
# `lan`, not an address. A literal address frozen into the unit is how host-b went dark on
# 2026-10-07: a dock's NIC took a new lease and the daemon kept serving the old one. `lan`
# serves loopback plus every address `is_allowed_bind` admits, one socket each, re-checked as
# interfaces change — so it is exactly as safe as before: with no trusted-networks it is
# loopback alone, and no address outside a CIDR the operator declared is ever bound (CONTRACT
# 16.1). `--bind <addr>` still pins one address for anyone who wants that.
BIND="${BIND:-lan}"
PORT="${PORT:-8787}"
BINDIR="$PREFIX/bin"

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf '!! %s\n' "$*" >&2; }
die()  { printf '%s: %s\n' "$PROG" "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# where we are installing FROM
# ---------------------------------------------------------------------------

# $0's directory, resolved. `pwd -P` resolves symlinks in the path so a checkout reached
# through a symlinked directory still copies the real tree.
case "$0" in
    */*) SELF_DIR=${0%/*} ;;
    *)   SELF_DIR=. ;;
esac
SRC=$(cd "$SELF_DIR/.." && pwd -P) || die "cannot resolve the source tree from $0"

[ -f "$SRC/galaxybrain/__init__.py" ] || \
    die "$SRC does not look like a Galaxy Brain checkout (no galaxybrain/__init__.py)"

# ---------------------------------------------------------------------------
# platform
# ---------------------------------------------------------------------------

UNAME=$(uname -s 2>/dev/null || echo unknown)
case "$UNAME" in
    Darwin) PLATFORM=darwin ;;
    Linux)  PLATFORM=linux ;;
    *)      die "unsupported platform: $UNAME.
  darwin and linux install with this script. Windows is jobs-only and UNPROVEN —
  see install/install.ps1 and docs/INSTALL.md. There is no fourth path." ;;
esac

# ---------------------------------------------------------------------------
# WHERE THE SERVICE DEFINITION GOES
#
# launchd and systemd --user each read exactly ONE directory. Writing there is therefore
# not a path substitution like every other destination in this script — it reaches OUT of
# the install being performed and replaces whatever unit the operator already has. Until
# 2026-08-27 this script did that UNCONDITIONALLY: `DEST_DIR` was `$HOME/Library/LaunchAgents`
# or `$HOME/.config/systemd/user` no matter what `--prefix` and `--state` said. So a trial
# install into a throwaway prefix — the exact thing a stranger evaluating the installer
# reaches for — silently replaced their real unit with one pointing at a temp directory.
# Measured on 2026-08-25 by causing it on this machine; the damage was latent, because
# launchd was not reloaded and the next login would have started a unit whose binary was
# gone. READINESS-REPORT.md gap 5b; the reasoning is the katra decision
# "a sandboxed install writes a sandboxed unit".
#
# THE RULE. The loader directory belongs to a DEFAULT install. Move the install off its
# defaults with --prefix/--state (or GB_PREFIX/GB_STATE) and the unit is written INSIDE
# that install, at $LIBDIR/service, where nothing will load it — which is what a trial
# install should produce: the artifact, inspectable, inert. --service-dir names the
# directory outright and always wins, so an operator whose prefix or state genuinely
# lives elsewhere still gets a real unit by SAYING so. Same shape as --bind: the safe
# value is the default, the consequential one is stated.
#
# --state alone is enough to make an install a sandbox, not just --prefix: the unit
# carries GB_STATE, so writing it to the loader directory would repoint the operator's
# real daemon at the throwaway state directory. That is the 2026-08-25 damage exactly.
# ---------------------------------------------------------------------------

if [ "$PLATFORM" = darwin ]; then
    SERVICE_FILE=org.galaxybrain.fabricd.plist
    LOADER_DIR="$HOME/Library/LaunchAgents"
else
    SERVICE_FILE=fabricd.service
    LOADER_DIR="$HOME/.config/systemd/user"
fi

SERVICE_SANDBOXED=0
SERVICE_WHY=
if [ -n "${SERVICE_DIR:-}" ]; then
    SERVICE_WHY="you named it with --service-dir"
elif [ "$PREFIX" = "$HOME/.local" ] && [ "$STATE" = "$HOME/.fabric" ]; then
    SERVICE_DIR="$LOADER_DIR"
    SERVICE_WHY="default install"
else
    SERVICE_DIR="$LIBDIR/service"
    SERVICE_SANDBOXED=1
    SERVICE_WHY="sandboxed install (--prefix/--state is not the default)"
fi
SERVICE_DEST="$SERVICE_DIR/$SERVICE_FILE"

# ---------------------------------------------------------------------------
# uninstall — runs before any of the install checks, because you must be able to
# uninstall from a machine whose python is exactly the reason you are uninstalling.
# ---------------------------------------------------------------------------

# Remove $BINDIR/<name> only when it is ours: a symlink resolving into $LIBDIR. Anything
# else (a real file, someone else's link) is left alone and reported. Silently deleting a
# stranger's `gb` would be the worst possible way to be helpful.
remove_our_link() {
    _l="$BINDIR/$1"
    if [ ! -L "$_l" ] && [ -f "$_l" ] && grep -q 'generated by install.sh' "$_l" 2>/dev/null; then
        rm -f "$_l"; say "removed $_l (generated wrapper)"; return 0
    fi
    [ -L "$_l" ] || { [ -e "$_l" ] && warn "left in place (not a symlink we made): $_l"; return 0; }
    _t=$(readlink "$_l" 2>/dev/null) || _t=""
    case "$_t" in
        "$LIBDIR"/*) rm -f "$_l"; say "removed $_l" ;;
        *)           warn "left in place (points outside $LIBDIR): $_l -> $_t" ;;
    esac
}

if [ "$DO_UNINSTALL" -eq 1 ]; then
    step "uninstalling"
    say "State is NOT touched. Read the note at the end before you assume otherwise."

    for b in $REQUIRED_BINS $OPTIONAL_BINS; do remove_our_link "$b"; done

    if [ -d "$LIBDIR" ] && [ ! -L "$LIBDIR" ]; then
        rm -rf "$LIBDIR"
        say "removed $LIBDIR"
    else
        say "no installed code at $LIBDIR"
    fi

    # $SERVICE_DEST, not the loader directory unconditionally. Uninstall carried the SAME
    # defect as install and it is the worse half: `--prefix /tmp/trial --uninstall` DELETED
    # the operator's real unit outright, where the install path at least left a file behind.
    # Nothing recorded that; found on 2026-08-27 while fixing the install side.
    if [ "$PLATFORM" = darwin ]; then
        SVC_STOP="launchctl bootout gui/\$(id -u)/org.galaxybrain.fabricd"
    else
        SVC_STOP="systemctl --user disable --now fabricd"
    fi
    if [ -f "$SERVICE_DEST" ]; then
        # If it was ever loaded, removing the file leaves a loaded job pointing at code
        # that no longer exists. We do not run launchctl/systemctl ourselves — stopping a
        # daemon is an act with consequences on a live fleet, so it is the operator's command.
        rm -f "$SERVICE_DEST"
        say "removed $SERVICE_DEST"
        say "if you had loaded it, run:  $SVC_STOP"
    else
        say "no service definition at $SERVICE_DEST"
    fi
    if [ "$SERVICE_SANDBOXED" -eq 1 ]; then
        say "NOT touched: $LOADER_DIR/$SERVICE_FILE — this uninstall is $SERVICE_WHY, so it
     removed only the unit belonging to THIS install. If you meant the real one, re-run
     with --service-dir $LOADER_DIR, or delete that file by hand."
    fi

    cat <<EOF

Deliberately kept, at $STATE:
  peer/            this machine's identity — key, pub, fingerprint. Deleting it
                   de-admits this machine everywhere and forces a new C-6 admission.
  token            the bearer token. Deleting it locks out every peer holding it.
  admitted-peers   operator-edited admissions (C-6).
  runners          operator-verified inventory (D-20).
  runner.env       third-party credentials (C-5).
  jobs/            claims, done records, logs, worktrees — the job history.
  federation/, peers/   cursors. Deleting these replays a bus from offset 0.

Uninstall removes code and a service definition. It does not remove evidence, identity,
or credentials, and there is no flag that makes it. Remove $STATE by hand if you mean it.
EOF
    exit 0
fi

# ---------------------------------------------------------------------------
# python — the floor is 3.8, because host-a IS 3.8.10
# ---------------------------------------------------------------------------

step "checking python"

if [ -n "$PYTHON" ]; then
    command -v "$PYTHON" >/dev/null 2>&1 || die "--python $PYTHON: not executable"
else
    for c in python3 python; do
        if command -v "$c" >/dev/null 2>&1; then PYTHON=$c; break; fi
    done
    [ -n "$PYTHON" ] || die "no python3 on PATH.
  Galaxy Brain is stdlib-only and needs python 3.8 or newer (CONTRACT §0.1).
  Install your distribution's python3 yourself — this script does not run a package
  manager, and it will not ask you for sudo."
fi

PYTHON_ABS=$(command -v "$PYTHON")
PY_VER=$("$PYTHON_ABS" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null) \
    || die "$PYTHON_ABS did not run: it is on PATH but not a working interpreter"

# Fail on 3.7 or lower rather than installing something that cannot run. A tree installed
# under 3.7 fails later at import time inside a daemon, which is a much worse place to
# discover it than here.
if ! "$PYTHON_ABS" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 8) else 1)'; then
    die "python at $PYTHON_ABS is $PY_VER; Galaxy Brain requires 3.8 or newer.
  3.8 is the floor because it is what the oldest runner measured actually runs (3.8.10), and
  every module in this package is written to 3.8 syntax. Nothing here will work on 3.7:
  the failure would be an ImportError inside a daemon at 3am instead of a line here.
  Fix: install a newer python3 and re-run with --python /path/to/python3."
fi
say "ok   $PYTHON_ABS is $PY_VER (3.8 or newer is required)"

# ---------------------------------------------------------------------------
# source tree sanity
# ---------------------------------------------------------------------------

step "checking the source tree"
for b in $REQUIRED_BINS; do
    [ -f "$SRC/bin/$b" ] || die "missing $SRC/bin/$b.
  This checkout is incomplete. bin/gbd and bin/gb are the daemon and the CLI;
  installing a package with no entry points would produce a symlink to nothing."
done
say "ok   $SRC has galaxybrain/ and bin/{$(echo $REQUIRED_BINS | tr ' ' ',')}"

# ---------------------------------------------------------------------------
# state directory, 0700
# ---------------------------------------------------------------------------

step "state directory"
# 0700 because nearly everything under it is an identity, a credential, or a job's output,
# and host-a shares a box with unrelated media workloads (CONTRACT §2, galaxybrain.ensure_dir).
if [ -d "$STATE" ]; then
    chmod 700 "$STATE" 2>/dev/null || warn "could not chmod 700 $STATE — check it by hand"
    say "ok   $STATE exists (mode forced to 0700; contents untouched)"
else
    (umask 077 && mkdir -p "$STATE")
    chmod 700 "$STATE"
    say "ok   created $STATE at 0700"
fi
if [ "$STATE" != "$HOME/.fabric" ]; then
    # The service definition carries GB_STATE, so the DAEMON finds it. An interactive
    # `gb` will not: the CLI resolves state itself and defaults to ~/.fabric, so a
    # non-default state directory must also be exported in your shell or the CLI and the
    # daemon end up looking at two different state directories.
    warn "state is $STATE, not the default $HOME/.fabric.
     The service definition carries it; the CLI does not. Add to your shell profile:
       export GB_STATE=\"$STATE\""
fi

# ---------------------------------------------------------------------------
# copy the code
# ---------------------------------------------------------------------------

step "installing code to $LIBDIR"

[ ! -L "$LIBDIR" ] || die "$LIBDIR is a symlink; refusing to write through it"
case "$STATE" in
    "$LIBDIR"|"$LIBDIR"/*) die "--state ($STATE) is inside --prefix's lib dir ($LIBDIR).
  The install directory is wiped and replaced on every run. State must live elsewhere." ;;
esac

mkdir -p "$PREFIX/lib" "$BINDIR"

# ---------------------------------------------------------------------------
# provenance + the regression guard
# ---------------------------------------------------------------------------

# The commit and branch this tree came from, or "" when $SRC is not a git checkout (a tarball
# release). Provenance is best-effort by design: an install from a tarball must still work, it
# simply cannot be guarded, and saying so once is better than refusing to install.
SRC_COMMIT=""
SRC_BRANCH=""
if command -v git >/dev/null 2>&1 && git -C "$SRC" rev-parse --git-dir >/dev/null 2>&1; then
    SRC_COMMIT=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || echo "")
    SRC_BRANCH=$(git -C "$SRC" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")
fi

# Which binaries this run deploys. `--only` narrows it; the default is every binary present,
# which is what a release install is.
DEPLOY_BINS=""
for b in $REQUIRED_BINS $OPTIONAL_BINS; do
    if [ ! -f "$SRC/bin/$b" ]; then continue; fi
    if [ -n "$ONLY_BINS" ]; then
        _wanted=0
        for w in $ONLY_BINS; do [ "$w" = "$b" ] && _wanted=1; done
        [ "$_wanted" = 1 ] || continue
    fi
    DEPLOY_BINS="$DEPLOY_BINS $b"
done
[ -n "$DEPLOY_BINS" ] || die "nothing to install: --only named no binary present in $SRC/bin"

if [ -n "$ONLY_BINS" ]; then
    for w in $ONLY_BINS; do
        case " $REQUIRED_BINS $OPTIONAL_BINS " in
            *" $w "*) ;;
            *) die "--only names an unknown binary: $w
  known: $REQUIRED_BINS $OPTIONAL_BINS" ;;
        esac
    done
fi

# THE GUARD. For every binary about to be replaced, compare the commit recorded when it was
# installed against this tree. If this tree does not CONTAIN that commit, the deploy would undo
# work that is already on the machine — the exact failure that removed the whole TUI from the operator's
# PATH. Refused by name, with the command to inspect what would be lost, unless --force.
#
# `merge-base --is-ancestor` rather than a timestamp or a branch-name comparison: only ancestry
# actually answers "does my tree contain what is installed", and a clock or a name can both be
# right while the code is being thrown away.
REGRESSIONS=""
for b in $DEPLOY_BINS; do
    _stamp="$LIBDIR/$STAMP_DIR/$b"
    [ -f "$_stamp" ] || continue
    _old_commit=$(sed -n 's/^commit=//p' "$_stamp" 2>/dev/null | head -1)
    _old_branch=$(sed -n 's/^branch=//p' "$_stamp" 2>/dev/null | head -1)
    [ -n "$_old_commit" ] || continue
    [ -n "$SRC_COMMIT" ] || continue                       # unguardable tarball install
    [ "$_old_commit" = "$SRC_COMMIT" ] && continue         # same tree; a re-install is fine

    # UNKNOWN COMMIT IS NOT "NOT AN ANCESTOR". If the installed commit is absent from this
    # checkout — a branch this clone never fetched — `merge-base --is-ancestor` exits non-zero
    # for "cannot look it up", which is indistinguishable from its "no" unless the object is
    # checked first. Treating that as "no ancestry, therefore fine to overwrite" would be the
    # exact bug this guard exists to prevent, so an unverifiable stamp REFUSES and says the
    # remedy is a fetch, not a rebase.
    if ! git -C "$SRC" cat-file -e "$_old_commit^{commit}" 2>/dev/null; then
        REGRESSIONS="$REGRESSIONS
  $b — installed from ${_old_branch:-?} @ $(echo "$_old_commit" | cut -c1-12), a commit this
       checkout does not have at all. Cannot verify what would be lost: \`git fetch --all\` first"
        continue
    fi
    if git -C "$SRC" merge-base --is-ancestor "$_old_commit" "$SRC_COMMIT" 2>/dev/null; then
        continue                                           # this tree contains it: an advance
    fi

    # SAME BRANCH IS A REWRITE, NOT A CLOBBER. Rebasing your own branch replaces every commit
    # with a new one, so the commit you last installed stops being an ancestor of anything —
    # and the guard, read literally, then blocks you from deploying your own work. That happened
    # within an hour of writing it. The incident this exists to prevent was CROSS-branch: one
    # session's `main` deleting another session's `tui`. A branch rewriting its own history is
    # the person who wrote both commits reorganising them, so it warns and proceeds.
    if [ -n "$_old_branch" ] && [ "$_old_branch" = "$SRC_BRANCH" ]; then
        warn "$b: installed $(echo "$_old_commit" | cut -c1-12) is not in this tree, but both are
       branch '$SRC_BRANCH' — treating as a rebase of your own work, not a clobber."
        continue
    fi

    REGRESSIONS="$REGRESSIONS
  $b — installed from ${_old_branch:-?} @ $(echo "$_old_commit" | cut -c1-12), which this tree ($SRC_BRANCH @ $(echo "$SRC_COMMIT" | cut -c1-12)) does not contain"
done

if [ -n "$REGRESSIONS" ] && [ "$FORCE" = 0 ]; then
    die "refusing to install: this would REGRESS binaries that are already deployed.
$REGRESSIONS

  Two sessions deploy to one prefix, so an install from a branch that does not contain
  what is already here DELETES that work from the PATH, silently. That has happened.

  Do one of these instead:
    * rebase or merge so this tree contains the installed commit, then install again;
    * deploy only your own surface:  sh install/install.sh --only <your binaries>
    * see exactly what would be lost: git -C $SRC log --oneline HEAD..<installed-commit>
    * --force, if you have decided the installed work should go."
elif [ -n "$REGRESSIONS" ]; then
    warn "--force: installing over newer/divergent binaries:$REGRESSIONS"
fi

# Staged swap rather than copying over the top: a copy-over leaves files that were deleted
# upstream (a stale module still importable is a genuinely confusing bug), and a plain
# a plain removal first leaves the machine with nothing at all if the copy then fails.
STAGE="$LIBDIR.new.$$"
OLD="$LIBDIR.old.$$"
rm -rf "$STAGE"
mkdir -p "$STAGE"

# The installed tree mirrors the repo root's LAYOUT exactly — galaxybrain/ beside bin/ —
# so bin/gbd and bin/gb resolve the package the same way installed as they do in a
# checkout, and nothing has to know it was installed.
#
# WITH `--only`, the stage starts as a copy of what is ALREADY INSTALLED and the owned paths are
# overlaid from the checkout. That is what keeps a partial deploy atomic: the alternative —
# rsyncing owned paths into the live directory — would leave the machine half-updated if it
# failed midway, and the whole reason this installer stages and swaps is that it never should.
# Every path this run does not own therefore survives byte-for-byte from the previous install.
PARTIAL=0
if [ -n "$ONLY_BINS" ] && [ -d "$LIBDIR" ]; then PARTIAL=1; fi

if [ "$PARTIAL" = 1 ]; then
    say "     partial deploy:$DEPLOY_BINS (everything else keeps the installed code)"
    # A courtesy note, never a refusal. With `--only fab`, the shared modules stay at whatever
    # the plumbing last deployed, so `fab` can run against shared code it was not tested with.
    # Refusing here would re-serialise the two deploys — `fab` could not ship until the matching
    # plumbing had — which is precisely the coupling `--only` exists to remove. So: say it, and
    # let the operator judge.
    for _o in $REQUIRED_BINS $OPTIONAL_BINS; do
        case " $DEPLOY_BINS " in *" $_o "*) continue ;; esac
        _os="$LIBDIR/$STAMP_DIR/$_o"
        [ -f "$_os" ] || continue
        _oc=$(sed -n 's/^commit=//p' "$_os" 2>/dev/null | head -1)
        [ -n "$_oc" ] && [ "$_oc" != "$SRC_COMMIT" ] || continue
        say "     note: shared code stays at $_o's $(echo "$_oc" | cut -c1-12) (not this tree's $(echo "$SRC_COMMIT" | cut -c1-12))"
        break
    done
    # `.` so dotfiles — the stamp directory above all — come along.
    (cd "$LIBDIR" && tar cf - .) | (cd "$STAGE" && tar xf -)
    for b in $DEPLOY_BINS; do
        for rel in $(owned_paths_for "$b"); do
            if [ "$rel" = "__galaxybrain_except_tui__" ]; then
                # Everything under galaxybrain/ except the TUI, enumerated now rather than
                # listed in a constant, so a module added tomorrow deploys with the binaries
                # that import it instead of being quietly left at an old version.
                mkdir -p "$STAGE/galaxybrain"
                for entry in "$SRC"/galaxybrain/*; do
                    [ -e "$entry" ] || continue
                    _base=$(basename "$entry")
                    [ "$_base" = "tui" ] && continue
                    rm -rf "$STAGE/galaxybrain/$_base"
                    cp -R "$entry" "$STAGE/galaxybrain/$_base"
                done
                continue
            fi
            [ -e "$SRC/$rel" ] || continue
            mkdir -p "$(dirname "$STAGE/$rel")"
            rm -rf "$STAGE/$rel"
            cp -R "$SRC/$rel" "$STAGE/$rel"
        done
    done
else
    cp -R "$SRC/galaxybrain" "$STAGE/galaxybrain"
    cp -R "$SRC/bin" "$STAGE/bin"
fi
# Stamp the monorepo's one VERSION into the package, so the installed gb/gbd/gb-mcp report the
# release they came from rather than galaxybrain/__init__.py's fallback literal. SRC is the
# galaxy-brain/ layer, so the root VERSION is one level up. Every deploy writes it, partial or
# not: it describes the tree the code came from, and an `--only fab` deploy is still that tree.
if [ -f "$SRC/../VERSION" ]; then cp "$SRC/../VERSION" "$STAGE/galaxybrain/VERSION"; fi
# `if` rather than `[ x ] && cmd`: under `set -eu` a failing test as the last command of a
# statement is itself a failure and would abort the install on a missing optional directory.
if [ "$PARTIAL" = 0 ]; then
    if [ -d "$SRC/docs" ]; then cp -R "$SRC/docs" "$STAGE/docs"; fi
    if [ -d "$SRC/install" ]; then cp -R "$SRC/install" "$STAGE/install"; fi
    for f in README.md docs/notes/PLAN.md docs/notes/PROPOSALS-OQ1-3.md docs/notes/OPEN-QUESTIONS.md; do
        if [ -f "$SRC/$f" ]; then cp "$SRC/$f" "$STAGE/$f"; fi
    done
fi

# Stamp what this run deployed, so the next install can tell an advance from a regression. One
# file per binary rather than one for the tree: the whole point is that different binaries can
# legitimately come from different commits.
mkdir -p "$STAGE/$STAMP_DIR"
for b in $DEPLOY_BINS; do
    {
        echo "commit=$SRC_COMMIT"
        echo "branch=$SRC_BRANCH"
        echo "installed_at=$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || echo unknown)"
        echo "source=$SRC"
    } > "$STAGE/$STAMP_DIR/$b"
done

# Never ship bytecode: this Mac compiles 3.14 .pyc files and host-a is 3.8. The magic
# numbers differ so they would be ignored, but shipping dead bytes invites the question.
find "$STAGE" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$STAGE" -name '*.pyc' -type f -exec rm -f {} + 2>/dev/null || true

for b in $REQUIRED_BINS $OPTIONAL_BINS; do
    if [ -f "$STAGE/bin/$b" ]; then chmod 755 "$STAGE/bin/$b"; fi
done

if [ -d "$LIBDIR" ]; then
    mv "$LIBDIR" "$OLD"
    mv "$STAGE" "$LIBDIR"
    rm -rf "$OLD"
    if [ "$PARTIAL" = 1 ]; then
        say "ok   updated $LIBDIR for:$DEPLOY_BINS (other binaries untouched)"
    else
        say "ok   replaced $LIBDIR (stale files from a previous install are gone)"
    fi
else
    mv "$STAGE" "$LIBDIR"
    say "ok   installed $LIBDIR"
fi

# ---------------------------------------------------------------------------
# symlinks
# ---------------------------------------------------------------------------

step "linking entry points into $BINDIR"

link_bin() {
    _name=$1
    _src="$LIBDIR/bin/$_name"
    _dst="$BINDIR/$_name"
    [ -f "$_src" ] || return 0
    if [ -e "$_dst" ] && [ ! -L "$_dst" ]; then
        # A wrapper we generated ourselves (see the fallback below) is ours to replace, and
        # must be, or the second run of this script reports a conflict with itself.
        if grep -q 'generated by install.sh' "$_dst" 2>/dev/null; then
            rm -f "$_dst"
        else
            warn "$_dst exists and is not a symlink — not overwriting it.
     Move it aside and re-run, or call $_src directly."
            return 0
        fi
    fi
    # `ln -sfn` is what makes a second run a no-op instead of an error or a nested link.
    ln -sfn "$_src" "$_dst"
    say "ok   $_dst -> $_src"
}
for b in $REQUIRED_BINS $OPTIONAL_BINS; do link_bin "$b"; done

# The symlink is what CONTRACT §13 asks for, and it works only if the entry points resolve
# their own real path before adding the package's parent to sys.path. If they do not, the
# CLI is a broken link with a confusing error, so probe it once and fall back to a wrapper
# that sets PYTHONPATH. Announced on screen, never silent.
if [ -x "$BINDIR/gb" ]; then
    IMPORT_ERR=$(GB_STATE="$STATE" "$BINDIR/gb" --help 2>&1) || true
    case "$IMPORT_ERR" in
        *"No module named 'galaxybrain'"*|*"No module named galaxybrain"*)
            warn "$BINDIR/gb could not import galaxybrain through the symlink."
            for b in $REQUIRED_BINS $OPTIONAL_BINS; do
                [ -f "$LIBDIR/bin/$b" ] || continue
                # Only replace a link we made. A stranger's file was already left alone
                # above and must stay that way.
                [ -L "$BINDIR/$b" ] || continue
                rm -f "$BINDIR/$b"
                # A three-line exec wrapper, not a copy: the code still lives in one place.
                {
                    printf '#!/bin/sh\n'
                    printf '# generated by install.sh — the symlink could not resolve the package.\n'
                    printf 'PYTHONPATH="%s${PYTHONPATH:+:$PYTHONPATH}"; export PYTHONPATH\n' "$LIBDIR"
                    printf 'exec "%s" "$@"\n' "$LIBDIR/bin/$b"
                } > "$BINDIR/$b"
                chmod 755 "$BINDIR/$b"
                say "ok   $BINDIR/$b is a PYTHONPATH wrapper instead of a symlink"
            done
            say "This is a fallback, not the design. Report it: the entry points should"
            say "resolve their own realpath so a plain symlink works."
            ;;
    esac
fi

# ---------------------------------------------------------------------------
# PATH
# ---------------------------------------------------------------------------

step "PATH"
case ":${PATH}:" in
    *":$BINDIR:"*)
        say "ok   $BINDIR is on PATH" ;;
    *)
        if [ -n "${GALAXY_BRAIN_STACK_INSTALL:-}" ]; then
            say "note $BINDIR is not on PATH yet; the stack installer adds it to your rc file next"
        else
        # $BINDIR, not a hardcoded ~/.local/bin: under --prefix they are different dirs, and
        # advising the reader to add a path we did NOT install to is advice that cannot work.
        warn "$BINDIR is NOT on your PATH. \`gb\` and \`gbd\` will not be found by name.
     Add to your shell profile:  export PATH=\"$BINDIR:\$PATH\"
     (Ubuntu's default ~/.profile adds ~/.local/bin only if it existed at LOGIN time, so
     you may need to log out and back in, or just source the line.)
     The service definition uses absolute paths, so the daemon does not depend on this."
        fi ;;
esac

# ---------------------------------------------------------------------------
# service definition — written, NOT started
# ---------------------------------------------------------------------------

if [ "$DO_SERVICE" -eq 1 ]; then
    step "service definition"
    # Destination computed once, near the top, where the rule that picks it is written
    # down. Nothing here re-derives it from $HOME.
    TPL="$SRC/install/$SERVICE_FILE"
    DEST_DIR="$SERVICE_DIR"
    DEST="$SERVICE_DEST"

    if [ ! -f "$TPL" ]; then
        warn "missing template $TPL — skipping the service definition"
    else
        mkdir -p "$DEST_DIR"
        # Placeholder substitution only. `|` as the sed delimiter because every value is a
        # path; a path containing `|` would break this, and none of ours does.
        sed -e "s|@BINDIR@|$BINDIR|g" \
            -e "s|@LIBDIR@|$LIBDIR|g" \
            -e "s|@STATE@|$STATE|g" \
            -e "s|@HOME@|$HOME|g" \
            -e "s|@PYTHON@|$PYTHON_ABS|g" \
            -e "s|@BIND@|$BIND|g" \
            -e "s|@PORT@|$PORT|g" \
            "$TPL" > "$DEST.new"
        mv "$DEST.new" "$DEST"
        chmod 644 "$DEST"
        say "ok   wrote $DEST  ($SERVICE_WHY)"

        # UPGRADE MIGRATION: earlier releases installed this agent as com.midwinter.fabricd.
        # The new label is written above, so an existing Mac would otherwise be left with
        # TWO daemons on one port. Only for a real (non-sandboxed) darwin install: unload
        # the old label if it is loaded, then remove its plist.
        if [ "$PLATFORM" = darwin ] && [ "$SERVICE_SANDBOXED" -eq 0 ]; then
            LEGACY_LABEL=com.midwinter.fabricd
            LEGACY_PLIST="$SERVICE_DIR/$LEGACY_LABEL.plist"
            if command -v launchctl >/dev/null 2>&1 \
               && launchctl print "gui/$(id -u)/$LEGACY_LABEL" >/dev/null 2>&1; then
                launchctl bootout "gui/$(id -u)/$LEGACY_LABEL" >/dev/null 2>&1 \
                    || warn "could not unload the legacy $LEGACY_LABEL; run: launchctl bootout gui/\$(id -u)/$LEGACY_LABEL"
                say "ok   unloaded the legacy label $LEGACY_LABEL (replaced by org.galaxybrain.fabricd)"
            fi
            if [ -f "$LEGACY_PLIST" ]; then
                rm -f "$LEGACY_PLIST"
                say "ok   removed the legacy $LEGACY_PLIST"
            fi
        fi

        if [ "$SERVICE_SANDBOXED" -eq 1 ]; then
            SERVICE_SUMMARY="written to $DEST — INERT, not in the loader directory"
            cat <<EOF

INERT, on purpose. This is a $SERVICE_WHY, so the unit was written inside the install
instead of $LOADER_DIR. Nothing will load it: not at login, not by
\`systemctl --user enable\`, which looks only in that directory.

That is deliberate. Writing to the loader directory replaces the unit this machine
already has, and a trial install into a throwaway prefix is exactly the run that must
not do that. Read the file; it is the real one, with this install's paths.

To install it for real — this REPLACES $LOADER_DIR/$SERVICE_FILE:
  sh install/install.sh <the same flags> --service-dir $LOADER_DIR
EOF
        elif [ "$PLATFORM" = darwin ]; then
            cat <<EOF

NOT LOADED, on purpose. Load it only after preflight is clean:
  launchctl bootstrap gui/\$(id -u) $DEST
  launchctl print gui/\$(id -u)/org.galaxybrain.fabricd     # state
  launchctl bootout  gui/\$(id -u)/org.galaxybrain.fabricd  # stop and unload
Log: $STATE/fabricd.log
EOF
        else
            cat <<EOF

NOT ENABLED, on purpose. Enable it only after preflight is clean:
  systemctl --user daemon-reload
  systemctl --user enable --now fabricd
  systemctl --user status fabricd
  journalctl --user -u fabricd          # unit-level, e.g. why it refused to start

A systemd --user unit DIES AT LOGOUT unless lingering is on. A runner is not a machine you
stay logged into, so this is not optional — and it is what makes the unit come back after a
REBOOT rather than only after a login (proved end to end 2026-08-31, tests/linux_systemd_check.sh):
  loginctl enable-linger \$(id -un)
  loginctl show-user \$(id -un) --property=Linger    # expect Linger=yes
Log: $STATE/fabricd.log
EOF
        fi
    fi
else
    step "service definition"
    say "skipped (--no-service)"
    # The summary below reported "written, not started" unconditionally, so a --no-service
    # run contradicted its own step two screens earlier — and README reproduced the wrong
    # line as captured output. One variable, set where the branch is actually taken.
    SERVICE_SUMMARY="skipped (--no-service)"
fi

# ---------------------------------------------------------------------------
# preflight — the thing that makes the install honest (CONTRACT §13)
# ---------------------------------------------------------------------------

PREFLIGHT_RC=0
if [ "$DO_PREFLIGHT" -eq 1 ]; then
    step "gb preflight"
    say "Findings below are the install's real state, not a promise. This script does not"
    say "admit peers, write an inventory, create a token or log an agent in, so a NOTE saying"
    say "the token or the agent login is missing is expected right now and is not a failed"
    say "install: it names the step that comes next. A FAIL is a real fault; fix that first."
    say ""
    GB_STATE="$STATE" "$BINDIR/gb" preflight --fresh-install || PREFLIGHT_RC=$?
else
    step "gb preflight"
    say "skipped (--no-preflight). Run it before you start the daemon:  gb preflight"
fi

# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

cat <<EOF

== installed
  code     $LIBDIR
  bin      $BINDIR/gbd, $BINDIR/gb, $BINDIR/fab
  state    $STATE (0700, contents untouched)
  python   $PYTHON_ABS ($PY_VER)
  service  $SERVICE_SUMMARY

== not done for you, on purpose
  identity    \`gb identity\` creates this machine's keypair, fingerprint and bearer
              token. Not run here: you take the fingerprint it prints to your other
              machines yourself, to admit this one there.
  transport   nothing to open. Machines reach each other directly on your LAN; there is
              no tunnel, no rendezvous host and no new public port. From away, reach your
              LAN however you already do (a VPN, for example).

              This install bound $BIND:$PORT.
              $( case "$BIND" in
                 lan) printf '%s' "lan: loopback plus every address inside a CIDR in
              \$STATE/trusted-networks, followed as interfaces change. With no
              trusted-networks entry this service is reachable by NO peer — add your
              LAN's CIDR there for a fleet member." ;;
                 127.0.0.1) printf '%s' "Loopback is the single-machine
              default: this service is NOT reachable by peers. For a fleet member, re-run
              with --bind lan, and add your LAN's CIDR to
              \$STATE/trusted-networks first — the daemon refuses an address the operator
              has not permitted." ;;
                 *) printf '%s' "That is a LAN address, so it must also
              be inside a CIDR listed in \$STATE/trusted-networks or the daemon will
              refuse to start. It is frozen into the unit: a DHCP or dock change leaves the
              daemon serving an address this machine no longer has. --bind lan follows it." ;;
               esac )
  admission   trusting another machine (\`gb admit\`, which writes $STATE/admitted-peers)
              is always your own decision, never automatic.
  credentials $STATE/runner.env holds the third-party tokens a job declares it needs.
              A first job needs none: only the agent logged in on this machine
              (run \`claude\` once).
  conductor   \`gb conductor set --name <conductor> --host <lan-addr>:<port> --token-stdin\`
              writes $STATE/conductor.json — the record that says WHOSE bus this runner
              pulls. Not written here because it carries the conductor's bearer token,
              which you paste yourself, once. Until it exists
              this runner serves health and its own bus and runs nothing; \`gb
              preflight\` says so in one line.
  start       the daemon. It binds its declared LAN address, and its HTTP is gated by
              the shared bearer token. It is not started here: start it once identity
              exists, or it would only fail and restart.

Docs: $LIBDIR/docs/INSTALL.md
EOF

# Install success and preflight findings are different facts. Exit 0 when the install
# worked, even with findings — otherwise every caller reads "preflight found no token"
# as "the copy failed", which is exactly the confusion §13 is trying to remove.
if [ "$PREFLIGHT_RC" -ne 0 ]; then
    say ""
    say "Install completed. Preflight exited $PREFLIGHT_RC — read its lines above; each"
    say "failing one names the human action. The install itself is fine."
fi
exit 0
