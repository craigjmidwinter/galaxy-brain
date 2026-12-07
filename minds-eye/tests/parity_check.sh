#!/bin/sh
# PARITY CHECK: hopping into an agent session via fab must give the same functionality as
# attaching to it directly with tmux.
#
# the operator's bar, verbatim: "what needs to be proven is that I am able to hop into a Claude code or
# codex session via fab and have the same level of functionality that I do currently."
#
# METHOD, and why it is shaped this way. Every probe runs TWICE against the SAME live Claude Code
# session: once driving it directly (the baseline — what they have today) and once driving it through
# a fab workspace pane, which is the hardest path because it stacks two tmux layers. A probe only
# counts as a parity failure when the two DISAGREE. That distinction matters: three of the first
# probes written here "failed" nested and failed identically direct — they were bad probes, not
# lost functionality, and reporting them would have been a false alarm.
#
# `fab agents` + Enter is deliberately NOT probed key-by-key. It ends in `exec tmux attach` /
# `switch-client`, so after the handoff there is no fab in the byte path at all and the client is
# the same client; there is nothing left that could differ. The nested workspace is where the
# risk actually lives, so that is what is measured.
#
# NEEDS: a real agent session (not a shell) named by $INNER, and a fab workspace named by
# $OUTER whose pane attaches to it. Run against throwaway sessions, never a live conversation:
# probes type into the prompt and interrupt generations.
#
# HARNESSES. Two kinds of probe live here and they are not interchangeable:
#
#   * AGNOSTIC probes measure tmux — typing arrives, arrows do not corrupt the line, colour
#     survives, resize propagates, the inner prefix passes through, detach preserves both
#     session and layout, no prefix collision. These read no TUI vocabulary and hold against
#     any harness.
#   * VOCABULARY probes read what the agent PRINTS — its mode names, its slash menu, its
#     history filter, its interrupt notice, its paste and image markers. Every one of those
#     strings is Claude Code's. Pointed at another harness they would report BROKEN for a
#     harness that never had that string, which is exactly the "bad probe, not lost
#     functionality" false alarm this file was rewritten once to avoid.
#
# So the vocabulary lives in a per-harness profile below, selected by $HARNESS. An EMPTY
# pattern means UNMEASURED for that harness: the probe is skipped and counted as unmeasured,
# never as passed and never as broken. Filling a profile in is a MEASUREMENT job — capture the
# strings from a real session of that harness and paste what you saw. Never guess them. The
# fleet has already shipped one classifier bug from a guessed marker, and Codex's working
# marker collides with Claude's `esc to interrupt` while every other state differs, so the
# Claude column is evidence for nothing in the Codex one.
set -u
INNER=${INNER:-zz-parity}
OUTER=${OUTER:-zz-ws}
HARNESS=${HARNESS:-claude}

case $HARNESS in
claude)
    V_MODES='(manual mode|accept edits|plan mode|auto mode|bypass permissions)'
    # Match the menu's SHAPE (a `/command` entry at the left margin), not a list of built-in
    # names: the visible slice is whatever commands and plugins this install happens to have.
    V_SLASH='^ *–*/[a-z][a-z0-9-]+ '
    V_HISTORY='Filter history|to nav'
    V_INTERRUPT='Interrupted'
    V_PASTE='\[Pasted text #[0-9]+ \+'
    V_PASTE_LITERAL=''
    V_IMAGE='\[Image #[0-9]+\]'
    # What a BARE composer looks like, so the script can verify it cleared instead of assuming.
    V_IDLE='^ *[❯>] *$'
    ;;
