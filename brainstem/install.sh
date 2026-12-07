#!/usr/bin/env bash
# Brainstem — terminal-native multi-session cockpit for agent sessions.
# Idempotent: safe to re-run. Backs up everything it touches.
#
# This is the BOOTSTRAP, and it is not `stem-install`. It wires up the machine
# — tmux conf, the hook, the launchd unit, the shell helpers, and a symlink per
# command into ~/.local/bin. `stem-install` is the distribution installer that
# renders charters and the state home, and it is not on PATH until this has run.
set -euo pipefail

TMUX_CONF="$HOME/.tmux.conf"
SETTINGS="$HOME/.claude/settings.json"
FLAG="$HOME/.claude/cc-flag.sh"
# THE FIRST ARGUMENT IS AN RC PATH, SO ANY UNRECOGNISED FLAG BECOMES A FILE
# THIS SCRIPT WRITES AN RC BLOCK INTO.
#
# Measured the hard way on 2026-08-27: `bash install.sh --prose-check delegate`
# — reaching for a hidden flag that belongs to cc-flag.sh, not to this script —
# ran a FULL REAL INSTALL, restarted the daemon, dropped two queued messages
# including a ruling from the operator, and then wrote 7.6KB of shell into a file
# literally named `--prose-check`. `./install.sh --dry-run` would do the same.
#
# It is the stem-send REMAINDER bug in a different program: an argument in the
# wrong position silently becoming DATA instead of being refused. That one cost
# five lost messages; this one cost two and a daemon restart, and the fix is the
# same shape — refuse what is obviously not what it claims to be, and say what
# the caller probably meant.
case "${1:-}" in
  --launchd-check|--skill-check|--hooks-check|--rc-check) ;;   # real entries
  --uninstall) ;;                                              # restores from the ledger
  --systemd-check|--codex-check|--uninstall-check) ;;          # real entries
  --links|--link-check) ;;                                     # symlinks only
  --*)
    echo "install.sh: '$1' is not a flag this script has." >&2
    echo "  Its first argument is the RC FILE to edit — so an unrecognised" >&2
    echo "  flag would be treated as a filename and have an rc block written" >&2
    echo "  into it, after a full install had already run." >&2
    echo "" >&2
    echo "  usage: ./install.sh [~/.bashrc]" >&2
    echo "         ./install.sh --links        symlink bin/* into ~/.local/bin, nothing else" >&2
    echo "         ./install.sh --link-check   report commands an install has left unlinked" >&2
    echo "         ./install.sh --uninstall    restore every file this installer changed, from its ledger" >&2
    echo "  hidden test entries: --launchd-check --skill-check --hooks-check --rc-check --systemd-check --codex-check --uninstall-check" >&2
    echo "" >&2
    echo "  Looking for --prose-check? That belongs to ~/.claude/cc-flag.sh," >&2
    echo "  not to this script." >&2
    exit 2 ;;
esac
RC="${1:-$HOME/.zshrc}"   # pass ~/.bashrc as arg 1 if you use bash
# DO NOT RENAME THESE TO MATCH THE PROJECT. They are the markers already
# written into every installed ~/.zshrc and ~/.tmux.conf on every machine that
# has ever run this. strip_block() finds the old block by matching them
# literally; change them and it finds nothing, appends a second block, and the
# user ends up with two copies of every helper. The project is Brainstem —
# these two strings are an installed-file format, not a name.
MARK_A="# >>> cc-cockpit >>>"
MARK_B="# <<< cc-cockpit <<<"
ts="$(date +%Y%m%d-%H%M%S)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# THE LEDGER. Every file this installer changes outside the repo is recorded in
# $INSTALL_LEDGER as "<path><TAB><backup path, or - when the file did not exist>".
# The FIRST line for a path is the pristine original, and `--uninstall` restores
# that one byte-for-byte; later runs add backups of our own earlier output and are
# not recorded again. The same lines are printed at the end of every install.
INSTALL_LEDGER="${CC_COCKPIT_STATE:-$HOME/.cockpit}/install-ledger.tsv"
RUN_CHANGES=""
ledger() {  # <path> <backup or ->
  local p="$1" b="$2"
  if [ "$b" = "-" ]; then note="   (new file)"; else note="   (backup: $b)"; fi
  RUN_CHANGES="$RUN_CHANGES
  $p$note"
  mkdir -p "$(dirname "$INSTALL_LEDGER")"
  if ! cut -f1 "$INSTALL_LEDGER" 2>/dev/null | grep -qxF "$p"; then
    printf '%s\t%s\n' "$p" "$b" >> "$INSTALL_LEDGER"
  fi
}
backup() {
  if [ -f "$1" ]; then
    cp -p "$1" "$1.bak-$ts" && echo "  backed up $1 -> $1.bak-$ts"
    ledger "$1" "$1.bak-$ts"
  else
    ledger "$1" "-"
  fi
  return 0
}