codex)
    # MEASURED 2026-08-24 against a disposable `codex-cli 0.149.0` session (gpt-5.6-sol),
    # by capturing the pane after each keystroke. Every string below was seen; none is inferred
    # from the Claude column.
    #
    #   shift+tab   cycles Default <-> Plan. The footer shows `Plan mode (shift+tab to cycle)`
    #               on the right and shows NOTHING in the default mode, so the before/after
    #               comparison is "" vs the plan string — which is still a change, and still
    #               proof the keystroke reached the agent.
    #   /           `  /model         choose what model and reasoning effort to use` — the same
    #               left-margin shape as Claude's menu, verified rather than assumed.
    #   ctrl+r      `reverse-i-search:` (Claude prints `Filter history` / `to nav`).
    #   Esc         `■ Conversation interrupted - tell the model what to do differently.`
    #   ctrl+v      `[Image #1]` — the same marker Claude uses, verified. Codex reads the system
    #               clipboard exactly as Claude does; a failed read says
    #               `Failed to paste image: no image on clipboard`, which is how we know the
    #               path exists at all.
    V_MODES='[A-Z][a-z]+ mode \(shift\+tab to cycle\)'
    V_SLASH='^ *–*/[a-z][a-z0-9-]+ '
    V_HISTORY='reverse-i-search:'
    V_INTERRUPT='Conversation interrupted'
    V_IMAGE='\[Image #[0-9]+\]'
    # PASTE IS A GENUINE BEHAVIOURAL DIFFERENCE, not a missing string. Claude COLLAPSES a
    # multi-line paste to `[Pasted text #N +…]`; Codex renders the lines literally into the
    # composer. There is no marker to grep, so the assertion changes shape: the last pasted
    # line must be sitting in the composer, which proves the paste arrived as one paste rather
    # than as three submissions. Empty V_PASTE selects that path.
    V_PASTE=''
    V_PASTE_LITERAL='gamma'
    # Codex shows its placeholder when the composer is empty; anything typed replaces it.
    V_IDLE='Ask Codex to do anything'
    ;;
*)
    echo "unknown HARNESS: $HARNESS (claude|codex)" 1>&2; exit 2 ;;
esac

pass=0; fail=0; gap=0; unmeasured=0
ok()   { pass=$((pass+1)); printf '  PARITY   %s\n' "$1"; }
bad()  { fail=$((fail+1)); printf '  BROKEN   %s\n' "$1"; }
note() { gap=$((gap+1));   printf '  SAME     %s\n' "$1"; }
skip() { unmeasured=$((unmeasured+1)); printf '  UNMEASURED  %s\n' "$1"; }

# RESOLVE THE AGENT PANE ONCE, BY ID, FROM ITS OWN PROVENANCE — never by session name.
# `capture-pane -t $INNER` reads whatever window is ACTIVE in that session, and the moment eye
# borrows the agent pane the active window is the leftover one. Every probe would then have been
# reading a shell and comparing it against itself. eye stamps its home-session option on the pane
# it moved (CONTRACT §2.4), which is the authoritative answer to "where did this conversation
# go" — so ask that, and fall back to the session's own pane when nothing is borrowed.
#
# BOTH NAMESPACES, CURRENT FIRST — the same read order the code uses during the `@perch` ->
# `@mindseye` migration. This harness read ONLY `@perch-home-session`, which works today
# because step 1 writes both; at step 2, when the legacy write stops, it would have quietly
# stopped finding borrowed panes and fallen back to the session's leftover window — i.e. gone
# back to comparing a shell against itself, and reported parity while doing it.
#
# `|`-separated and `-F '|'`, NOT whitespace: an unset tmux option prints as an empty string, and
# awk's default field splitting collapses the run of spaces around it, so an absent current name
# would silently shift the legacy value into `$2`. That happens to give the right answer here and
# would stop doing so the first time a third field is added.
inner_pane() {
    tmux list-panes -a \
        -F '#{pane_id}|#{@mindseye-home-session}|#{@perch-home-session}' 2>/dev/null \
      | awk -F '|' -v s="$INNER" '$2 == s || ($2 == "" && $3 == s) {print $1; exit}'
}
INNER_PANE=$(inner_pane)
[ -n "$INNER_PANE" ] || INNER_PANE=$(tmux list-panes -t $INNER -F '#{pane_id}' 2>/dev/null | head -1)
[ -n "$INNER_PANE" ] || { echo "parity: cannot find a pane for INNER=$INNER" 1>&2; exit 2; }
echo "inner pane: $INNER_PANE   workspace: $OUTER   harness: $HARNESS"

cap()   { tmux capture-pane -p -t "$INNER_PANE"; }
mode()  { cap | grep -oE "$V_MODES" | tail -1; }
# CLEAR THE COMPOSER, THEN CHECK THAT IT CLEARED. The old version fired C-e/C-u and hoped.
# Measured 2026-08-24: under Codex a `/` left over from a dismissed menu SURVIVES ctrl+u, so the
# next probe typed `//`, the menu-shape pattern did not match, and the probe "failed" — whichever
# of the two §5.2 runs happened to go second. An uncleared composer does not produce a wrong
# answer here; it produces a CONFIDENT wrong answer, which is worse. So: Escape any overlay,
# kill the line, and look. Returns non-zero if the composer could not be cleared, and the caller
# reports the probe as unmeasured rather than grading it.
clear_prompt() {
    _c=0
    while [ $_c -lt 6 ]; do
        tmux send-keys -t "$1" Escape 2>/dev/null; sleep 0.3
        tmux send-keys -t "$1" C-e 2>/dev/null; sleep 0.2
        tmux send-keys -t "$1" C-u 2>/dev/null; sleep 0.5
        cap | grep -qE "$V_IDLE" && return 0
        _c=$((_c + 1))
    done
    return 1
}
probe() { tmux send-keys -t "$1" "$2"; sleep "${3:-1.2}"; }

# ----- §5.2, IMPLEMENTED RATHER THAN DESCRIBED -------------------------------
#
# PARITY.md has always said: "Every probe runs TWICE against the same live session: once driving
# it directly (the baseline — what the operator has today) and once through the workspace. A
# probe counts as a failure only when the two DISAGREE." That was a description of what a HUMAN
# was expected to do afterwards. The script asserted the nested result alone and printed BROKEN,
# so every BROKEN needed someone to go and run the baseline by hand before it meant anything —
# and on 2026-08-24 three of them did, and all three turned out not to be parity failures.
#
# `both` runs the probe against the workspace and then against the agent pane directly, and
# grades the PAIR:
#
#     agree, both worked     -> PARITY   the nest changed nothing
#     agree, both failed     -> SAME     the probe or the environment, NOT the nest (§5.2)
#     disagree               -> BROKEN   the nest lost something. This is the only real failure.
#
# A probe function takes the target as $1 and returns 0 for "worked".
both() {
    _name=$1; _fn=$2
    if ! clear_prompt "$OUTER"; then
        skip "$_name — the composer would not clear, so neither run could be trusted"
        return
    fi
    if "$_fn" "$OUTER"; then _nested=yes; else _nested=no; fi
    if ! clear_prompt "$OUTER"; then
        skip "$_name — the composer would not clear between the two runs"
        return
    fi
    if "$_fn" "$INNER_PANE"; then _direct=yes; else _direct=no; fi
    clear_prompt "$OUTER" || true
    if [ "$_nested" = "$_direct" ]; then
        if [ "$_nested" = yes ]; then
            ok "$_name"
        else
            note "$_name — fails IDENTICALLY on a direct attach, so the nest lost nothing (§5.2)"
        fi
        return
    fi
    # THEY DISAGREE — WHICH IS THE ONLY INTERESTING CASE, SO EARN IT BEFORE REPORTING IT.
    # Some probes are order-sensitive: a TUI that has just shown its slash menu may decline to
    # redraw it a second time within a few seconds, so whichever run went second "fails" and the
    # verdict follows the ORDER rather than the nesting. Measured 2026-08-24: reversing the order
    # reversed the verdict exactly. A result that depends on which half ran first is not a
    # measurement, so run the pair again the other way round and only call it BROKEN if the
    # disagreement survives.
    clear_prompt "$OUTER" || true
    if "$_fn" "$INNER_PANE"; then _direct2=yes; else _direct2=no; fi
    clear_prompt "$OUTER" || true
    if "$_fn" "$OUTER"; then _nested2=yes; else _nested2=no; fi
    clear_prompt "$OUTER" || true
    if [ "$_nested2" = "$_nested" ] && [ "$_direct2" = "$_direct" ]; then
        bad "$_name (through the workspace: $_nested, direct: $_direct — both orders)"
    else
        skip "$_name — the verdict follows RUN ORDER, not the nest (workspace/direct was \
$_nested/$_direct, reversed it was $_nested2/$_direct2). Not a measurement."
    fi
}