if [ "${1:-}" = "--uninstall" ]; then
  echo "brainstem uninstall: restoring from $INSTALL_LEDGER"
  if [ -f "$INSTALL_LEDGER" ]; then
    while IFS="$(printf '\t')" read -r p b; do
      [ -n "$p" ] || continue
      if [ "$b" = "-" ]; then
        case "$p" in
          */settings.json) echo "  left $p (it did not exist before the install; review it)" ;;
          *) rm -f "$p" && echo "  removed $p (the install created it)" ;;
        esac
      elif [ -f "$b" ]; then
        cp -p "$b" "$p" && echo "  restored $p from $b"
      else
        echo "  ! $p: backup $b is gone; left as is"
      fi
    done < "$INSTALL_LEDGER"
    rm -f "$INSTALL_LEDGER"
  else
    echo "  no ledger: this install predates it, or was already uninstalled"
  fi
  SD="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  for l in "${BIN_DIR:-$HOME/.local/bin}"/*; do
    [ -L "$l" ] || continue
    case "$(readlink "$l")" in "$SD"/bin/*) rm -f "$l" ;; esac
  done
  echo "  removed the command links into $SD/bin"
  # THE SERVICES (scorecard A6). The systemd --user units and the launchd plists are written by
  # their own installers, not through the ledger, so the loop above never saw them, and an
  # uninstall used to leave stemd.service ENABLED with ExecStart pointing at the link it had just
  # removed: the next login restarted a missing binary every 5 s. Now: disable, remove, reload.
  # Only files this installer wrote (its header line, its label). A RUNNING daemon is still not
  # stopped, as before: stopping drops its queue, so that stays the operator's act.
  SCTL="${STEM_SYSTEMCTL:-systemctl}"
  UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  ours=""
  for u in stemd.service stem-sweep.service stem-sweep.timer; do
    if [ -f "$UNIT_DIR/$u" ] && grep -qxF "# Written by brainstem's install.sh; re-running it rewrites this file." "$UNIT_DIR/$u"; then
      ours="$ours $u"
    elif [ -f "$UNIT_DIR/$u" ]; then
      echo "  left $UNIT_DIR/$u (not written by this installer)"
    fi
  done
  if [ -n "$ours" ]; then
    "$SCTL" --user disable stemd.service stem-sweep.timer >/dev/null 2>&1 || true
    for u in $ours; do rm -f "$UNIT_DIR/$u" && echo "  disabled and removed the systemd --user unit $UNIT_DIR/$u"; done
    "$SCTL" --user daemon-reload >/dev/null 2>&1 || true
    echo "  a running stemd is not stopped; to stop it now: systemctl --user stop stemd.service"
  fi
  for label in org.galaxybrain.stemd org.galaxybrain.stem-sweep; do
    pl="$HOME/Library/LaunchAgents/$label.plist"
    if [ -f "$pl" ] && grep -qF "<string>$label</string>" "$pl"; then
      rm -f "$pl" && echo "  removed the launchd plist $pl (not booted out: a loaded job runs until logout; to stop it now: launchctl bootout gui/$(id -u)/$label)"
    fi
  done
  echo "  not touched: the state home ${CC_COCKPIT_STATE:-$HOME/.cockpit} (your events, plans and asks); a running daemon is not stopped"
  exit 0
fi

# ---- the helper symlinks, as a function ------------------------------------
#
# WHY THIS IS A FUNCTION AND NOT A LOOP IN SECTION 1d ANY MORE. `stem-stop` was
# built, committed and green on 2026-08-27 and was NOT on PATH, because linking
# only ever happened inside a full `./install.sh` and nobody had run one since
# 13:16. Nothing was broken; nothing had drifted; the link loop globs `bin/*`
# and would have picked it up on its next run. THE DEFECT WAS THAT THERE WAS NO
# NEXT RUN AND NOTHING SAID SO — a finished tool reported `command -v` misses
# for half an hour and was read as a missing build.
#
# A full install is not an acceptable way to close that. It restarts the daemon
# (dropping the queue — measured, two lost messages including a ruling from
# the operator) and rewrites ~/.zshrc and ~/.tmux.conf. Nobody is going to run it to
# pick up one new file, which is exactly why nobody did.
#
# So: `--links` does the linking and NOTHING else, and `--link-check` reports
# without touching anything. Same code, one mode flag, because a second
# implementation of "which tools should be linked" is how the checker and the
# installer come to disagree about the answer.
link_helpers() {
  local mode="${1:-install}"            # install | check
  local bin_dir="${BIN_DIR:-$HOME/.local/bin}"
  local cond_bin="$SCRIPT_DIR/bin"
  local linked=0 missing="" present=0
  [ "$mode" = "install" ] && mkdir -p "$bin_dir"
  shopt -s nullglob
  for src in "$cond_bin"/*; do
    [ -f "$src" ] || continue
    case "$(basename "$src")" in _*) continue ;; esac  # internal modules aren't CLIs
    local link="$bin_dir/$(basename "$src")"
    # A LINK POINTING AT THIS REPO'S bin IS THE EVIDENCE AN INSTALL HAPPENED.
    # Counted for both modes so `check` can tell "never installed" (nothing to
    # say) from "installed, and this one was added afterwards" (the finding).
    case "$(readlink "$link" 2>/dev/null)" in "$cond_bin"/*) present=$((present + 1)) ;; esac
    if [ "$mode" = "check" ]; then
      [ -L "$link" ] && [ -e "$link" ] || missing="$missing $(basename "$src")"
      continue
    fi
    chmod +x "$src" 2>/dev/null || true
    if [ -L "$link" ]; then
      rm "$link"
    elif [ -e "$link" ]; then
      mv "$link" "$link.bak-$ts"
      echo "  backed up $link -> $link.bak-$ts"
    fi
    ln -s "$src" "$link"
    echo "  linked $link -> $src"
    linked=$((linked + 1))
  done
  shopt -u nullglob

  if [ "$mode" = "check" ]; then
    # NOT INSTALLED IS NOT A FAILURE, and this is the one judgement the check
    # makes. A clone with an empty ~/.local/bin has nothing to be inconsistent
    # with — failing there would make the check unrunnable in CI and on any
    # machine that reads this repo without installing it. What IS a failure is
    # an install that happened and then fell behind, which is the only state
    # that can hide a finished tool.
    if [ "$present" -eq 0 ]; then
      echo "  - nothing in $bin_dir points into $cond_bin — not installed here, nothing to check"
      return 0
    fi
    if [ -n "$missing" ]; then
      echo "UNLINKED:$missing" >&2
      echo "  $bin_dir has links into this repo, so an install HAS run here —" >&2
      echo "  these tools were added after it and are unreachable by name." >&2
      echo "  fix: ./install.sh --links   (linking only; no daemon restart, no rc edits)" >&2
      return 1
    fi
    echo "  ok   every command in $cond_bin is linked in $bin_dir ($present)"
    return 0
  fi

  if [ "$linked" -eq 0 ]; then
    echo "  - no $cond_bin/* yet — skipping (re-run the installer once they exist)"
  fi
  # A DELETED TOOL LEAVES A LIVE-LOOKING SYMLINK. The loop above only adds, so
  # `cockpit-ring` (deleted in D-1) would keep a dangling link on PATH and
  # `command -v cockpit-ring` would keep answering yes. Only ever removes links
  # that point INTO this repo's bin and no longer resolve — never a real file,
  # never someone else's tool of the same name.
  for link in "$bin_dir"/*; do
    [ -L "$link" ] || continue
    case "$(readlink "$link")" in "$cond_bin"/*) ;; *) continue ;; esac
    [ -e "$link" ] && continue
    rm -f "$link" && echo "  removed stale link $link (its tool is gone)"
  done
  case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *) if [ -n "${GALAXY_BRAIN_STACK_INSTALL:-}" ]; then
         echo "  note: $bin_dir is not on your PATH yet; the stack installer adds it next"
       else
         echo "  ! $bin_dir is not on your PATH; add it so these commands are found by name"
       fi ;;
  esac
  return 0
}

# ---- entries that touch ONLY the symlinks ----------------------------------
if [ "${1:-}" = "--links" ]; then
  echo "linking conductor helpers into ${BIN_DIR:-$HOME/.local/bin}"
  link_helpers install
  exit $?
fi
if [ "${1:-}" = "--link-check" ]; then
  link_helpers check
  exit $?
fi
# AN UNTERMINATED BLOCK USED TO EAT THE REST OF THE FILE. The awk below sets
# skip=1 on the opening marker and clears it on the closing one, so a file with
# an opening marker and no closing one is printed up to that line and then
# discarded — measured 2026-08-25, an .zshrc whose block had lost its footer
# came back holding everything ABOVE the marker and nothing below it, aliases,
# exports and all.
#
# That is not a contrived input. The block is appended with `cat >> "$RC"`, so
# an install interrupted part-way through that heredoc leaves exactly this
# shape: opening marker, some lines, no footer. The NEXT run is then the one
# that deletes the user's file, which makes an interrupted install a delayed
# data loss rather than a no-op. A `.bak-$ts` copy is taken first and is a
# recovery, not a defence — it is only a defence if the user knows to look.
#
# So an asymmetric file is refused, loudly, naming the marker and the file. The
# installer cannot know where the user meant the block to end and must not
# guess: the two honest options are "delete something that might be theirs" and
# "stop and say so", and only one of those is reversible by someone who has not
# read this comment.
#
# THE MODE IS PRESERVED TOO, via `cp -p` before the temp is written. The temp
# used to be created fresh under the caller's umask and then renamed over the
# original, so a `.zshrc` the user had deliberately kept at 600 came back 644.
# Truncating the copy keeps its mode; the rename stays atomic.
strip_block() { # remove an existing marked block from a file, in place
  [ -f "$1" ] || return 0
  _opens=$(grep -c -x -F "$MARK_A" "$1" || true)
  _closes=$(grep -c -x -F "$MARK_B" "$1" || true)
  if [ "$_opens" != "$_closes" ]; then
    echo "  ! $1 has $_opens '$MARK_A' and $_closes '$MARK_B'."
    echo "    Refusing to touch it: removing an unterminated block would delete"
    echo "    everything after the opening marker, which on this file is"
    echo "    $(( $(wc -l < "$1") - $(grep -n -x -F "$MARK_A" "$1" | head -1 | cut -d: -f1) )) lines."
    echo "    Balance the markers by hand (or restore a .bak-* copy) and re-run."
    return 1
  fi
  cp -p "$1" "$1.tmp" || return 1
  awk -v a="$MARK_A" -v b="$MARK_B" '
    $0==a{skip=1} !skip{print} $0==b{skip=0}' "$1" > "$1.tmp" && mv "$1.tmp" "$1"
}

link_skill() {  # <src> <link> <ts>
  _src="$1"; _link="$2"; _ts="$3"
  if [ ! -e "$_src" ]; then
    if [ -e "$_link" ] || [ -L "$_link" ]; then
      echo "  ! no skill at $_src — LEAVING $_link exactly as it is."
      echo "    it may well be the working one: queue-orchestrator was left in"
      echo "    the pre-split repo, and a link into that repo still resolves."
      SKILL_STATUS="left alone: $_link was already there and this distribution has no skill to replace it with."
    else
      echo "  skill queue-orchestrator: not part of this distribution; skipped (nothing needs it)"
      SKILL_STATUS="not linked: queue-orchestrator is not part of this distribution, and nothing needs it."
    fi
    return 0
  fi
  if [ -L "$_link" ]; then
    rm "$_link"
  elif [ -e "$_link" ]; then
    command mv "$_link" "$_link.bak-$_ts"
    echo "  backed up $_link -> $_link.bak-$_ts"
  fi
  ln -s "$_src" "$_link"
  echo "  linked $_link -> $_src"
  SKILL_STATUS="linked into ${_link%/*}."
}

# THE HOOK MERGE, AS A FUNCTION, so the hidden --hooks-check entry below
# runs the code that ships rather than a copy of it written to be tested.
merge_hooks() {  # <settings.json path>
  command -v python3 >/dev/null || {
    echo "  ! python3 needed for JSON merge — install or add hooks manually"
    return 1
  }
  python3 - "$1" <<'PYEOF'
import json, sys, os
p = sys.argv[1]
s = json.load(open(p)) if os.path.exists(p) and os.path.getsize(p) else {}
hooks = s.setdefault("hooks", {})
cmd = lambda c: {"type": "command", "command": c}
want = {
  # one Notification entry, no matcher: cc-flag.sh classifies from notification_type
  # (and event-only types like agent_completed still reach the event bus)
  "UserPromptSubmit": [{"hooks": [cmd("~/.claude/cc-flag.sh working")]}],
  "Notification":     [{"hooks": [cmd("~/.claude/cc-flag.sh notify")]}],
  "Stop":             [{"hooks": [cmd("~/.claude/cc-flag.sh done")]}],
  "SessionStart":     [{"hooks": [cmd("~/.claude/cc-flag.sh clear")]}],
  # THE ONE MOMENT DELEGATION IS OBSERVABLE. "Are sessions delegating rather
  # than building" had no source at all: the pane logs are 140MB of raw ANSI
  # that returns 1 subagent per session whatever happened, and the bus carried
  # nothing structured — 206 greps for `subagent` are all the WORD inside a
  # session's own prose, never an event.
  #
  # It has to be written WHEN THE DISPATCH HAPPENS. Nothing is recoverable
  # afterwards, which is what the pane-log attempt proved rather than assumed.
  # The pipe already exists: 234 events a day already arrive with source:hook.
  # This is the matcher that was missing from it.
  # MATCHES BOTH NAMES, AND THAT IS A MEASUREMENT RATHER THAN CAUTION. I wrote
  # `Task` from memory. The hooks already installed on this machine match
  # `Agent` — PreToolUse and PostToolUse both — and the bus carries the phrase
  # "Agent tool". So a `Task`-only matcher would never have fired, producing
  # ZERO delegate events, which reads identically to "no delegation is
  # happening": the dead-gate shape inside the very metric built to answer that
  # question. Alternation is proven to work here; `Bash|PowerShell` is in use.
  #
  # Both are matched rather than picking the one I now believe, because being
  # wrong in this direction costs one redundant matcher and being wrong in the
  # other costs the entire dataset, silently.
  "PreToolUse":       [{"matcher": "Task|Agent",
                        "hooks": [cmd("~/.claude/cc-flag.sh delegate")]}],
}
def strip_flag(entries):
    """Drop every cc-flag.sh hook (incl. the old matcher-based Notification pair),
    keeping everyone else's hooks and entries untouched. Idempotent."""
    out = []
    for e in entries:
        hs = e.get("hooks")
        if not hs:                                   # not ours — leave it alone
            out.append(e); continue
        keep = [h for h in hs if "cc-flag.sh" not in str(h.get("command", ""))]
        if len(keep) == len(hs):
            out.append(e)                            # nothing of ours in here
        elif keep:
            e = dict(e); e["hooks"] = keep; out.append(e)   # mixed entry: prune ours
    return out
removed = 0
for ev, entries in want.items():
    cur = strip_flag(hooks.get(ev, []))              # drop our old ones
    removed += len(hooks.get(ev, [])) - len(cur)
    hooks[ev] = cur + entries                        # keep everyone else's
# ATOMIC, because the alternative truncates the file this whole harness runs
# on. `json.dump(s, open(p, "w"))` empties settings.json at open and fills it
# afterwards; a crash, a full disk or a Ctrl-C in between leaves Claude Code
# with an unparseable config, and the user finds out at the next launch. There
# is a backup beside it, which is a recovery and not a guarantee. The same
# shape — io.open(path, "w") on live state — is what truncated the event bus
# on 2026-08-25, so it is not a hypothetical failure mode here either.
tmp = p + ".tmp-install"
with open(tmp, "w") as f:
    json.dump(s, f, indent=2)
    f.write("\n")
    f.flush()
    os.fsync(f.fileno())
os.replace(tmp, p)
print("  merged: " + ", ".join(want) + (" (removed %d stale cc-flag entr%s)"
      % (removed, "y" if removed == 1 else "ies") if removed else ""))
PYEOF
}
# THE PLACEHOLDER SUBSTITUTION, WITH THE SAME CARE strip_block TAKES. This was
# a one-liner — `tmp="$(mktemp)"; sed ... > "$tmp" && mv "$tmp" "$RC"` — and it
# had both of the properties that were just fixed one function up, in the
# smaller direction:
#
#   * MODE. mktemp creates 0600 and the rename carries that onto the rc, so
#     every rc came out 600 whatever it was before. Measured: 644 -> 600,
#     755 -> 600. It NARROWS rather than widens, so this is a silent change to
#     an attribute the user chose and not a hole — but the function above now
#     goes out of its way to preserve exactly this, and two writers to the same
#     file disagreeing about whether mode is worth keeping is how one of them
#     ends up wrong later.
#   * THE TEMP LIVED IN $TMPDIR. On this machine that is /var/folders/... while
#     $HOME is /Users/..., so the rename is only atomic if they happen to share
#     a volume. Beside the target it always is.
subst_repo_path() {  # <file> <repo path>
  [ -f "$1" ] || return 0
  cp -p "$1" "$1.tmp" || return 1
  sed "s|__CC_COCKPIT_REPO__|$2|g" "$1" > "$1.tmp" && mv "$1.tmp" "$1"
}

# ---- launchd: reinstall a user agent, loudly -------------------------------
# THIS SECTION EXISTS BECAUSE IT ONCE TOOK THE DAEMON DOWN AND SAID NOTHING.
# On 2026-08-17 ~03:50 a routine `./install.sh` booted out com.<old-name>.cockpitd,
# failed to put it back, printed one advisory line, and exited 0. `launchctl
# kickstart` afterwards answered "Could not find service"; the plist linted
# clean and a hand-typed `launchctl bootstrap` worked immediately. Three
# separate defects in the old six lines, each measured against real launchctl
# on this machine rather than guessed at — see `./install.sh --launchd-check`,
# which re-runs the measurements against a throwaway label:
#
#  1. BOOTOUT IS ASYNCHRONOUS AND WAS NEVER WAITED ON. `launchctl bootout`
#     returns 0 in ~20ms whether or not the job's process tree has actually
#     gone — measured at 0.02s against a job that ignores SIGTERM. The old code
#     then rewrote the plist and bootstrapped the same label immediately. If
#     the label is still in the domain at that instant, bootstrap answers
#     `Bootstrap failed: 5: Input/output error`, the teardown then completes,
#     and the service is left ABSENT. cockpitd is the worst case for this by
#     construction: `caffeinate -s` wrapping a Python server that holds port
#     7431 and a tmux server, KeepAlive true. So: bootout, then poll the domain
#     until the label is genuinely gone, and only then bootstrap.
#
#  2. THE FAILURE WAS SWALLOWED TWICE OVER. `2>/dev/null` on the bootstrap threw
#     away launchd's message — the only diagnostic there is — and the else
#     branch merely echoed a suggestion and fell through to a 0 exit. A daemon
#     that is down while the installer says "installed" is the exact disease
#     this repo keeps catching elsewhere. Now: stderr is captured and printed,
#     the label is re-checked against the domain afterwards (bootstrap's own
#     exit code is not enough — a plist can load under a different Label), and
#     any label we could not put back is remembered and made fatal at the end.
#
#  3. `set -e` KILLED THE SCRIPT BETWEEN THE TWO CALLS. The old guard read
#     `[ -f "$PLIST" ] && launchctl bootout ... 2>/dev/null`. The last command
#     of an and-list is NOT exempt from errexit, and bootout exits 3 when the
#     label is not loaded — so a machine with the plist on disk and the service
#     not running aborted install.sh at that line with exit 3, before the plist
#     was regenerated, before the bootstrap, and before every section after it
#     (the sweep timer, ~/.tmux.conf, the shell rc block). That state is
#     self-perpetuating: defect 1 or 2 leaves exactly the plist-present,
#     service-absent condition that makes every later run abort. Guarding on
#     the DOMAIN rather than on the file, and tolerating every bootout rc,
#     closes it.
#
# Idempotency is the property that matters — every merge re-runs this — so the
# sequence is unconditional: always reinstall the plist, always cycle the job.
# The plist is a template but the program behind it is a symlink into the repo,
# so an unchanged plist is no evidence that the running code is current.
LAUNCHD_FAILED=""   # space-separated labels booted out and not put back

# STEM_LAUNCHCTL lets a scratch run substitute a recording stub (tools/check_macos_rows.sh), so a Mac
# measurement loads nothing into the real gui/<uid> domain; the STEM_SYSTEMCTL pattern. Not a user knob.
LAUNCHCTL="${STEM_LAUNCHCTL:-launchctl}"
launchd_loaded() { "$LAUNCHCTL" print "gui/$(id -u)/$1" >/dev/null 2>&1; }

# Poll until <label> has really left the domain. 0 = gone, 1 = still there
# after <deciseconds> (default 10s). Never fails the caller by itself.
launchd_wait_gone() {
  local label="$1" limit="${2:-100}" i=0
  while launchd_loaded "$label"; do
    i=$((i + 1))
    [ "$i" -ge "$limit" ] && return 1
    sleep 0.1
  done
  return 0
}

# launchd_retire <old label> <old plist> — the upgrade migration. An earlier
# release installed its agents under another label; the new label is written on
# install, so an existing Mac would otherwise end with TWO daemons (both on the
# same port, one failing forever). This unloads the old label if it is loaded and
# removes its plist. Absent = nothing to do, 0. Still loaded after bootout = 1
# (reported; the old plist is left so the operator can see what is running).
launchd_retire() {
  local old="$1" plist="$2" dom="gui/$(id -u)"
  if launchd_loaded "$old"; then
    "$LAUNCHCTL" bootout "$dom/$old" >/dev/null 2>&1 || true
    if ! launchd_wait_gone "$old"; then
      echo "  ! $old: legacy label still in $dom 10s after bootout; leaving $plist"
      LAUNCHD_FAILED="$LAUNCHD_FAILED $old"
      return 1
    fi
    echo "  retired the legacy label $old (replaced by its org.galaxybrain.* successor)"
  fi
  if [ -f "$plist" ]; then
    rm -f "$plist"
    echo "  removed the legacy plist $plist"
  fi
  return 0
}

# launchd_install <label> <src plist> <dst plist> — render, cycle, verify.
# 0 = the label is in the domain when this returns. 1 = it is not, the reason
# has been printed, and the label is on $LAUNCHD_FAILED for the final exit.
launchd_install() {
  local label="$1" src="$2" dst="$3" dom="gui/$(id -u)" out rc attempt
  mkdir -p "$(dirname "$dst")"

  # Render to a temp file and lint BEFORE overwriting a working plist: a
  # half-written or malformed one is another way to end up with no service.
  sed -e "s|__HOME__|$HOME|g" \
      -e "s|__BIN__|$BIN_DIR|g" \
      -e "s|__STATE__|$COCKPIT_STATE|g" \
      "$src" > "$dst.new"
  if command -v plutil >/dev/null 2>&1; then
    if ! out=$(plutil -lint "$dst.new" 2>&1); then
      rm -f "$dst.new"
      echo "  ! $label: rendered plist is malformed, refusing to install it"
      echo "    $out"
      LAUNCHD_FAILED="$LAUNCHD_FAILED $label"
      return 1
    fi
  fi

  # Guard on the domain, not on the file, and swallow the rc rather than the
  # message: "not loaded" is a normal starting state, not an error.
  if launchd_loaded "$label"; then
    "$LAUNCHCTL" bootout "$dom/$label" >/dev/null 2>&1 || true
    if ! launchd_wait_gone "$label"; then
      echo "  ! $label: still in $dom 10s after bootout — not overwriting its plist"
      rm -f "$dst.new"
      LAUNCHD_FAILED="$LAUNCHD_FAILED $label"
      return 1
    fi
  fi

  mv "$dst.new" "$dst"

  # Retry: the domain can still be settling even after the label has gone.
  rc=1
  for attempt in 1 2 3 4 5 6; do
    if out=$("$LAUNCHCTL" bootstrap "$dom" "$dst" 2>&1); then rc=0; break; fi
    rc=$?
    sleep 0.5
  done

  # bootstrap's exit code is a claim; the domain is the measurement. A plist
  # can load under a Label other than the one we asked about, and did.
  if launchd_loaded "$label"; then
    return 0
  fi

  if [ "$rc" -eq 0 ]; then
    echo "  ! $label: launchctl bootstrap succeeded but $label is NOT in $dom"
    echo "    (the plist loaded under some other Label — check its <key>Label</key>)"
  else
    echo "  ! $label: booted out and could NOT be re-bootstrapped (rc=$rc)"
  fi
  if [ -n "$out" ]; then echo "    launchctl said: $out"; fi
  echo "    plist: $dst"
  echo "    by hand: launchctl bootstrap $dom $dst"
  LAUNCHD_FAILED="$LAUNCHD_FAILED $label"
  return 1
}

# ---- systemd --user units (Linux) -------------------------------------------
# THE LINUX COUNTERPART OF THE TWO PLISTS ABOVE. On Linux this used to print
# "run the daemon yourself", so a stranger's fleet console went dark the first
# time they closed the terminal that started it. With a reachable user manager
# (`systemctl --user` answers) install writes three user units and enables
# them; without one it says so and prints the manual commands, exactly as before.
#
# The shape follows the unit stemd runs under on the reference Linux host:
# restart after a crash, and a memory cap so a runaway daemon is throttled and
# then killed rather than taking the machine with it (MemoryHigh throttles and
# reclaims, MemoryMax is the hard stop, MemorySwapMax keeps it from hiding in
# swap). Restart=on-failure, not always: `systemctl --user stop stemd` means
# stop. The sweep is a oneshot on a 5-minute timer, the
# StartInterval=300 of its plist. Nothing secret goes in a unit: only paths.
#
# STEM_SYSTEMCTL lets the check entry below substitute a recording stub, so
# the test never enables anything; it is not a user-facing knob.
SYSTEMCTL="${STEM_SYSTEMCTL:-systemctl}"
systemd_unit_dir() { echo "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"; }
systemd_user_ok() {
  [ "$(uname -s)" = "Linux" ] || return 1
  command -v "$SYSTEMCTL" >/dev/null 2>&1 || return 1
  "$SYSTEMCTL" --user show-environment >/dev/null 2>&1
}
# write <file> from stdin only when its content changed; prints what it did
systemd_put() {
  local dst="$1" tmp
  tmp="$(mktemp "$dst.tmp-install.XXXXXX")" || return 1
  cat > "$tmp" || { rm -f "$tmp"; return 1; }
  if [ -f "$dst" ] && cmp -s "$tmp" "$dst"; then
    rm -f "$tmp"; echo "  unchanged $dst"; return 0
  fi
  [ -f "$dst" ] && backup "$dst"
  chmod 644 "$tmp" && mv -f "$tmp" "$dst" && echo "  wrote $dst"
}
systemd_write_units() {  # <unit dir> <bin dir> <state dir>
  local dir="$1" bin="$2" state="$3"
  mkdir -p "$dir" || return 1
  systemd_put "$dir/stemd.service" <<UNIT || return 1
# Written by brainstem's install.sh; re-running it rewrites this file.
[Unit]
Description=Brainstem stemd (fleet daemon, http://127.0.0.1:7431)
After=default.target

[Service]
Type=simple
ExecStart=$bin/stemd
Environment="PATH=$bin:/usr/local/bin:/usr/bin:/bin" "CC_COCKPIT_STATE=$state"
Restart=on-failure
RestartSec=5s
MemoryHigh=768M
MemoryMax=1G
MemorySwapMax=256M
StandardOutput=append:$state/cockpitd.log
StandardError=append:$state/cockpitd.log

[Install]
WantedBy=default.target
UNIT
  systemd_put "$dir/stem-sweep.service" <<UNIT || return 1
# Written by brainstem's install.sh; re-running it rewrites this file.
[Unit]
Description=Brainstem stem-sweep (finds dead, stalled and never-started sessions)

[Service]
Type=oneshot
ExecStart=$bin/stem-sweep
Environment="PATH=$bin:/usr/local/bin:/usr/bin:/bin" "CC_COCKPIT_STATE=$state"
StandardOutput=append:$state/sweep.log
StandardError=append:$state/sweep.log
UNIT
  systemd_put "$dir/stem-sweep.timer" <<UNIT || return 1
# Written by brainstem's install.sh; re-running it rewrites this file.
[Unit]
Description=Run stem-sweep every 5 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
}
systemd_user_install() {  # <bin dir> <state dir>; failures go on LAUNCHD_FAILED
  local dir; dir="$(systemd_unit_dir)"
  echo "installing systemd --user units in $dir"
  systemd_write_units "$dir" "$1" "$2" || {
    echo "  ! could not write the units"; LAUNCHD_FAILED="$LAUNCHD_FAILED stemd.service"; return 1; }
  "$SYSTEMCTL" --user daemon-reload || true
  if "$SYSTEMCTL" --user enable stemd.service stem-sweep.timer >/dev/null 2>&1 \
     && "$SYSTEMCTL" --user restart stemd.service \
     && "$SYSTEMCTL" --user start stem-sweep.timer; then
    echo "  enabled stemd.service and stem-sweep.timer (logs: $2/cockpitd.log, $2/sweep.log)"
    echo "  status: systemctl --user status stemd   stop: systemctl --user stop stemd"
    echo "  to keep them running while logged out: loginctl enable-linger \"\$USER\""
    return 0
  fi
  echo "  ! systemctl --user could not enable/start stemd.service — check: systemctl --user status stemd"
  LAUNCHD_FAILED="$LAUNCHD_FAILED stemd.service"
  return 1
}

# ---- hidden test entry: --systemd-check -------------------------------------
# Writes the units into a TEMP XDG_CONFIG_HOME and runs systemd_user_install
# against a stub systemctl that records its arguments. It never calls the real
# systemctl, never reads ~/.config, and enables nothing, on any OS.
if [ "${1:-}" = "--systemd-check" ]; then
  sd_fail=0
  sd_ok()  { echo "  ok   $1"; }
  sd_bad() { echo "  FAIL $1"; sd_fail=1; }
  SD_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cc-systemd-check.XXXXXX")"
  XDG_CONFIG_HOME="$SD_DIR/cfg"; export XDG_CONFIG_HOME
  printf '#!/bin/sh\necho "$*" >> "%s/calls"\n' "$SD_DIR" > "$SD_DIR/systemctl"
  chmod +x "$SD_DIR/systemctl"
  SYSTEMCTL="$SD_DIR/systemctl"; LAUNCHD_FAILED=""
  U="$SD_DIR/cfg/systemd/user"
  systemd_user_install /opt/x/bin /var/x/state >/dev/null 2>&1
  [ -z "$LAUNCHD_FAILED" ] && sd_ok "install reports success" || sd_bad "install failed: $LAUNCHD_FAILED"
  for f in stemd.service stem-sweep.service stem-sweep.timer; do
    [ -f "$U/$f" ] && sd_ok "wrote $f under XDG_CONFIG_HOME" || sd_bad "missing $f"
  done
  grep -qx 'ExecStart=/opt/x/bin/stemd' "$U/stemd.service" \
    && grep -qx 'Restart=on-failure' "$U/stemd.service" \
    && grep -qx 'MemoryMax=1G' "$U/stemd.service" \
    && grep -q 'CC_COCKPIT_STATE=/var/x/state' "$U/stemd.service" \
    && grep -qx 'WantedBy=default.target' "$U/stemd.service" \
    && sd_ok "stemd.service: ExecStart, Restart=on-failure, MemoryMax, state, WantedBy" \
    || sd_bad "stemd.service content"
  grep -qx 'OnUnitActiveSec=5min' "$U/stem-sweep.timer" && grep -qx 'Type=oneshot' "$U/stem-sweep.service" \
    && sd_ok "sweep: oneshot on a 5-minute timer" || sd_bad "sweep units content"
  grep -qx -- '--user enable stemd.service stem-sweep.timer' "$SD_DIR/calls" \
    && sd_ok "enables stemd.service + stem-sweep.timer (through the stub)" || sd_bad "calls: $(tr '\n' ';' < "$SD_DIR/calls")"
  if grep -qiE 'token|secret|password' "$U"/*; then sd_bad "a unit mentions a secret"; else sd_ok "no secret in any unit"; fi
  out="$(systemd_write_units "$U" /opt/x/bin /var/x/state 2>&1)"
  [ "$(printf '%s\n' "$out" | grep -c unchanged)" -eq 3 ] && [ -z "$(ls "$U" | grep -v -E '^stem(d\.service|-sweep\.(service|timer))$')" ] \
    && sd_ok "re-run: 3 unchanged, no backup or temp debris" || sd_bad "re-run not idempotent: $out / $(ls "$U")"
  systemd_write_units "$U" /opt/y/bin /var/x/state >/dev/null 2>&1
  grep -qx 'ExecStart=/opt/y/bin/stemd' "$U/stemd.service" && ls "$U" | grep -q '^stemd.service.bak-' \
    && sd_ok "a changed unit is rewritten and the old one backed up" || sd_bad "changed unit not rewritten/backed up"
  rm -rf "$SD_DIR"
  if [ "$sd_fail" -eq 0 ]; then echo "systemd check: pass"; else echo "systemd check: FAIL"; fi
  exit "$sd_fail"
fi

# ---- hidden test entry: --uninstall-check ------------------------------------
# Runs `install.sh --uninstall` in a temp HOME / XDG_CONFIG_HOME / state against the recording stub
# systemctl, with the three units this installer writes and the two launchd plists in place, plus a
# FOREIGN unit in a second run. Never calls the real systemctl or launchctl, never reads ~/.config.
if [ "${1:-}" = "--uninstall-check" ]; then
  uc_fail=0
  uc_ok()  { echo "  ok   $1"; }
  uc_bad() { echo "  FAIL $1"; uc_fail=1; }
  UC="$(mktemp -d "${TMPDIR:-/tmp}/cc-uninstall-check.XXXXXX")"
  printf '#!/bin/sh\necho "$*" >> "%s/calls"\n' "$UC" > "$UC/systemctl"; chmod +x "$UC/systemctl"
  U="$UC/cfg/systemd/user"; LA="$UC/home/Library/LaunchAgents"
  mkdir -p "$U" "$LA" "$UC/state" "$UC/home/.local/bin"
  systemd_write_units "$U" /opt/x/bin /var/x/state >/dev/null 2>&1
  for label in org.galaxybrain.stemd org.galaxybrain.stem-sweep; do
    printf '<plist><dict><key>Label</key><string>%s</string></dict></plist>\n' "$label" > "$LA/$label.plist"
  done
  uc_run() { env HOME="$UC/home" XDG_CONFIG_HOME="$UC/cfg" CC_COCKPIT_STATE="$UC/state" \
               STEM_SYSTEMCTL="$UC/systemctl" bash "$SCRIPT_DIR/install.sh" --uninstall > "$UC/out" 2>&1; }
  uc_run
  [ "$(ls "$U" | wc -l)" -eq 0 ] && uc_ok "the 3 units are removed" || uc_bad "units left: $(ls "$U")"
  grep -qx -- '--user disable stemd.service stem-sweep.timer' "$UC/calls" 2>/dev/null \
    && uc_ok "disabled through the stub" || uc_bad "no disable call: $(cat "$UC/calls" 2>/dev/null)"
  grep -qx -- '--user daemon-reload' "$UC/calls" 2>/dev/null && uc_ok "daemon-reload after removing" \
    || uc_bad "no daemon-reload"
  grep -qE -- '(^| )(stop|kill)( |$)' "$UC/calls" 2>/dev/null && uc_bad "a running daemon was stopped" \
    || uc_ok "nothing stopped (no stop/kill call)"
  [ -z "$(ls "$LA")" ] && uc_ok "the 2 launchd plists are removed" || uc_bad "plists left: $(ls "$LA")"
  grep -q "launchctl bootout" "$UC/out" && uc_ok "says how to stop a loaded launchd job" \
    || uc_bad "no bootout hint"
  # a unit this installer did not write is left, and then nothing is disabled
  : > "$UC/calls"; printf '[Service]\nExecStart=/usr/bin/true\n' > "$U/stemd.service"
  uc_run
  [ -f "$U/stemd.service" ] && grep -q "not written by this installer" "$UC/out" \
    && uc_ok "a foreign stemd.service is left, and said so" || uc_bad "a foreign unit was removed"
  [ ! -s "$UC/calls" ] && uc_ok "no systemctl call when none of the units is ours" \
    || uc_bad "calls for a foreign unit: $(cat "$UC/calls")"
  rm -rf "$UC"
  if [ "$uc_fail" -eq 0 ]; then echo "uninstall check: pass"; else echo "uninstall check: FAIL"; fi
  exit "$uc_fail"
fi

# ---- Codex hooks ------------------------------------------------------------
# install.sh wired Claude Code's hooks and nothing for Codex, though
# bin/stem-codex-hook exists (G1 gap 2). When `codex` is on PATH, this runs the
# hook's own installer, so there is one implementation of "what Codex needs":
# `stem-codex-hook --install` merges SessionStart/UserPromptSubmit/Stop/
# SessionEnd groups into ~/.codex/hooks.json, adds a root `notify` to
# ~/.codex/config.toml only when none is set (never replaces one), prunes only
# its own obsolete groups, and backs up each file it changes. Idempotent: a
# re-run that changes nothing writes nothing and leaves no new backup.
wire_codex() {  # <stem-codex-hook command>
  if ! command -v codex >/dev/null 2>&1; then
    echo "codex not on PATH — skipping Codex hooks (re-run install.sh after installing it)"
    return 0
  fi
  echo "wiring Codex hooks into $HOME/.codex"
  python3 "$1" --install --command "$1" | sed 's/^/  /'
  return "${PIPESTATUS[0]}"
}

# ---- hidden test entry: --codex-check ---------------------------------------
# Runs wire_codex with HOME pointed at a temp dir and a stub `codex` on PATH.
# It never reads or writes the real ~/.codex.
if [ "${1:-}" = "--codex-check" ]; then
  cx_fail=0
  cx_ok()  { echo "  ok   $1"; }
  cx_bad() { echo "  FAIL $1"; cx_fail=1; }
  CX_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cc-codex-check.XXXXXX")"
  CX_HOOK="$SCRIPT_DIR/bin/stem-codex-hook"
  mkdir -p "$CX_DIR/home/.codex" "$CX_DIR/nocodex" "$CX_DIR/withcodex"
  printf '#!/bin/sh\nexit 0\n' > "$CX_DIR/withcodex/codex"; chmod +x "$CX_DIR/withcodex/codex"
  CX_PATH_BASE="$(dirname "$(command -v python3)"):/usr/bin:/bin"
  # 1. no codex on PATH: nothing written
  if PATH="$CX_PATH_BASE" command -v codex >/dev/null 2>&1; then
    cx_ok "(skipped the no-codex case: a real codex sits beside python3)"
  else
    (HOME="$CX_DIR/home" PATH="$CX_DIR/nocodex:$CX_PATH_BASE" wire_codex "$CX_HOOK") >/dev/null 2>&1
    [ -z "$(ls -A "$CX_DIR/home/.codex")" ] && cx_ok "no codex on PATH: ~/.codex untouched" \
      || cx_bad "wrote without codex: $(ls -A "$CX_DIR/home/.codex")"
  fi
  # 2. codex present, the user already has a hook and a config
  printf '{"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "keep-me"}]}]}}\n' \
    > "$CX_DIR/home/.codex/hooks.json"
  printf 'model = "x"\n\n[features]\nhooks = true\n' > "$CX_DIR/home/.codex/config.toml"
  (HOME="$CX_DIR/home" PATH="$CX_DIR/withcodex:$CX_PATH_BASE" wire_codex "$CX_HOOK") >/dev/null 2>&1 \
    && cx_ok "wire_codex exits 0" || cx_bad "wire_codex failed"
  if python3 - "$CX_DIR/home/.codex/hooks.json" "$CX_HOOK" <<'PYEOF'
import json, sys
h = json.load(open(sys.argv[1]))["hooks"]
cmd = lambda ev: [x.get("command") for g in h.get(ev, []) for x in g.get("hooks", [])]
assert all(cmd(ev) == [sys.argv[2]] for ev in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd")), h
assert cmd("PreToolUse") == ["keep-me"], h
PYEOF
  then cx_ok "hooks.json: 4 lifecycle hooks added, the user's own hook kept"
  else cx_bad "hooks.json content"; fi
  grep -q "^notify = \[\"$CX_HOOK\", \"--notify\"\]" "$CX_DIR/home/.codex/config.toml" \
    && grep -q '^\[features\]' "$CX_DIR/home/.codex/config.toml" \
    && cx_ok "config.toml: root notify added, the rest kept" || cx_bad "config.toml content"
  [ "$(ls "$CX_DIR/home/.codex" | grep -c '\.bak-')" -eq 2 ] \
    && cx_ok "both user files backed up" || cx_bad "backups: $(ls "$CX_DIR/home/.codex")"
  # 3. re-run: no change, no new backup
  cx_before="$(cd "$CX_DIR/home/.codex" && cat hooks.json config.toml | cksum)"
  (HOME="$CX_DIR/home" PATH="$CX_DIR/withcodex:$CX_PATH_BASE" wire_codex "$CX_HOOK") >/dev/null 2>&1
  [ "$(cd "$CX_DIR/home/.codex" && cat hooks.json config.toml | cksum)" = "$cx_before" ] \
    && [ "$(ls "$CX_DIR/home/.codex" | grep -c '\.bak-')" -eq 2 ] \
    && cx_ok "re-run is a no-op: same files, no new backup" || cx_bad "re-run changed something: $(ls "$CX_DIR/home/.codex")"
  # 4. a notify the user already set is never replaced
  printf 'notify = ["their-notifier"]\n' > "$CX_DIR/home/.codex/config.toml"
  (HOME="$CX_DIR/home" PATH="$CX_DIR/withcodex:$CX_PATH_BASE" wire_codex "$CX_HOOK") >/dev/null 2>&1
  [ "$(cat "$CX_DIR/home/.codex/config.toml")" = 'notify = ["their-notifier"]' ] \
    && cx_ok "an existing notify is left alone" || cx_bad "notify was replaced"
  rm -rf "$CX_DIR"
  if [ "$cx_fail" -eq 0 ]; then echo "codex check: pass"; else echo "codex check: FAIL"; fi
  exit "$cx_fail"
fi

# ---- hidden test entry: --launchd-check ------------------------------------
# Exercises launchd_install end to end against a THROWAWAY label in a temp
# dir. It never names, reads, or touches a com.<old-name>.* service, and it boots
# out everything it created before it returns — the last thing it prints is
# whether the domain is clean again. Run it before trusting a change here.
if [ "${1:-}" = "--launchd-check" ]; then
  BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"; COCKPIT_STATE="${COCKPIT_STATE:-$HOME/.cockpit}"
  LK_LABEL="com.test.cc-cockpit-launchd-check"
  LK_ALT="com.test.cc-cockpit-launchd-check-alt"
  LK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cc-launchd-check.XXXXXX")"
  LK_DOM="gui/$(id -u)"
  lk_fail=0
  lk_ok()  { echo "  ok   $1"; }
  lk_bad() { echo "  FAIL $1"; lk_fail=1; }

  lk_plist() {  # <file> <label> — a job that outlives a SIGTERM, like the daemon
    cat > "$1" <<LKEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$2</string>
  <key>ProgramArguments</key><array>
    <string>/bin/sh</string><string>-c</string>
    <string>trap '' TERM; while :; do sleep 5; done</string>
  </array>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
</dict></plist>
LKEOF
  }

  echo "launchd check (throwaway label $LK_LABEL, nothing live is touched)"

  # 1. the errexit shape that aborted install.sh between bootout and bootstrap.
  #    Asserted directly, with no service involved: the old guard, with the same
  #    flags, against a label that is definitely not loaded. It has to run as a
  #    separate bash PROCESS — bash ignores `set -e` inside a subshell that is
  #    itself an `if` condition, which would make this pass for the wrong reason.
  touch "$LK_DIR/present.plist"
  cat > "$LK_DIR/errexit-probe.sh" <<LKEOF
set -euo pipefail
[ -f "$LK_DIR/present.plist" ] && launchctl bootout "$LK_DOM/com.test.cc-cockpit-absent" 2>/dev/null
echo reached-the-bootstrap
LKEOF
  lk_out=$(bash "$LK_DIR/errexit-probe.sh" 2>/dev/null || true)
  if [ "$lk_out" = "reached-the-bootstrap" ]; then
    lk_bad "errexit: guarded bootout of an absent label no longer aborts — has bash changed?"
  else
    lk_ok "errexit: '[ -f plist ] && launchctl bootout' DOES abort set -e (the old bug)"
  fi
  if launchd_wait_gone com.test.cc-cockpit-absent 5; then
    lk_ok "errexit: launchd_wait_gone on an absent label returns cleanly instead"
  else
    lk_bad "errexit: launchd_wait_gone reported an absent label as still loaded"
  fi

  # 2. from absent — the fresh-install path.
  lk_plist "$LK_DIR/src.plist" "$LK_LABEL"
  if launchd_install "$LK_LABEL" "$LK_DIR/src.plist" "$LK_DIR/$LK_LABEL.plist" \
     && launchd_loaded "$LK_LABEL"; then
    lk_ok "install from absent: $LK_LABEL is in $LK_DOM"
  else
    lk_bad "install from absent: $LK_LABEL is not in $LK_DOM"
  fi

  # 3. from loaded, twice — the merge path, and the one the live defect broke.
  #    This is the regression test proper: bootout, wait, bootstrap, verify.
  for lk_i in 1 2; do
    if launchd_install "$LK_LABEL" "$LK_DIR/src.plist" "$LK_DIR/$LK_LABEL.plist" \
       && launchd_loaded "$LK_LABEL"; then
      lk_ok "reinstall over a running job (pass $lk_i): still in $LK_DOM"
    else
      lk_bad "reinstall over a running job (pass $lk_i): LOST the service"
    fi
  done

  # 4. a bootstrap that does not produce the label must be REPORTED, not
  #    shrugged off. The plist declares a different Label, so launchctl
  #    bootstrap succeeds and the label we asked for is still absent —
  #    precisely the case an exit-code-only check calls a success.
  lk_plist "$LK_DIR/mismatch.plist" "$LK_ALT"
  lk_before="$LAUNCHD_FAILED"
  echo "  .. (the next diagnostic is the one being tested for; it is expected)"
  if launchd_install "com.test.cc-cockpit-launchd-check-ghost" \
       "$LK_DIR/mismatch.plist" "$LK_DIR/mismatch-installed.plist"; then
    lk_bad "silent success: a bootstrap that produced no such label returned 0"
  else
    lk_ok "silent success: a bootstrap that produced no such label returns non-zero"
  fi
  case "$LAUNCHD_FAILED" in
    "$lk_before"*com.test.cc-cockpit-launchd-check-ghost*)
      lk_ok "the failed label is recorded for the final non-zero exit" ;;
    *) lk_bad "the failed label was NOT recorded — install.sh would still exit 0" ;;
  esac

  # 4b. the upgrade migration: a job under the OLD label is unloaded and its plist
  #     removed when the new label is installed, so a Mac is not left with two.
  #     Old and new are both throwaway labels, in the temp dir.
  LK_OLD="com.test.cc-cockpit-launchd-check-legacy"
  LK_NEW="com.test.cc-cockpit-launchd-check-new"
  lk_plist "$LK_DIR/old.plist" "$LK_OLD"
  lk_plist "$LK_DIR/new-src.plist" "$LK_NEW"
  launchctl bootstrap "$LK_DOM" "$LK_DIR/old.plist" >/dev/null 2>&1 || true
  if launchd_loaded "$LK_OLD"; then
    lk_ok "migration setup: the legacy label is loaded"
    launchd_retire "$LK_OLD" "$LK_DIR/old.plist" >/dev/null
    launchd_install "$LK_NEW" "$LK_DIR/new-src.plist" "$LK_DIR/$LK_NEW.plist" || true
    if launchd_loaded "$LK_NEW" && ! launchd_loaded "$LK_OLD" && [ ! -f "$LK_DIR/old.plist" ]; then
      lk_ok "migration: new label loaded, legacy label unloaded, legacy plist removed"
    else
      lk_bad "migration: left the legacy label loaded or the new one missing"
    fi
  else
    lk_bad "migration setup: could not load the legacy label"
  fi
  # an upgrade with nothing legacy installed is a clean no-op
  if launchd_retire "com.test.cc-cockpit-launchd-check-never" "$LK_DIR/never.plist" >/dev/null; then
    lk_ok "migration: no legacy label installed is a no-op"
  else
    lk_bad "migration: absent legacy label returned non-zero"
  fi

  # 5. teardown, and prove it.
  for lk_l in "$LK_LABEL" "$LK_ALT" "$LK_OLD" "$LK_NEW"; do
    launchctl bootout "$LK_DOM/$lk_l" >/dev/null 2>&1 || true
    launchd_wait_gone "$lk_l" 100 || true
  done
  rm -rf "$LK_DIR"
  lk_left=""
  for lk_l in "$LK_LABEL" "$LK_ALT" "$LK_OLD" "$LK_NEW"; do
    if launchd_loaded "$lk_l"; then lk_left="$lk_left $lk_l"; fi
  done
  if [ -n "$lk_left" ]; then
    lk_bad "teardown: still in $LK_DOM:$lk_left"
  else
    lk_ok "teardown: no com.test.cc-cockpit-launchd-check* left in $LK_DOM, $LK_DIR removed"
  fi

  if [ "$lk_fail" -eq 0 ]; then echo "launchd check: pass"; else echo "launchd check: FAIL"; fi
  exit "$lk_fail"
fi

# ---- hidden test entry: --rc-check -----------------------------------------
# Exercises strip_block in a temp dir. It never reads or writes $HOME/.zshrc or
# $HOME/.tmux.conf — the two files in this installer's blast radius that belong
# most completely to the user.
if [ "${1:-}" = "--rc-check" ]; then
  rc_fail=0
  rc_ok()  { echo "  ok   $1"; }
  rc_bad() { echo "  FAIL $1"; rc_fail=1; }
  RC_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cc-rc-check.XXXXXX")"
  RC_F="$RC_DIR/rc"

  # 1. a well-formed block goes, and only it goes
  {
    echo "keep-before"; echo "$MARK_A"; echo "ours"; echo "$MARK_B"; echo "keep-after"
  } > "$RC_F"
  strip_block "$RC_F" >/dev/null 2>&1 || true
  if [ "$(tr '\n' ' ' < "$RC_F")" = "keep-before keep-after " ]; then
    rc_ok "well-formed block: removed, surrounding lines kept"
  else
    rc_bad "well-formed block: got '$(tr '\n' ' ' < "$RC_F")'"
  fi

  # 2. TWO blocks both go. A user who ran an older installer that renamed the
  #    markers can have a pair; leaving one behind means two copies of every
  #    helper, which is the thing the DO-NOT-RENAME comment is about.
  {
    echo "a"; echo "$MARK_A"; echo "x"; echo "$MARK_B"
    echo "middle"; echo "$MARK_A"; echo "y"; echo "$MARK_B"; echo "z"
  } > "$RC_F"
  strip_block "$RC_F" >/dev/null 2>&1 || true
  if [ "$(tr '\n' ' ' < "$RC_F")" = "a middle z " ]; then
    rc_ok "two blocks: both removed"
  else
    rc_bad "two blocks: got '$(tr '\n' ' ' < "$RC_F")'"
  fi

  # 3. THE ONE THAT ATE FILES. An opening marker with no closing one is what an
  #    interrupted `cat >> "$RC"` leaves behind, and the old awk printed up to
  #    the marker and discarded everything after it.
  {
    echo "keep-before"; echo "$MARK_A"; echo "ours"
    echo "MY IMPORTANT ALIASES"; echo "export PATH=/critical"
  } > "$RC_F"
  rc_before="$(cat "$RC_F")"
  rc_rv=0; strip_block "$RC_F" >/dev/null 2>&1 || rc_rv=$?
  # Content first, status second: losing the user's lines is the defect, and a
  # message naming how many went is worth more to whoever reads the failure
  # than one saying the return code was wrong.
  if [ "$(cat "$RC_F")" != "$rc_before" ]; then
    rc_bad "unterminated block: DELETED $(( $(printf '%s\n' "$rc_before" | wc -l) - $(wc -l < "$RC_F") )) lines of the user's file"
  elif [ "$rc_rv" = "0" ]; then
    rc_bad "unterminated block: left the file alone but reported success"
  else
    rc_ok "unterminated block: refused, file byte-identical"
  fi

  # 4. The mode survives. An rc can hold tokens and the user may have set 600
  #    on purpose; a fresh temp under the caller's umask renamed over it does
  #    not preserve that.
  {
    echo "keep"; echo "$MARK_A"; echo "ours"; echo "$MARK_B"
  } > "$RC_F"
  chmod 600 "$RC_F"
  strip_block "$RC_F" >/dev/null 2>&1 || true
  rc_mode="$(ls -l "$RC_F" | cut -c1-10)"
  if [ "$rc_mode" = "-rw-------" ]; then
    rc_ok "file mode preserved (600 stayed 600)"
  else
    rc_bad "file mode became $rc_mode"
  fi

  # 5. No temp left beside the file it was editing.
  if [ ! -e "$RC_F.tmp" ]; then
    rc_ok "no .tmp left beside the target"
  else
    rc_bad "left $RC_F.tmp behind"
  fi

  # 6. A file with no block at all, and a file that does not exist, are both
  #    no-ops rather than errors — the installer runs on fresh machines.
  echo "just mine" > "$RC_F"
  strip_block "$RC_F" >/dev/null 2>&1 || true
  if [ "$(cat "$RC_F")" = "just mine" ] && strip_block "$RC_DIR/absent" >/dev/null 2>&1; then
    rc_ok "no block, and no file: both no-ops"
  else
    rc_bad "no block or missing file was not a clean no-op"
  fi

  # 7. The placeholder substitution is the other writer to this same file, and
  #    it used to disagree with strip_block about whether the mode was worth
  #    keeping: mktemp makes 0600 and the rename carried it over, so every rc
  #    came out 600 regardless.
  printf 'a\nrepo=__CC_COCKPIT_REPO__\nb\n' > "$RC_F"
  chmod 644 "$RC_F"
  subst_repo_path "$RC_F" "/some/repo" >/dev/null 2>&1 || true
  rc_mode="$(ls -l "$RC_F" | cut -c1-10)"
  if grep -q '^repo=/some/repo$' "$RC_F" && [ "$rc_mode" = "-rw-r--r--" ] \
     && [ ! -e "$RC_F.tmp" ]; then
    rc_ok "placeholder substituted, mode kept (644 stayed 644), no debris"
  else
    rc_bad "substitution: mode $rc_mode, body '$(tr '\n' ' ' < "$RC_F")'"
  fi

  rm -rf "$RC_DIR"
  if [ "$rc_fail" -eq 0 ]; then echo "rc check: pass"; else echo "rc check: FAIL"; fi
  exit "$rc_fail"
fi

# ---- hidden test entry: --hooks-check --------------------------------------
# Runs merge_hooks against a settings.json in a temp dir. It never reads or
# writes $HOME/.claude/settings.json — which is the file that decides whether
# Claude Code starts at all, and therefore the last file in this repo that
# should be exercised in place.
#
# THE MERGE IS THE MOST DANGEROUS THING THIS INSTALLER DOES. It rewrites a
# config it did not author, belonging to a user who has their own hooks in it,
# and it is expected to be run more than once.
if [ "${1:-}" = "--hooks-check" ]; then
  hk_fail=0
  hk_ok()  { echo "  ok   $1"; }
  hk_bad() { echo "  FAIL $1"; hk_fail=1; }
  HK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cc-hooks-check.XXXXXX")"
  HK_S="$HK_DIR/settings.json"
  hk_py() { python3 -c "$1" "$HK_S"; }

  # 1. no file at all -> the four hooks are written and it parses
  merge_hooks "$HK_S" >/dev/null 2>&1
  if hk_py 'import json,sys
d=json.load(open(sys.argv[1]))["hooks"]
assert sorted(d) == ["Notification","PreToolUse","SessionStart","Stop","UserPromptSubmit"], sorted(d)
# THE DELEGATION MATCHER IS SCOPED TO Task AND MUST STAY SCOPED. An
# unmatched PreToolUse hook fires on EVERY tool call, putting a cc-flag.sh
# invocation in front of every Bash, Read and Edit in every session on the
# machine — a performance tax and a whole new failure surface, to answer a
# question only about Task.
pre = d["PreToolUse"]
assert any("Agent" in (e.get("matcher") or "") for e in pre), pre
assert all(e.get("matcher") for e in pre if "cc-flag" in str(e)), pre' 2>/dev/null
  then hk_ok "no settings.json: writes the four hooks"
  else hk_bad "no settings.json: did not produce the four hooks"
  fi

  # 2. SOMEONE ELSE'S HOOKS SURVIVE. The installer is a guest in this file.
  cat > "$HK_S" <<'HKEOF'
{
  "model": "opus",
  "hooks": {
    "Stop": [{"hooks": [{"type": "command", "command": "~/mine/after-stop.sh"}]}],
    "PreToolUse": [{"hooks": [{"type": "command", "command": "~/mine/audit.sh"}]}]
  }
}
HKEOF
  merge_hooks "$HK_S" >/dev/null 2>&1
  if hk_py 'import json,sys
d=json.load(open(sys.argv[1]))
assert d["model"] == "opus", "lost an unrelated top-level key"
h=d["hooks"]
assert any("audit.sh" in str(e) for e in h["PreToolUse"]), "lost an untouched event"
assert any("after-stop.sh" in str(e) for e in h["Stop"]), "lost a hook on an event we also use"
assert any("cc-flag.sh" in str(e) for e in h["Stop"]), "did not add our own"' 2>/dev/null
  then hk_ok "existing settings: foreign hooks and keys preserved"
  else hk_bad "existing settings: clobbered something that was not ours"
  fi

  # 3. IDEMPOTENT. The installer is documented as safe to re-run, and three
  #    runs must not leave three copies of our hook on every event.
  merge_hooks "$HK_S" >/dev/null 2>&1
  merge_hooks "$HK_S" >/dev/null 2>&1
  if hk_py 'import json,sys
h=json.load(open(sys.argv[1]))["hooks"]
for ev in ("Stop","Notification","SessionStart","UserPromptSubmit"):
    n=sum(str(e).count("cc-flag.sh") for e in h[ev])
    assert n == 1, "%s has %d cc-flag hooks after three runs" % (ev, n)' 2>/dev/null
  then hk_ok "three runs: exactly one cc-flag hook per event"
  else hk_bad "three runs: duplicated our own hooks"
  fi

  # 4. NOTHING LEFT BEHIND. The write goes via a temp beside the target so an
  #    interrupted run cannot leave settings.json truncated; the temp is not
  #    supposed to outlive the call.
  if [ -z "$(ls "$HK_DIR" | grep -v '^settings.json$')" ]; then
    hk_ok "atomic write leaves no debris beside settings.json"
  else
    hk_bad "left behind: $(ls "$HK_DIR" | grep -v '^settings.json$' | tr '\n' ' ')"
  fi

  # 5. THE MERGE NEVER OPENS THE TARGET FOR WRITING. This one is a source
  #    scan and says so, because the property it defends — an interrupted
  #    merge must not leave settings.json truncated — needs the interruption
  #    to happen inside a window microseconds wide, and nothing this suite can
  #    do induces that. Every behavioural version I tried passed against a
  #    deliberately non-atomic merge, which makes it a check that cannot fail:
  #    a read-only directory does not stop `open(p, "w")` at all, since write
  #    permission lives on the file. So the claim is made where it can be
  #    settled — the shipped code writes to a temp and replaces.
  #
  #    Comment lines are stripped before matching, or this would trip on the
  #    comment above the fix explaining what the fix replaced.
  #    Bounded by the heredoc terminator, not by a closing brace: the python
  #    inside contains a `}` at column zero and awk stopped there, which
  #    silently truncated the body to seventeen lines and made this check fail
  #    on correct code. Caught by running it.
  hk_body=$(awk '/^merge_hooks\(\) \{/{f=1} f{print} f&&/^PYEOF$/{exit}' "$0" \
            | grep -v '^[[:space:]]*#')
  if printf '%s' "$hk_body" | grep -q 'os\.replace(' \
     && ! printf '%s' "$hk_body" | grep -q 'open(p, *"w")'; then
    hk_ok "the merge writes to a temp and replaces, never opening the target"
  else
    hk_bad "the merge opens settings.json for writing — an interrupt truncates it"
  fi

  rm -rf "$HK_DIR"
  if [ "$hk_fail" -eq 0 ]; then echo "hooks check: pass"; else echo "hooks check: FAIL"; fi
  exit "$hk_fail"
fi

# ---- hidden test entry: --skill-check --------------------------------------
# Exercises link_skill in a temp tree. It never reads $HOME, never touches
# ~/.claude, and needs no tmux, no launchctl and no network — unlike
# --launchd-check above, which is why this one is in ./run-tests.sh and that
# one is not.
#
# The case that matters is the third: SOURCE MISSING, LINK PRESENT AND
# WORKING. That is the operator's machine today, and the old order deleted it.
if [ "${1:-}" = "--skill-check" ]; then
  sk_fail=0
  sk_ok()  { echo "  ok   $1"; }
  sk_bad() { echo "  FAIL $1"; sk_fail=1; }
  SK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cc-skill-check.XXXXXX")"
  mkdir -p "$SK_DIR/src/queue-orchestrator" "$SK_DIR/other" "$SK_DIR/skills"
  SK_SRC="$SK_DIR/src/queue-orchestrator"
  SK_LINK="$SK_DIR/skills/queue-orchestrator"

  # 1. source present, nothing there yet -> linked
  link_skill "$SK_SRC" "$SK_LINK" "T1" >/dev/null
  if [ -L "$SK_LINK" ] && [ "$(readlink "$SK_LINK")" = "$SK_SRC" ]; then
    sk_ok "source present, no link: creates it"
  else
    sk_bad "source present, no link: did not create it"
  fi

  # 2. source present, a stale link -> replaced, not backed up
  rm -f "$SK_LINK"; ln -s "$SK_DIR/other" "$SK_LINK"
  link_skill "$SK_SRC" "$SK_LINK" "T2" >/dev/null
  if [ "$(readlink "$SK_LINK")" = "$SK_SRC" ]; then
    sk_ok "source present, stale link: repointed"
  else
    sk_bad "source present, stale link: left pointing at $(readlink "$SK_LINK")"
  fi

  # 3. THE ONE THAT BIT. Source missing, link present and resolving: the
  #    installer has nothing to put back, so it must not take anything away.
  rm -f "$SK_LINK"; ln -s "$SK_DIR/other" "$SK_LINK"
  link_skill "$SK_DIR/nonexistent" "$SK_LINK" "T3" >/dev/null
  if [ -L "$SK_LINK" ] && [ "$(readlink "$SK_LINK")" = "$SK_DIR/other" ]; then
    sk_ok "source MISSING, working link: left untouched"
  else
    sk_bad "source MISSING: destroyed a working link it could not replace"
  fi

  # 4. source missing, a real directory there: not moved aside either. The
  #    backup path is only earned by an install that is about to happen.
  rm -f "$SK_LINK"; mkdir -p "$SK_LINK"; : > "$SK_LINK/SKILL.md"
  link_skill "$SK_DIR/nonexistent" "$SK_LINK" "T4" >/dev/null
  if [ -f "$SK_LINK/SKILL.md" ] && [ ! -e "$SK_LINK.bak-T4" ]; then
    sk_ok "source MISSING, real directory: neither moved nor backed up"
  else
    sk_bad "source MISSING, real directory: was disturbed"
  fi

  # 5. source present, a real directory there -> backed up, then linked
  rm -rf "$SK_LINK"; mkdir -p "$SK_LINK"; : > "$SK_LINK/SKILL.md"
  link_skill "$SK_SRC" "$SK_LINK" "T5" >/dev/null
  if [ -L "$SK_LINK" ] && [ -f "$SK_LINK.bak-T5/SKILL.md" ]; then
    sk_ok "source present, real directory: backed up, then linked"
  else
    sk_bad "source present, real directory: lost it or did not link"
  fi

  rm -rf "$SK_DIR"
  if [ "$sk_fail" -eq 0 ]; then echo "skill check: pass"; else echo "skill check: FAIL"; fi
  exit "$sk_fail"
fi

# ---- 0. dependency checks -------------------------------------------------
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

echo "checking deps..."
command -v tmux >/dev/null || { echo "  ! tmux not found; $(pkg_hint tmux)"; exit 1; }
command -v python3 >/dev/null || { echo "  ! python3 not found; $(pkg_hint python3)"; exit 1; }
command -v fzf >/dev/null || echo "  ! fzf not found (needed for prefix+j / ccs / ccnew); $(pkg_hint fzf)"
command -v fd   >/dev/null || command -v fdfind >/dev/null || echo "  - fd absent; ccnew path suggestions limited (type a path still works); $(pkg_hint fd)"
command -v zoxide >/dev/null || echo "  - zoxide absent; ccnew won't suggest frecent dirs (optional); $(pkg_hint zoxide)"
command -v jq   >/dev/null || echo "  - jq absent; cc-flag.sh will parse hook JSON with python3 instead (optional); $(pkg_hint jq)"
command -v terminal-notifier >/dev/null \
  && echo "  ok terminal-notifier (will use it)" \
  || echo "  - terminal-notifier absent; falling back to macOS osascript (no install needed)"

# ---- 1. ~/.claude/cc-flag.sh ----------------------------------------------
echo "writing $FLAG"
mkdir -p "$HOME/.claude"
backup "$FLAG"
cat > "$FLAG" <<'FLAGEOF'
#!/usr/bin/env bash
# cc-flag.sh <state|notify> [message] — Claude Code hook shim for the cockpit.
#
#   1. sets @cc_state (+@cc_msg/@cc_since) on this session's tmux window
#   2. appends the event to $CC_COCKPIT_STATE/events.jsonl (default ~/.cockpit)
#   3. demotes the direct desktop notification when the Conductor is running
#
# It does NOT wake the Conductor. That was the doorbell, deleted in D-1 —
# cockpitd's drain loop reads events.cursor against the bus and nudges once, at
# Conductor idle, carrying nothing. See "THE DOORBELL IS GONE" below.
#
# states: working | needs_me | idle | done | clear   (+ `notify`, which
# classifies itself from the Notification payload's notification_type).
# Never blocks, never exits non-zero — a hook that fails must not stall Claude.

arg_state="${1:-}"; arg_msg="${2:-}"

# --- read the hook payload (never block: skip when stdin is a terminal) -----
payload=""
[ -t 0 ] || payload="$(cat 2>/dev/null)"

# --- THE DOORBELL IS GONE (D-1) -----------------------------------------------
# This hook does not wake the Conductor and has no way to. It appends to the bus
# and stamps the window, and that is the whole of its contact with the Conductor.
#
# What used to be here: a state filter, a 2-second debounce, a resolution of the
# Conductor's chat pane, and a call to `cockpit-ring` that typed
# `cockpit-event: <session> <state> <msg>` into its composer at EVENT time. Three
# separate accidents came out of that channel — a ring answered a dialog by
# supplying the Enter, a ring fused onto the middle of the operator's sentence, and (the
# quiet one) `capture-pane -p` drops colour, so Claude Code's dim autosuggestion
# read as text they had typed and every ring was skipped for as long as a
# suggestion was on screen.
#
# None of it was ever needed. The manual has always said the line is "a doorbell,
# not data" and that the first act on receiving one is to drain the bus — so the
# only bit it carried was *the cursor is behind*, and events.cursor measures that
# directly. stemd's drain loop reads the cursor against the bus size and
# enqueues one contentless `stem-event: drain` when the Conductor's own
# composer is free. One writer, at idle time, carrying nothing.
#
# (The `cockpit-ring` and `cockpit-event: <session> <state> <msg>` above are
# the DELETED design and keep their old spelling deliberately — that is what
# was there. This sentence describes what runs now, and said `cockpit-event:
# drain` until 2026-08-25; the literal line is `stem-event: drain`, fixed in
# stemd's NUDGE_TEXT. A reader grepping for the old string finds nothing.)
#
# So: do not add a wake-up here. A second path to that composer is the bug, not
# the feature.

# --- nested-run guard -------------------------------------------------------
# A hook fires for whatever `claude` invoked it — INCLUDING a headless one that
# a tool shelled out to. orchard's `pytest tests/` runs a metadata generator
# that calls `claude -p`; each of those inherits TMUX_PANE and the global
# ~/.claude/settings.json, so it fired SessionStart/UserPromptSubmit/Stop
# against the *interactive* session's window, with its own JSON answer as
# last_msg. Eight in a row on 2026-08-07 read as a session stuck regenerating
# the same blob — it was one session quietly running its test suite, and both
# the operator and the Conductor nearly acted on the lie. A subprocess is not a
# session: its events never belong on the bus, and its `clear` must not wipe
# the real session's badge.
#
# Two independent signals, because each alone has a hole:
#   entrypoint — claude sets CLAUDE_CODE_ENTRYPOINT=cli for an interactive run
#     and sdk-* for a programmatic one (`claude -p` => sdk-cli). Exact and free,
#     but absent on builds that predate it.
#   ancestry   — more than one `claude` between this pid and init means an inner
#     one fired the hook. Catches what the entrypoint misses; itself blind to a
#     run reparented to init (nohup, &), which the entrypoint catches.
# One `ps -A` walked in awk, not a fork per generation: this runs on every hook.
nested_run() {  # 0 = this hook belongs to a subprocess, not to the session
  case "${CLAUDE_CODE_ENTRYPOINT:-}" in
    sdk|sdk-*) return 0 ;;
  esac
  local n
  n=$(ps -Ao pid=,ppid=,comm= 2>/dev/null | awk -v start="$$" '
    { c = $0; sub(/^[[:space:]]*[0-9]+[[:space:]]+[0-9]+[[:space:]]+/, "", c)
      sub(/^.*\//, "", c); pp[$1] = $2; nm[$1] = c }
    END { p = start; n = 0
          for (i = 0; i < 24 && p > 1; i++) {
            if (nm[p] == "claude") n++
            if (!(p in pp)) break
            p = pp[p]
          }
          print n }' 2>/dev/null)
  [ -n "$n" ] && [ "$n" -gt 1 ] 2>/dev/null
}

# hidden test entry: is this a nested/headless run? never touches tmux
if [ "$arg_state" = "--nested-check" ]; then
  if nested_run; then echo nested; else echo session; fi
  exit 0
fi

# Before anything observable: no event and no badge for a subprocess.
nested_run && exit 0

now=$(date +%s)
if [ "$arg_state" = "--prose-check" ]; then
  win="@0"; sess="test"; now=0   # hidden test entry: stub the emitters' tmux
  # THE STATE UNDER TEST COMES FROM $2, or the harness can only ever check
  # itself. It used to leave arg_state as `--prose-check`, so every diff was of
  # a state no hook ever emits — which meant the `delegate` path, the one added
  # to answer a question nobody could answer, had no way to be exercised at all.
  # Discovered by trying to diff it.
  arg_state="${2:-done}"; arg_msg="${3:-}"
else                             # inputs so a hook payload piped on stdin can
  [ -n "${TMUX_PANE:-}" ] || exit 0        # be run through BOTH emitters below
  win=$(tmux display-message -p -t "$TMUX_PANE" '#{window_id}' 2>/dev/null) || exit 0
  [ -n "$win" ] || exit 0
  # perch borrows panes between sessions; the home label travels with the pane,
  # the session name does not. 2026-08-19: the Conductor's borrowed pane stamped
  # session "perch" and fed its own turn-ends back through the nudge gate.
  #
  # TWO NAMES, CURRENT FIRST, AND THE FALLBACK TO `#S` IS THE DANGEROUS PATH.
  # The label is migrating `@perch-home-session` -> `@mindseye-home-session` in
  # three steps: step 1 writes both, step 2 stops writing the legacy one, step 3
  # stops reading it. Step 1 is live, which is what currently MASKS a read of
  # the legacy name alone.
  #
  # This line read only the legacy name. At step 2 it would not fail — it would
  # fall through to `#S`, which is precisely the value the 2026-08-19 fix above
  # exists to stop using. A closed incident reopens with no error and no changed
  # behaviour anyone would notice, until the symptom returns looking new.
  #
  # BOTH STAMPS ARE READ IN ONE CALL, and the separator is explicit. An unset
  # tmux option prints as an empty string; splitting on whitespace would collapse
  # the run of spaces around it and shift the legacy value into the current
  # field. That happens to give the right answer today and stops the moment a
  # third field is added.
  #
  # Measured on this machine 2026-08-26, and it is why the fallback is not
  # merely defensive: pane %39 carries BOTH names, and pane %0 carries only
  # `@perch-home-session=conductor` — stamped before step 1 and never restamped.
  # Reading the new name alone would lose it today, not at step 2.
  sess=$(tmux display-message -p -t "$TMUX_PANE" \
           '#{@mindseye-home-session}|#{@perch-home-session}' 2>/dev/null \
         | awk -F'|' '{print ($1 != "") ? $1 : $2}')
  [ -n "$sess" ] || sess=$(tmux display-message -p -t "$win" '#S' 2>/dev/null)
fi

STATE_DIR="${CC_COCKPIT_STATE:-$HOME/.cockpit}"
EVENTS="$STATE_DIR/events.jsonl"
mkdir -p "$STATE_DIR" 2>/dev/null

# --- parse payload + build the event line ----------------------------------
# Both emitters print exactly two lines:  "<state>\t<msg>"  then the event JSON.
# JSON is always built by jq/python3 — never by string concatenation here.
#
# `last_msg` and `msg` are read by a HUMAN and by the Conductor, and both act on
# them. So they carry the assistant's PROSE, not whatever the turn ended with:
# fenced code blocks are stripped, and if nothing but structure is left the text
# is replaced by an honest "[non-prose output, N chars]" rather than a JSON blob
# masquerading as a conclusion. A status line that says nothing is recoverable —
# a peek costs one command. A status line that says the wrong thing is not.
# Keep the jq and python3 paths behaving identically; they are checked against
# each other by `--prose-check`.
emit_jq() {
  local p="$payload"; [ -n "$p" ] || p='{}'
  printf '%s' "$p" | jq -r \
    --arg st "$arg_state" --arg am "$arg_msg" --arg sess "$sess" \
    --arg win "$win" --arg cwd "$PWD" --arg ts "$now" '
    def clean: gsub("[\r\n\t]"; " ") | gsub("  +"; " ");
    # drop fenced blocks (closed first, then a trailing unterminated one)
    def prose: gsub("```(.|\n)*?```"; " "; "s") | gsub("```(.|\n)*$"; " "; "s")
               | clean | sub("^ +"; "") | sub(" +$"; "");
    def readable:                       # "" | prose | [non-prose output, N chars]
      . as $raw
      | ($raw | prose) as $p
      | if ($raw | length) == 0 then ""
        elif ($p | length) == 0 or ($p | test("^[{\\[<]")) then
          "[non-prose output, " + (($raw | length) | tostring) + " chars]"
        else $p end;
    (if type == "object" then . else {} end) as $d
    | (($d.notification_type // "") | tostring) as $nt
    | (($d.source // "") | tostring) as $src
    | ((($d.last_assistant_message // "") | tostring) | readable | .[0:2000]) as $last
    | (($d.message // "") | tostring) as $pmsg
    | (($d.tool_name // "") | tostring) as $tool
    | (if ($d.tool_input | type) == "object" then $d.tool_input else {} end) as $ti
    | (($ti.subagent_type // "") | tostring) as $agent
    | (($ti.description // "") | tostring) as $what
    | ((($d.cwd // "") | tostring) | if . == "" then $cwd else . end) as $wd
    | (if $st == "notify"
       then (if $nt == "permission_prompt" or $nt == "agent_needs_input" then "needs_me"
             elif $nt == "idle_prompt" then "idle"
             else "" end)
       else $st end) as $state
    | (if $st == "delegate"
       then ("dispatched " + (if ($agent | length) > 0 then $agent
                              else "a subagent (type absent)" end)
             + (if ($what | length) > 0 then ": " + $what else "" end))
       elif ($am | length) > 0 then $am
       elif ($pmsg | length) > 0 then $pmsg
       elif ($last | length) > 0 then ($last | clean | .[0:160])
       else "" end | clean) as $msg
    | ($state + "\t" + $msg),
      ({ts: ($ts | tonumber), session: $sess, window: $win, state: $state,
        msg: $msg, cwd: $wd, ntype: $nt, source: $src, last_msg: $last, schema: 1}
       + (if $st == "delegate"
          then {tool: $tool, agent: $agent, what: ($what | .[0:200])}
          else {} end) | tojson)
  ' 2>/dev/null
}
emit_py() {
  printf '%s' "$payload" | python3 -c '
import json, re, sys
try:
    d = json.loads(sys.stdin.read())
    if not isinstance(d, dict): d = {}
except Exception:
    d = {}
st, am, sess, win, cwd, ts = sys.argv[1:7]
def f(k):
    v = d.get(k, "")
    return v if isinstance(v, str) else ("" if v is None else str(v))
def clean(x):
    return " ".join(x.split())
def readable(raw):        # "" | prose | [non-prose output, N chars]
    if not raw:
        return ""
    p = clean(re.sub(r"```[\s\S]*$", " ",
                     re.sub(r"```[\s\S]*?```", " ", raw)))
    if not p or p[0] in "{[<":
        return "[non-prose output, %d chars]" % len(raw)
    return p
nt, src, pmsg = f("notification_type"), f("source"), f("message")
ti = d.get("tool_input")
ti = ti if isinstance(ti, dict) else {}
tool = f("tool_name")
agent = ti.get("subagent_type") or ""
what = ti.get("description") or ""
agent = agent if isinstance(agent, str) else ""
what = what if isinstance(what, str) else ""
last = readable(f("last_assistant_message"))[:2000]
wd = f("cwd") or cwd
if st == "notify":
    state = {"permission_prompt": "needs_me", "agent_needs_input": "needs_me",
             "idle_prompt": "idle"}.get(nt, "")
else:
    state = st
if st == "delegate":
    # THE FACT OF THE DISPATCH IS THE DATUM; the detail is a bonus. A payload
    # shaped differently than expected must still produce the event, because
    # the question is "did a delegation happen" and a missing subagent_type
    # does not make it not have happened. ABSENT is recorded, never guessed.
    msg = clean("dispatched " + (agent or "a subagent (type absent)")
                + ((": " + what) if what else ""))
else:
    msg = clean(am or pmsg or clean(last)[:160])
ev = {"ts": int(ts), "session": sess, "window": win, "state": state, "msg": msg,
      "cwd": wd, "ntype": nt, "source": src, "last_msg": last, "schema": 1}
if st == "delegate":
    ev.update({"tool": tool, "agent": agent, "what": what[:200]})
sys.stdout.write(state + "\t" + msg + "\n" + json.dumps(ev, ensure_ascii=False) + "\n")
' "$arg_state" "$arg_msg" "$sess" "$win" "$PWD" "$now" 2>/dev/null
}

# hidden test entry: print what each emitter makes of the payload, unprefixed
# event JSON, so the two paths can be diffed instead of trusted
if [ "${1:-}" = "--prose-check" ]; then
  command -v jq      >/dev/null 2>&1 && emit_jq | tail -1 | sed 's/^/jq  /'
  command -v python3 >/dev/null 2>&1 && emit_py | tail -1 | sed 's/^/py  /'
  exit 0
fi

out=""
command -v jq      >/dev/null 2>&1 && out="$(emit_jq)"
[ -n "$out" ] || { command -v python3 >/dev/null 2>&1 && out="$(emit_py)"; }

if [ -n "$out" ]; then
  hdr="${out%%$'\n'*}"; ev="${out#*$'\n'}"
  state="${hdr%%$'\t'*}"; msg="${hdr#*$'\t'}"
  case "$ev" in
    '{'*) printf '%s\n' "$ev" >> "$EVENTS" 2>/dev/null ;;         # one O_APPEND write
  esac
else                                   # no jq and no python3 — degrade quietly
  state="$arg_state"; msg="$arg_msg"
  [ "$arg_state" = "notify" ] && state=""
fi

# --- window state ----------------------------------------------------------
case "$state" in
  "")    : ;;                                   # event-only (unclassified notify)
  clear) tmux set -uw -t "$win" @cc_state 2>/dev/null
         tmux set -uw -t "$win" @cc_msg   2>/dev/null
         tmux set -uw -t "$win" @cc_since 2>/dev/null ;;
  *)     tmux set-window-option -t "$win" @cc_state "$state" 2>/dev/null
         tmux set-window-option -t "$win" @cc_msg   "$msg"   2>/dev/null
         tmux set-window-option -t "$win" @cc_since "$now"   2>/dev/null ;;
esac

# --- conductor: let it curate the desktop alerts ----------------------------
# `cond` decides whether a Conductor exists to curate this session's alerts, and
# nothing more — when one is running, this hook stays silent and lets it decide
# what is worth interrupting the operator for. There is deliberately no branch here
# that touches the Conductor's pane; see "THE DOORBELL IS GONE" above.
cond=0
if [ "$sess" != "conductor" ] && tmux has-session -t '=conductor' 2>/dev/null; then
  cond=1
fi

notify() { # notify <title> <message> <sound>
  if command -v terminal-notifier >/dev/null; then
    terminal-notifier -title "$1" -message "$2" -sound "$3"
  else
    # msg now carries arbitrary agent text — strip quoting chars so it can't
    # break out of (or inject into) the AppleScript string
    local t m; t=$(printf '%s' "$1" | tr -d '"\\'); m=$(printf '%s' "$2" | tr -d '"\\')
    osascript -e "display notification \"$m\" with title \"$t\" sound name \"$3\"" 2>/dev/null
  fi
}
case "$state" in
  needs_me) tmux set-window-option -t "$win" monitor-bell on 2>/dev/null
            printf '\a'
            [ "$cond" = 1 ] || notify "Claude · $sess" "${msg:-needs your input}" "Ping" ;;
  done)     [ "$cond" = 1 ] || notify "Claude · $sess" "${msg:-finished}" "Glass" ;;
esac
exit 0
FLAGEOF
chmod +x "$FLAG"

# ---- 1b. ~/.claude/cc-sessions.sh -----------------------------------------
SESSIONS="$HOME/.claude/cc-sessions.sh"
echo "writing $SESSIONS"
backup "$SESSIONS"
cat > "$SESSIONS" <<'SESSEOF'
#!/usr/bin/env bash
# cc-sessions.sh — per-session Claude attention/status for the fzf switcher & status bar.
# State comes from @cc_state/@cc_msg/@cc_since on each session's agent window (set by cc-flag.sh).
#   (no args)  -> "<session>\t<rich display row>" lines, attention-first (fzf switcher / ccs)
#   --count    -> "⚑N" if N sessions want you (needs_me|done|idle), else empty (status bar)
mode="${1:-}"
now=$(date +%s)
ESC=$'\033'

# one line per session: "rank|session|state|msg|since" — agent window wins, attention-first
gather() {
  tmux list-windows -a -F '#{session_name}|#{window_name}|#{@cc_state}|#{@cc_msg}|#{@cc_since}' 2>/dev/null |
  awk -F'|' '
    { s=$1
      if(!(s in seen)){seen[s]=1; ord[++n]=s}
      if($2=="agent" || !(s in st) || st[s]==""){ st[s]=$3; msg[s]=$4; since[s]=$5 }
    }
    function rank(x){ return x=="needs_me"?0 : x=="done"?1 : x=="idle"?2 : x=="working"?3 : 4 }
    END{ for(i=1;i<=n;i++){ s=ord[i]; printf "%d|%s|%s|%s|%s\n", rank(st[s]), s, st[s], msg[s], since[s] } }
  ' | sort -t'|' -k1,1n
}

if [ "$mode" = "--count" ]; then
  c=$(gather | awk -F'|' '$3=="needs_me"||$3=="done"||$3=="idle"{n++} END{print n+0}')
  [ "$c" -gt 0 ] && printf '⚑%d' "$c"
  exit 0
fi

while IFS='|' read -r rank s state msg since; do
  [ -n "$s" ] || continue
  case "$state" in
    needs_me) g="${ESC}[31m◌${ESC}[0m"; lbl="${ESC}[31mneeds you${ESC}[0m";;
    done)     g="${ESC}[32m✓${ESC}[0m"; lbl="${ESC}[32mdone${ESC}[0m";;
    idle)     g="${ESC}[33m◌${ESC}[0m"; lbl="${ESC}[33midle${ESC}[0m";;
    working)  g="${ESC}[34m●${ESC}[0m"; lbl="${ESC}[34mworking${ESC}[0m";;
    *)        g=" "; lbl="";;
  esac
  # detail: the stored hook message, else (for working) the last non-empty agent line
  detail=""
  if [ -n "$state" ]; then
    detail="$msg"
    if [ -z "$detail" ]; then
      detail=$(tmux capture-pane -p -t "$s:agent" -S -14 2>/dev/null | sed '/^[[:space:]]*$/d' | tail -1)
      detail="${detail#"${detail%%[![:space:]]*}"}"   # ltrim leading spaces
    fi
    detail="${detail:0:42}"
  fi
  # elapsed since last state change
  el=""
  if [ -n "$state" ] && [ -n "$since" ]; then
    d=$((now - since))
    if   [ "$d" -lt 60 ];   then el="${d}s"
    elif [ "$d" -lt 3600 ]; then el="$((d/60))m"
    else                         el="$((d/3600))h"; fi
  fi
  name=$(printf '%-18s' "$s")
  disp="$g ${ESC}[1m${name}${ESC}[0m"
  [ -n "$lbl" ]    && disp="$disp $lbl"
  [ -n "$detail" ] && disp="$disp ${ESC}[2m· ${detail}${ESC}[0m"
  [ -n "$el" ]     && disp="$disp  ${ESC}[2m${el}${ESC}[0m"
  printf '%s\t%s\n' "$s" "$disp"
done < <(gather)
SESSEOF
chmod +x "$SESSIONS"

# ---- 1c. skill: queue-orchestrator ----------------------------------------
# SETTLE THE SOURCE BEFORE TOUCHING THE LINK. Two defects, one behind the
# other, both found by reading this block rather than by anything failing.
#
# The first: `ln -s` does not care whether its target exists, and this target
# has not existed since the repo split — queue-orchestrator was left in
# ~/workspace/cc-cockpit/skill/ and never migrated. Every install since printed
# "linked" about a dangling symlink, which is worse than no link because it is
# a thing that looks installed. That was guarded on 2026-08-25.
#
# The second is what the guard then exposed, measured on the live machine the
# same day: ~/.claude/skills/queue-orchestrator IS a symlink, it points at the
# pre-split repo where the skill really is, and it RESOLVES. The old order
# removed it first (`[ -L ]` then rm) and only afterwards discovered it had
# nothing to put back — so the guard turned "install a broken link" into
# "delete the working one", on a machine where the install had not run yet.
#
# An installer may replace what it can replace. It may not remove what it
# cannot. So the source is settled first, and every path on which it is missing
# leaves whatever is already there untouched.

# THE CLOSING MESSAGE USED TO ASSERT THIS UNCONDITIONALLY — "The
# queue-orchestrator skill is now linked into ~/.claude/skills" — and it has
# not been true since the repo split. Same defect as README.md claiming the
# daemon was installed while the plist path was two renames stale: the
# installer's own report is where a stranger learns what happened, so it says
# what link_skill actually did, not what it was written to do.
SKILL_STATUS="not attempted."
SKILLS_DIR="$HOME/.claude/skills"
SKILL_LINK="$SKILLS_DIR/queue-orchestrator"
SKILL_SRC="$SCRIPT_DIR/skill/queue-orchestrator"
echo "linking skill $SKILL_LINK"
mkdir -p "$SKILLS_DIR"
link_skill "$SKILL_SRC" "$SKILL_LINK" "$ts"

# ---- 1d. conductor: state dir + helper symlinks ---------------------------
COCKPIT_STATE="${CC_COCKPIT_STATE:-$HOME/.cockpit}"
echo "creating $COCKPIT_STATE"
mkdir -p "$COCKPIT_STATE/plans" "$COCKPIT_STATE/briefs"
touch "$COCKPIT_STATE/events.jsonl"

BIN_DIR="$HOME/.local/bin"
# THE COMMANDS ARE IN bin/. This said $SCRIPT_DIR/conductor/bin, which was
# right in the pre-split repo and has been wrong since this installer moved
# here — `nullglob` then made the loop below match nothing, so the install
# printed "linking conductor helpers" and linked NOTHING, while README.md
# said it symlinks every command into ~/.local/bin. Found 2026-08-25.
COND_BIN="$SCRIPT_DIR/bin"
echo "linking conductor helpers into $BIN_DIR"
# ONE IMPLEMENTATION, called from three places: here, `--links`, and
# `--link-check`. See link_helpers() at the top for what a second one costs.
link_helpers install

# ---- 1e. conductor: the daemon --------------------------------------------
# cockpitd owns tmux and the bus and serves the fleet GUI on port 7431. Under
# launchd with KeepAlive because a cockpit you have to remember to start is a
# cockpit you stop trusting — and because "the daemon survives the UI dying" is
# only true if something restarts the daemon.
#
# A FRESH INSTALL IS LOOPBACK-ONLY, and installing never changes that. The bind
# address follows from $COCKPIT_STATE/lan-token existing, so this script neither
# creates nor deletes one: opening a machine to the LAN is a decision, not a
# side effect of re-running the installer. `cockpitd --grant-lan` is the
# decision; see conductor/deploy/ for the rest of the chain.
# THE PATH AND THE LABEL WERE BOTH TWO RENAMES STALE, AND THE GUARD BELOW
# MADE THAT SILENT. This read $SCRIPT_DIR/conductor/com.<old-name>.cockpitd.plist
# with label com.<old-name>.cockpitd; there is no conductor/ directory in this
# repo and the plist is services/org.galaxybrain.stemd.plist under label
# org.galaxybrain.stemd. The `[ -f "$COCKPITD_PLIST_SRC" ]` test then simply did
# not fire — no error, no warning — so every fresh install since the rename
# wired tmux, the hooks, the shell helpers and the symlinks and then did NOT
# install the daemon, while README.md said it did. Found 2026-08-25.
COCKPITD_PLIST_SRC="$SCRIPT_DIR/services/org.galaxybrain.stemd.plist"
COCKPITD_LABEL="org.galaxybrain.stemd"
if [ "$(uname -s)" = "Darwin" ] && [ -f "$COCKPITD_PLIST_SRC" ]; then
  AGENTS_DIR="$HOME/Library/LaunchAgents"
  COCKPITD_PLIST="$AGENTS_DIR/$COCKPITD_LABEL.plist"
  echo "installing the daemon $COCKPITD_PLIST"
  # MIGRATION ONLY: early installs used the com.craig.* labels. Retire that old agent so an upgraded
  # Mac does not run two daemons; a fresh install never had it and this is a no-op there.
  launchd_retire "com.craig.stemd" "$AGENTS_DIR/com.craig.stemd.plist" || true
  if launchd_install "$COCKPITD_LABEL" "$COCKPITD_PLIST_SRC" "$COCKPITD_PLIST"; then
    if [ -s "$COCKPIT_STATE/lan-token" ]; then
      echo "  loaded — the fleet is at http://127.0.0.1:7431"
      echo "  ! a LAN token is present, so it also serves 0.0.0.0:7431 —"
      echo "    every non-loopback request needs it. cockpitd --revoke-lan to stop."
    else
      echo "  loaded — the fleet is at http://127.0.0.1:7431 (loopback only)"
    fi
    echo "  logs: $COCKPIT_STATE/cockpitd.log"

    # IN THE DOMAIN IS NOT THE SAME AS SERVING. launchd will happily hold a
    # label whose program crash-loops on a port that is already taken, and
    # `launchctl print` looks identical either way. The daemon's own answer is
    # the only thing that settles it, so ask it — and count silence as a
    # failed install, because the whole point of installing it is that the
    # cockpit is there when they open the tab. RunAtLoad + a Python start needs
    # a few seconds; 20 is generous and only ever spent when something is
    # actually wrong.
    if [ -n "${STEM_LAUNCHCTL:-}" ]; then
      echo "  health not checked: launchctl is a stub (STEM_LAUNCHCTL), nothing was loaded"
    elif command -v curl >/dev/null 2>&1; then
      health=1
      for i in $(seq 1 40); do
        if curl -fsS --max-time 2 http://127.0.0.1:7431/api/health >/dev/null 2>&1; then
          health=0; break
        fi
        sleep 0.5
      done
      if [ "$health" -eq 0 ]; then
        echo "  /api/health answers"
      else
        echo "  ! $COCKPITD_LABEL is loaded but /api/health did not answer in 20s"
        echo "    check $COCKPIT_STATE/cockpitd.log — a busy port 7431 looks exactly like this"
        LAUNCHD_FAILED="$LAUNCHD_FAILED $COCKPITD_LABEL:no-health"
      fi
    fi
  fi
elif systemd_user_ok; then
  # The sweep's units are written here too; section 1f only reports them.
  if systemd_user_install "$BIN_DIR" "$COCKPIT_STATE"; then
    if [ -n "${STEM_SYSTEMCTL:-}" ]; then
      echo "  health not checked: systemctl is a stub (STEM_SYSTEMCTL), nothing was started"
    elif command -v curl >/dev/null 2>&1; then
      health=1
      for i in $(seq 1 40); do
        if curl -fsS --max-time 2 http://127.0.0.1:7431/api/health >/dev/null 2>&1; then
          health=0; break
        fi
        sleep 0.5
      done
      if [ "$health" -eq 0 ]; then
        echo "  /api/health answers"
      else
        echo "  ! stemd.service is enabled but /api/health did not answer in 20s"
        echo "    check $COCKPIT_STATE/cockpitd.log — a busy port 7431 looks exactly like this"
        LAUNCHD_FAILED="$LAUNCHD_FAILED stemd.service:no-health"
      fi
    fi
  fi
else
  if [ "$(uname -s)" = "Linux" ]; then
    echo "no systemd user manager (systemctl --user does not answer) — skipping the units."
  fi
  echo "not macOS, no systemd --user — run the daemon yourself and keep it up:"
  echo "  $BIN_DIR/stemd    # http://127.0.0.1:7431"
fi

# ---- 1f. conductor: the sweep timer ----------------------------------------
# The FALLBACK detector, not a second one. cockpitd surveys every 2s against a
# live byte stream and reports the silent classes itself; this timer stands
# down while the daemon answers (`cockpit-sweep` checks and exits) and takes
# over when it does not. Both share $CC_COCKPIT_STATE/sweep.json, so a handover
# in either direction cannot re-announce a session that was already announced.
# The one thing hooks cannot do. Every event on the bus is PUSHED by a hook,
# which covers every state a session can reach and none of the states it can
# stop in: a session that lost the API or wedged mid-turn runs no more hooks,
# so it emits nothing and nothing ever reaches the bus. cockpit-sweep is the
# only thing that goes and looks. macOS only — elsewhere, run it from cron.
# Same fault, same silence: services/org.galaxybrain.stem-sweep.plist under label
# org.galaxybrain.stem-sweep. The sweep is the ONLY thing that reports a session
# that died without saying so, so a machine installed since the rename has
# had no dead/stalled/never-started detection at all.
SWEEP_PLIST_SRC="$SCRIPT_DIR/services/org.galaxybrain.stem-sweep.plist"
SWEEP_LABEL="org.galaxybrain.stem-sweep"
if [ "$(uname -s)" = "Darwin" ] && [ -f "$SWEEP_PLIST_SRC" ]; then
  AGENTS_DIR="$HOME/Library/LaunchAgents"
  SWEEP_PLIST="$AGENTS_DIR/$SWEEP_LABEL.plist"
  echo "installing the sweep timer $SWEEP_PLIST"
  # MIGRATION ONLY: retire the old com.craig.* sweep agent from an early install (no-op otherwise).
  launchd_retire "com.craig.stem-sweep" "$AGENTS_DIR/com.craig.stem-sweep.plist" || true
  if launchd_install "$SWEEP_LABEL" "$SWEEP_PLIST_SRC" "$SWEEP_PLIST"; then
    echo "  loaded — sweeps every 5 min, logging to $COCKPIT_STATE/sweep.log"
  fi
elif systemd_user_ok; then
  echo "the sweep runs from stem-sweep.timer (installed with stemd.service above)"
else
  echo "not macOS, no systemd --user — schedule stem-sweep yourself, every ~5 min:"
  echo "  */5 * * * * $BIN_DIR/stem-sweep >> $COCKPIT_STATE/sweep.log 2>&1"