echo "=== keystrokes and modifiers ==="

p_modes() {
    _b=$(mode); probe "$1" BTab; _a=$(mode)
    [ "$_b" != "$_a" ]
}
p_typing() {
    probe "$1" "parity-typing-probe"
    cap | grep -q 'parity-typing-probe'
}
p_arrows() {
    probe "$1" "parity-arrow-probe"
    probe "$1" Left; probe "$1" Left
    cap | grep -q 'parity-arrow-probe'
}
# ctrl+u USED TO ASSERT NOTHING: it typed the keystroke and printed PARITY unconditionally, a
# guaranteed pass inside an acceptance suite. Type something, kill it, require it to be GONE.
p_killline() {
    probe "$1" "parity-killme-probe"
    probe "$1" C-u
    ! cap | grep -q 'parity-killme-probe'
}
p_slash() {
    probe "$1" "/" 2.5
    _r=1; cap | grep -qE "$V_SLASH" && _r=0
    probe "$1" Escape
    return $_r
}
p_history() {
    probe "$1" C-r 2.5
    _r=1; cap | grep -qiE "$V_HISTORY" && _r=0
    probe "$1" Escape
    return $_r
}
p_interrupt() {
    probe "$1" "list every integer from 1 to 5000, one per line, no commentary" 0.8
    probe "$1" Enter 3.5
    probe "$1" Escape 3
    cap | grep -qi "$V_INTERRUPT"
}

if [ -n "$V_MODES" ]; then both "shift+tab cycles modes" p_modes
else skip "shift+tab mode cycling — no observed $HARNESS mode vocabulary"; fi

both "plain typing reaches the prompt" p_typing
both "arrow keys do not corrupt the line" p_arrows
both "ctrl+u (line kill) reaches the agent's own line editing" p_killline

if [ -n "$V_SLASH" ]; then both "slash-command menu renders" p_slash
else skip "slash-command menu — no observed $HARNESS menu shape"; fi

if [ -n "$V_HISTORY" ]; then both "ctrl+r opens the history filter" p_history
else skip "ctrl+r history filter — no observed $HARNESS history vocabulary"; fi

echo "=== interrupt ==="
if [ -n "$V_INTERRUPT" ]; then both "Esc interrupts a running generation" p_interrupt
else skip "Esc interrupting a generation — no observed $HARNESS interrupt notice"; fi

# THE PROBES BELOW ARE DELIBERATELY ONE-WAY. Colour survival, resize propagation, detach, the
# prefix split and the hop keys are properties OF THE NEST — there is no "direct" version of
# them to compare against, because without a workspace they do not exist. §5.2 applies to probes
# that ask "did the nest lose something the operator has today"; these ask "did the nest build
# itself correctly", which has one answer.
echo "=== rendering (one-way: properties of the nest itself) ==="
tmux capture-pane -p -e -t "$INNER_PANE" | grep -q $'\033\[' \
  && ok "colour/SGR sequences survive the nest" || bad "colour lost"