fi

# ---- 2. ~/.tmux.conf block ------------------------------------------------
echo "updating $TMUX_CONF"
backup "$TMUX_CONF"
strip_block "$TMUX_CONF" || exit 1
cat >> "$TMUX_CONF" <<'TMUXEOF'
# >>> cc-cockpit >>>
# Requires tmux 3.0+ (%hidden vars). Tokyo Night palette.
# remap prefix Ctrl-b -> Ctrl-a
set -g prefix C-a
unbind C-b
bind C-a send-prefix
set -g status-position top
set -g status-interval 2
set -g base-index 1
setw -g pane-base-index 1
set -g mouse on
set -g focus-events on

%hidden BG="#1a1b26"
%hidden FG="#a9b1d6"
%hidden DIM="#565f89"
%hidden BLUE="#7aa2f7"
%hidden PURPLE="#bb9af7"
%hidden RED="#f7768e"
%hidden AMBER="#e0af68"
%hidden GREEN="#9ece6a"
%hidden CYAN="#7dcfff"

set -g status-style "bg=$BG,fg=$FG"
set -g status-left "#[fg=$BG,bg=$PURPLE,bold]  #S #[fg=$PURPLE,bg=$BG]"
set -g status-left-length 30
set -g status-right "#[fg=$DIM]#{?client_prefix,#[fg=$RED]PREFIX ,}#[fg=$RED,bold]#(~/.claude/cc-sessions.sh --count) #[fg=$BLUE]#(tmux ls | wc -l | tr -d ' ') sess #[fg=$DIM]%H:%M "

# glyphs carry the state by SHAPE, not just hue: ▲ blocked / ○ idle / ● working / ✓ done
setw -g window-status-format "#[fg=$DIM] #I #W#{?#{==:#{@cc_state},done}, #[fg=$GREEN]✓,}#{?#{==:#{@cc_state},needs_me}, #[fg=$RED,bold]▲,}#{?#{==:#{@cc_state},idle}, #[fg=$AMBER]○,}#{?#{==:#{@cc_state},working}, #[fg=$BLUE]●,}#{?@cc_relay, #[fg=$CYAN]✉#{@cc_relay},} "
setw -g window-status-current-format "#[fg=$BG,bg=$BLUE,bold] #I #W#{?#{==:#{@cc_state},needs_me}, ▲,}#{?#{==:#{@cc_state},done}, ✓,}#{?#{==:#{@cc_state},working}, ●,}#{?#{==:#{@cc_state},idle}, ○,}#{?@cc_relay, ✉#{@cc_relay},} #[fg=$BLUE,bg=$BG]"

# pane borders label themselves — a tiled window is readable without peeking.
# Only turned on when a window actually has >1 pane, so single-pane agent
# sessions don't lose a row to a redundant header.
set -g pane-border-status off
set -g pane-border-style "fg=#3b4261"
set -g pane-active-border-style "fg=$BLUE"
# claude reports its VERSION as pane_current_command (shows "2.1.222"), so a
# command that starts with a digit falls back to pane_title, which Claude Code
# sets to spinner + task summary — the label that actually identifies the pane.
set -g pane-border-format "#[fg=$DIM]─ #{?pane_active,#[fg=$BLUE#,bold],#[fg=$DIM]}#{pane_index} #{?#{m/r:^[0-9],#{pane_current_command}},#{pane_title},#{pane_current_command}}#[nobold]#{?#{==:#{@cc_state},needs_me}, #[fg=$RED#,bold]▲ blocked,}#{?#{==:#{@cc_state},working}, #[fg=$BLUE]● working,}#{?#{==:#{@cc_state},idle}, #[fg=$AMBER]○ idle,}#{?#{==:#{@cc_state},done}, #[fg=$GREEN]✓ done,} #[fg=$DIM]"
set-hook -g window-layout-changed 'if -F "#{>:#{window_panes},1}" "setw pane-border-status top" "setw pane-border-status off"'