# SAVE THE WINDOW SIZE, NOT A PANE'S. This probe used to read `#{pane_width}` of $OUTER and
# then hand that number back to `resize-window -x`. A workspace is always split, so the pane is
# narrower than the window — and the "restore" shrank the workspace instead of restoring it.
# Measured 2026-08-24: a 200-column workspace came back as FIVE columns, and every probe after
# this point failed for want of room to draw. PARITY.md already recorded two probes "failing"
# at 19 columns and treated it as a quirk of the panel size; this was the cause. Restore what
# was actually saved, and put the height back too rather than assuming it was 30.
w=$(tmux display-message -p -t $OUTER '#{window_width}')
hgt=$(tmux display-message -p -t $OUTER '#{window_height}')
tmux resize-window -t $OUTER -x 90 -y 30 2>/dev/null; sleep 2
iw=$(tmux display-message -p -t "$INNER_PANE" '#{window_width}')
[ "$iw" = "90" ] && ok "resize propagates and the agent reflows (inner now ${iw})" \
                 || bad "resize did not propagate (inner ${iw})"
tmux resize-window -t $OUTER -x "$w" -y "$hgt" 2>/dev/null; sleep 1
rw=$(tmux display-message -p -t $OUTER '#{window_width}')
[ "$rw" = "$w" ] && ok "the workspace is the size it started at (${rw} cols)" \
                 || bad "resize probe left the workspace at ${rw} cols, not ${w}"

echo "=== paste (one-way: driven at the workspace pane) ==="
clear_prompt $OUTER
# NOT `list-panes | head -1`. That is pane 0 of the workspace — the navigator — so this probe
# used to paste into the wrong pane entirely and then read the agent's pane for a marker that
# was never going to be there. Paste into the pane the conversation is actually in.
P="$INNER_PANE"
printf 'alpha\nbeta\ngamma\n' | tmux load-buffer -
if [ -n "$V_PASTE" ]; then
    tmux paste-buffer -p -t "$P"; sleep 2
    cap | grep -qE "$V_PASTE" \
      && ok "multi-line bracketed paste arrives as ONE paste" || bad "bracketed paste split into lines"
elif [ -n "$V_PASTE_LITERAL" ]; then
    # The harness renders the paste literally instead of collapsing it. One paste is proven by
    # the LAST pasted line sitting in the composer: three submissions would have sent the first
    # line and left the prompt showing something else entirely.
    tmux paste-buffer -p -t "$P"; sleep 2
    cap | grep -q "$V_PASTE_LITERAL" \
      && ok "multi-line bracketed paste arrives as ONE paste (rendered literally)" \
      || bad "bracketed paste split into lines"
else
    skip "bracketed paste as ONE paste — no observed $HARNESS paste behaviour"
fi

clear_prompt $OUTER
# IMAGE PASTE — named explicitly: "his screenshots go into sessions constantly". Claude Code
# reads the SYSTEM CLIPBOARD on ctrl+v rather than receiving the image as a terminal escape
# sequence, so the only thing that has to survive the nest is the keystroke.
if [ -n "$V_IMAGE" ] && [ -f /tmp/zz-probe.png ] && command -v osascript >/dev/null 2>&1; then
    osascript -e 'set the clipboard to (read (POSIX file "/tmp/zz-probe.png") as «class PNGf»)' \
        >/dev/null 2>&1
    probe $OUTER C-v 2.5
    cap | grep -qE "$V_IMAGE" \
      && ok "image paste (ctrl+v from the clipboard) reaches the agent" \
      || bad "image paste did not arrive"
    clear_prompt $OUTER
elif [ -z "$V_IMAGE" ]; then
    skip "image paste — no observed $HARNESS image marker"
fi