# hotkey hint strip (second status line)
set -g status 2
set -g status-format[1] "#[align=centre,bg=$BG]#[fg=$DIM]⌘a #[fg=$PURPLE]j#[fg=$FG] jump   #[fg=$DIM]⌘a #[fg=$PURPLE]g#[fg=$FG] conductor   #[fg=$DIM]⌘a #[fg=$PURPLE]s#[fg=$FG] log   #[fg=$DIM]⌘a #[fg=$PURPLE]N#[fg=$FG] new   #[fg=$DIM]⌘a #[fg=$PURPLE]c#[fg=$FG] window   #[fg=$DIM]⌘a #[fg=$PURPLE]r#[fg=$FG] reload   #[fg=$DIM]⌘a #[fg=$PURPLE]?#[fg=$FG] all keys"

setw -g monitor-activity on
set  -g visual-activity off
setw -g window-status-activity-style "fg=$AMBER,bold"

# clear the attention + relay flags once YOU focus the window
set-hook -g pane-focus-in 'set -uw @cc_state'
set-hook -ga pane-focus-in 'set -uw @cc_relay'

# floating session switcher — attention-first, state glyphs, live preview (prefix + j)
bind j display-popup -E -w 85% -h 80% "zsh -ic ccs"

# conductor mirror focus — pick which session the mirror pane shows (prefix + f)
bind f display-popup -E -w 85% -h 80% "zsh -ic ccf"

# peek the server log without leaving the agent (prefix + s)
bind s display-popup -E -w 80% -h 70% "tmux capture-pane -ep -t '#S:server' -S -200 | less -R +G"

# quick new project session (prefix + N) — fuzzy dir picker (suggestions + free-typed path), runs ccp
bind N display-popup -E -w 70% -h 60% "zsh -ic ccnew"

# the Conductor — GO THERE in this client (prefix + g)
#
# This was a display-popup for three days and it was the whole bug. The popup
# is its own client at 85% of the window (67 cols in an 82-col terminal), and
# cockpit-home renders the chat/project split into whatever container it is
# given — so the front door handed the layout a box it was never sized for and
# the operator got a 19-column chat, three times. switch-client puts them on the
# conductor session in their REAL window at its real size.
#
# Order matters and cost a debugging round: an unattached session's window is
# 80 columns wide until a client lands on it, so building BEFORE the switch
# measures the wrong window and refuses to split even a 140-column terminal.
# Create, switch, then build — each run-shell is synchronous, so by the time
# --build runs the client is on the session and the width is real.
# switch-client with no -c targets the client that pressed the key.
#
# stdout is discarded on purpose: tmux paints run-shell output over the pane it
# ran from, which here is claude's own TUI. The one-line version of anything
# worth saying goes to the status line via display-message instead.
bind g run-shell "zsh -ic cccond_ensure" \; switch-client -t '=conductor' \; run-shell "cockpit-home --build >/dev/null"