echo "=== the inner session's own tmux is still reachable ==="
# ASK THE INNER SESSION WHAT ITS PREFIX IS. This probe used to send a hardcoded C-a, which is
# the fleet's convention and not a fact about an arbitrary session: pointed at a session still
# on tmux's default C-b it reported the prefix "swallowed" when nothing had swallowed anything.
ip=$(tmux show-options -t $INNER prefix 2>/dev/null | awk '{print $2}')
[ -n "$ip" ] || ip=$(tmux show-options -g prefix 2>/dev/null | awk '{print $2}')
p_innerprefix() {
    tmux send-keys -t "$1" "$ip" 2>/dev/null; sleep 0.4
    tmux send-keys -t "$1" '[' 2>/dev/null; sleep 1.2
    _r=1
    [ "$(tmux display-message -p -t "$INNER_PANE" '#{pane_in_mode}')" = "1" ] && _r=0
    tmux send-keys -t "$1" q 2>/dev/null; sleep 0.6
    return $_r
}
if [ -z "$ip" ] || [ "$ip" = "None" ]; then
    skip "inner prefix passthrough — $INNER has no prefix set to test with"
else
    # THIS IS A §5.2 PROBE, NOT A ONE-WAY ONE. "The inner session's own tmux is still reachable"
    # is a claim about the operator losing something, so it needs the direct baseline like the
    # rest — measured 2026-08-24, it fails identically direct, which is a SAME and not a BROKEN.
    both "inner prefix ($ip) passes through (copy mode entered)" p_innerprefix
fi

echo "=== detach ==="
before=$(tmux list-panes -t $OUTER 2>/dev/null | wc -l | tr -d ' ')
tmux send-keys -t $OUTER C-a 2>/dev/null; sleep 0.4
tmux send-keys -t $OUTER d 2>/dev/null; sleep 2.5
after=$(tmux list-panes -t $OUTER 2>/dev/null | wc -l | tr -d ' ')
tmux has-session -t $INNER 2>/dev/null \
  && ok "detach leaves the agent session ALIVE" || bad "detach killed the agent session"
[ "$before" = "$after" ] \
  && ok "detach leaves the workspace layout intact ($after panes)" \
  || bad "detach destroyed panes ($before -> $after)"
tmux send-keys -t $OUTER Enter 2>/dev/null; sleep 2.5

echo "=== prefix collision ==="
g=$(tmux show-options -g prefix | awk '{print $2}')
w=$(tmux show-options -t $OUTER prefix | awk '{print $2}')
[ "$g" != "$w" ] && ok "workspace prefix ($w) differs from the operator's ($g)" \
                 || bad "PREFIX COLLISION: both are $g"
[ "$(tmux list-keys -T root 2>/dev/null | grep -cE 'M-\]|M-\[')" = "0" ] \
  && ok "hop keys are session-local, global root table untouched" \
  || bad "hop keys leaked into the server-global root table"

echo
echo "=== KNOWN, AND THE SAME AS A DIRECT ATTACH (not fab's doing) ==="
h=$(tmux display-message -p -t "$INNER_PANE" '#{history_size}')
note "no tmux scrollback ($h lines): the agent runs on the alternate screen, so tmux has"
note "     nothing to scroll back through — identical when attached directly. Use the agent's"
note "     own scrolling, or ctrl+r for history."
note "allow-passthrough is off on this server: terminal-native image protocols (iTerm inline,"
note "     kitty graphics) will not pass through tmux — but that is true of your current setup"
note "     too, and Claude Code's image paste reads the system clipboard, which is unaffected."

echo
echo "harness: $HARNESS"
echo "$pass parity checks passed, $fail broken, $gap same-as-direct, $unmeasured unmeasured"
if [ "$gap" -gt 0 ]; then
    echo "  'same-as-direct' means the probe failed through the workspace AND failed identically"
    echo "  on a direct attach, so the nest lost nothing (§5.2). It is not a parity failure and"
    echo "  it is not a pass: it is usually a probe or an environment to fix."
fi
if [ "$unmeasured" -gt 0 ]; then
    echo "  'unmeasured' is a probe this run REFUSED to grade: either the $HARNESS profile has no"
    echo "  observed string for it, or the composer would not clear, or its verdict followed run"
    echo "  order rather than the nest. Each line above says which. None of them is a pass."
fi
[ "$fail" -eq 0 ] || exit 1
[ "$fail" = 0 ]