# a read-only GLANCE at the cockpit (prefix + G) — deliberately not a second
# way into the Conductor. No attach, nothing to type into, nothing that renders
# the home layout: q closes it and you are back where you were.
bind G display-popup -E -w 85% -h 80% "zsh -ic 'cockpit-status; printf \"\\n── ledger ──\\n\"; cat \"\${CC_COCKPIT_STATE:-\$HOME/.cockpit}/ledger.md\" 2>/dev/null' | less -R"

bind r source-file ~/.tmux.conf \; display "reloaded"
# <<< cc-cockpit <<<
TMUXEOF

# ---- 3. shell functions ($RC) ---------------------------------------------
echo "updating $RC"
backup "$RC"
strip_block "$RC" || exit 1
cat >> "$RC" <<'RCEOF'
# >>> cc-cockpit >>>
# ccp [dir] — create or resume a project session (agent + server windows)
ccp() {
  local dir name; dir="${1:-$PWD}"; dir="${dir/#\~/$HOME}"
  dir="$(cd "$dir" 2>/dev/null && pwd)" || { echo "no such dir: $1"; return 1; }
  name="$(basename "$dir" | tr -c 'a-zA-Z0-9_' '-' | sed 's/-*$//')"
  if tmux has-session -t "=$name" 2>/dev/null; then
    [ -n "$TMUX" ] && tmux switch-client -t "$name" || tmux attach -t "$name"; return
  fi
  # launch claude INSIDE an interactive shell (full env, no send-keys race); drop to shell on exit
  tmux new-session -d -s "$name" -c "$dir" -n agent -e "CC_CMD=${CC_CMD:-claude}" \
    "${SHELL:-/bin/zsh} -ic 'eval \$CC_CMD; exec ${SHELL:-/bin/zsh}'"
  tmux new-window    -t "$name" -c "$dir" -n server
  tmux select-window -t "$name:agent"
  [ -n "$TMUX" ] && tmux switch-client -t "$name" || tmux attach -t "$name"
}

# ccw <branch> — git worktree + its own session (parallel work, same repo)
ccw() {
  local branch="$1"; [ -z "$branch" ] && { echo "usage: ccw <branch>"; return 1; }
  local root; root="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "not a git repo"; return 1; }
  local wt="${root}-${branch}"
  git worktree add "$wt" -b "$branch" 2>/dev/null || git worktree add "$wt" "$branch"
  ccp "$wt"
}

# ccs — fuzzy session switcher, attention-first with state glyphs (also prefix+j)
ccs() {
  local line s
  line=$(~/.claude/cc-sessions.sh \
    | fzf --ansi --reverse --border=rounded --margin=1 --info=inline \
          --prompt='  jump > ' --header='enter: switch   ctrl-x: kill' \
          --delimiter=$'\t' --with-nth=2 --nth=2 \
          --preview='tmux capture-pane -ep -t "$(printf "%s" {} | cut -f1):agent" | tail -50' \
          --preview-window=right:60% \
          --bind='ctrl-x:execute-silent(tmux kill-session -t "$(printf "%s" {} | cut -f1)")+reload(~/.claude/cc-sessions.sh)') || return
  s=$(printf '%s' "$line" | cut -f1)
  [ -n "$s" ] || return
  [ -n "$TMUX" ] && tmux switch-client -t "$s" || tmux attach -t "$s"
}

# ccf — pick which session the Conductor's mirror pane shows (also prefix+f)
# read-only: writes the focus file via cockpit-focus; nothing switches or moves
ccf() {
  local line s
  # the Conductor is filtered out of the list, not just rejected on pick: the
  # main pane attaches what this sets, and attaching the Conductor to itself
  # collapsed the whole session to 1x1 on 2026-08-13. cockpit-focus refuses it
  # too — this is so the option is never on screen to begin with.
  line=$(~/.claude/cc-sessions.sh | grep -v $'^conductor\t' \
    | fzf --ansi --reverse --border=rounded --margin=1 --info=inline \
          --prompt='  focus > ' --header='enter: mirror this session beside the Conductor' \
          --delimiter=$'\t' --with-nth=2 --nth=2 \
          --preview='tmux capture-pane -ep -t "$(printf "%s" {} | cut -f1):agent" | tail -50' \
          --preview-window=right:60%) || return
  s=$(printf '%s' "$line" | cut -f1)
  [ -n "$s" ] && cockpit-focus "$s"
}

# ccnew — pick/type a project dir with fuzzy suggestions, then ccp into it (prefix+N)
ccnew() {
  local d
  d=$( { zoxide query -l 2>/dev/null; fd -Hi -t d -d 3 . ~/workspace 2>/dev/null; } \
        | awk '!seen[$0]++' \
        | fzf --print-query --prompt='  new project > ' --layout=reverse \
              --border=rounded --margin=1 --info=inline \
              --header='enter: open — pick a suggestion or type a new path' \
        | tail -1 )
  [ -n "$d" ] && ccp "$d"
}

# yolo — claude with permissions skipped; ccpy — ccp variant that launches it
alias yolo='claude --dangerously-skip-permissions'
ccpy() { CC_CMD='claude --dangerously-skip-permissions' ccp "$@"; }

# Where this repo lives, for the helpers below. Substituted at install time.
export CC_COCKPIT_REPO="__CC_COCKPIT_REPO__"

# `ccweb` LIVED HERE AND WAS DELETED ON 2026-08-25 because it had stopped
# working and said nothing. It ran `python3 $CC_COCKPIT_REPO/web/server.py`;
# there is no web/server.py in this repo and has not been since the daemon
# started serving the UI itself. Every install since then has put a shell
# function into somebody's profile whose only behaviour is a Python file-not-
# found. The GUI is stemd's, on 7431 — `stemd --status` says whether it is up
# and on which address.

# cccond_ensure — make sure the Conductor session exists and its home layout is
# built, WITHOUT moving any client. prefix+g calls this and then does its own
# switch-client, so the two jobs stay separate: this one is about the session,
# the binding is about where the operator is looking.
cccond_ensure() {
  # THE CONDUCTOR OPENS WHERE ITS CHARTER IS. `stem-install` renders
  # charters/director.md to $CC_COCKPIT_STATE/director/CLAUDE.md, and Claude
  # Code loads a CLAUDE.md from its working directory — so that directory IS how
  # the charter reaches the session. There is no other mechanism.
  #
  # This said "${CC_COCKPIT_REPO:-}/conductor", which was right in the pre-split
  # repo and has pointed at nothing since; the `[ -d ]` fallback then quietly
  # opened the Conductor in $HOME. Measured 2026-08-25: the rendered charter is
  # 25,662 bytes at ~/.cockpit/director/CLAUDE.md, `stem-install --drift` says
  # "matches", and the live conductor session's cwd is ~/workspace, which has
  # neither a CLAUDE.md nor an AGENTS.md. A session started this way runs with
  # no charter file at all, and nothing anywhere says so.
  local dir="${CC_COCKPIT_STATE:-$HOME/.cockpit}/director"
  [ -d "$dir" ] || dir="$HOME"
  if ! tmux has-session -t '=conductor' 2>/dev/null; then
    tmux new-session -d -s conductor -c "$dir" -n agent \
      -e "CC_CMD=claude --model opus --dangerously-skip-permissions" \
      "${SHELL:-/bin/zsh} -ic 'eval \$CC_CMD; exec ${SHELL:-/bin/zsh}'"
  fi
  # The conductor is a place you go now, not an overlay, so it keeps its own
  # status line like every other session. (It was turned off when prefix+g was
  # a popup and the session was meant to read as a chat overlay — that reason
  # left with the popup.) Set every time, so a session created under the old
  # rule picks it up too.
  tmux set -t conductor status on 2>/dev/null
  # The Conductor must always track its client's size. `window-size manual`
  # freezes it — which is exactly what you reach for when recovering a session
  # that has collapsed, so it tends to be left behind after an incident. Frozen
  # at some past size, cockpit-home measures a window nobody is looking at and
  # builds the cramped split all over again. Clearing it every time costs
  # nothing when it was never set.
  tmux set-option -t conductor -u window-size 2>/dev/null
  # Deliberately NOT building the layout here. The window is 80 columns wide
  # until a client attaches, so a build at this point measures a size nobody is
  # looking at. Whoever moves a client onto the session builds afterwards:
  # prefix+g chains a --build after its switch-client, and cccond does it below.
}

# cccond — go to the Conductor (also prefix+g)
# one window named `agent`, cwd <repo>/conductor, running the same yolo claude as ccpy
cccond() {
  cccond_ensure
  if [ -n "$TMUX" ]; then
    tmux switch-client -t conductor && cockpit-home --build >/dev/null 2>&1
  else
    # `attach` blocks until detach, so the layout cannot be built after it from
    # here. client-attached fires once this terminal's real size is known, which
    # is the only moment the width is worth reading.
    tmux set-hook -t conductor client-attached 'run-shell "cockpit-home --build"' 2>/dev/null
    tmux attach -t conductor
  fi
}
# <<< cc-cockpit <<<
RCEOF

# substitute the repo-path placeholder (heredoc was single-quoted so it didn't expand)
subst_repo_path "$RC" "$SCRIPT_DIR" || exit 1

# ---- 4. merge hooks into ~/.claude/settings.json --------------------------
echo "merging hooks into $SETTINGS"
backup "$SETTINGS"
merge_hooks "$SETTINGS" || exit 1

# ---- 4b. Codex hooks, when codex is installed --------------------------------
# Not fatal: a Codex config this cannot parse is reported and left alone, and
# the Claude Code side above is already installed.
wire_codex "$BIN_DIR/stem-codex-hook" || echo "  ! Codex hooks not wired (see above); Claude Code hooks are installed"

# ---- done -----------------------------------------------------------------
# A SERVICE WE TOOK DOWN AND DID NOT PUT BACK IS A FAILED INSTALL, and it has
# to be the exit code that says so — the previous version printed one advisory
# line here and exited 0 with the daemon dead. The failure is reported at the
# end rather than at the point of failure on purpose: the rc block and the tmux
# conf still want writing, and aborting mid-way is how the plist-present /
# service-absent state got made in the first place.
if [ -n "$LAUNCHD_FAILED" ]; then
  echo
  echo "Brainstem install FAILED — these services are not running:"
  for svc in $LAUNCHD_FAILED; do echo "  - $svc"; done
  echo
  echo "Everything else (shell rc, tmux conf, hooks, helper links) was installed."
  echo "Re-run ./install.sh once the cause above is fixed; it is safe to repeat."
  exit 1
fi

echo
echo "Changed outside the repo by this run (backups beside each; ./install.sh --uninstall restores):"
echo "${RUN_CHANGES:-  (nothing)}"
cat <<DONE

Brainstem installed.
  source "$RC"           # or open a new shell
  tmux source-file ~/.tmux.conf   # if already in tmux
  ccp ~/path/to/project  # launch/resume a project (agent + server windows)
  stemd --status         # is the daemon up, and is it serving the GUI?
  cccond                 # the Conductor: the one session that watches all the others (also prefix+g)

The queue-orchestrator skill: $SKILL_STATUS
Hook events now land in $COCKPIT_STATE/events.jsonl; stemd nudges a live \`conductor\`
session to drain them whenever its composer is free. While one exists it curates the
desktop alerts instead of cc-flag.sh firing them directly.

Flow: ccp/prefix+N to start  ·  prefix+j (or ccs) to switch — rows show state + what each is doing  ·  prefix+s to peek server log
      prefix+g GOES TO the Conductor in this window (not a popup — the home layout needs the real width)  ·  prefix+G is a read-only glance (status + ledger)
Status glyphs: blue ● working · red ◌ needs you · amber ◌ idle · green ✓ done
Status bar shows red ⚑N when N other sessions are waiting on you.
Verify hooks fire:  run a task, then  tmux show-window-options @cc_state
DONE
