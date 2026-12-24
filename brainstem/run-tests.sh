#!/bin/sh
# run-tests.sh — the whole suite, one command.
#
# Every tool in bin/ carries a hidden `--selftest`. They need no network and no
# tty, and they build their own fake tmux and temp state dir rather than
# touching yours. ONE EXCEPTION, named here because the README carried the
# blanket version of this sentence until an outside reviewer disproved it in
# five minutes: `stem-events --selftest` also replays ~/.cockpit/events.jsonl
# when it exists — read-only, cursor untouched, skipped without complaint when
# absent — because "the filter never hides an event the director classifies
# from" is only worth asserting against a real distribution.
#
# There has never been a way to run them all — you had to know the list and
# type it out, which meant in
# practice nobody ran the ones they were not already working on, and CI could
# not run any of them because CI cannot know the list either.
#
#   ./run-tests.sh          every tool, then the scene battery
#   ./run-tests.sh -q       only failures and the summary
#
# Exit status is 0 only if every tool passed. That is the contract CI depends
# on, and the reason this loop checks the exit code rather than grepping the
# output for "ok" — a tool that dies before printing anything must fail the
# run, and a grep for success text would read that silence as absence of
# failure.
#
# DISCOVERED, NOT LISTED. The tools are found by globbing bin/ and asking each
# executable whether it mentions `--selftest`, so a tool added tomorrow is
# covered tomorrow, and a tool renamed is still covered under its new name.
# A hardcoded list is a list that goes stale the first busy week.

set -u

cd "$(dirname "$0")" || exit 1

quiet=0
[ "${1:-}" = "-q" ] && quiet=1

# WINDOWS DOES NOT RUN install.sh. Git Bash running the POSIX installer is not a supported Windows path
# (a maintainer's ruling, Windows tier 0 row 2): Windows installs with the three native install.ps1 scripts,
# and tools/check_install_ps1.ps1 tests those on the Windows CI cell. So the install.sh check entries
# are SKIPPED here, by name and counted, and the coverage guard below counts a skip as covered.
ON_WINDOWS=0
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) ON_WINDOWS=1 ;; esac
skipped=0
skipped_names=""
skip_windows() {
    skipped=$((skipped + 1))
    skipped_names="$skipped_names $1"
    [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "$1" "SKIPPED on Windows (install.ps1 is the Windows path)"
}

pass=0
fail=0
failed=""

# WHERE tools/ LIVES. Beside this script in the brainstem repository; at the
# repository ROOT once brainstem is a layer of the galaxy-brain monorepo, where
# tools/ moved up (monorepo M3, break 1). Without this the three tools suites were
# silently skipped there, and the count guard caught it: 42 ran, 45 claimed.
TOOLS=tools
if [ ! -d tools ] && [ -f ../tools/boundaries.py ]; then TOOLS=../tools; fi

# WHICH CONTROL TRANSPORT THIS RUN EXERCISED — printed first and last, so a
# receipt can be CHECKED rather than trusted. A log from a STEM_TRANSPORT=tcp run
# (the Windows control path) used to be indistinguishable from a unix one
# (a maintainer, 2026-09-27). Resolved by the same _stem.control_transport() every
# client uses, never re-derived here.
transport=$(python3 -c 'import sys; sys.path.insert(0, "bin"); import _stem as C; print(C.control_transport())' 2>/dev/null || echo unknown)
if [ -n "${STEM_TRANSPORT:-}" ]; then
    transport_note="$transport (forced by STEM_TRANSPORT=$STEM_TRANSPORT)"
else
    transport_note="$transport"
fi
echo "run-tests: $(python3 --version 2>&1), control transport: $transport_note"

# THE bin/ SELFTESTS RUN N AT A TIME. They were about 75% of the gb suite's wall time, run one after
# another, and each already builds its own fake tmux and temp state. tools/selftest_pool.py keeps the
# rules this loop had (the same discovery: executable, mentions --selftest, not a .py, not a shim
# symlink; the exit code decides, never the output) and adds three: each tool runs exactly once, each
# child has its own TMPDIR, and lines print in discovery order. -j 1, or STEM_TEST_JOBS=1, is serial.
# A tool that answers --selftest-parts (stemd, stem-hook) runs one job per part, printed as TOOL[PART];
# every listed part must run exactly once, and the tool still counts as ONE suite here and in README.
pool_out=$(mktemp "${TMPDIR:-/tmp}/run-tests-pool.XXXXXX")
pool_q=""
[ "$quiet" -eq 1 ] && pool_q="-q"
python3 tools/selftest_pool.py $pool_q > "$pool_out" 2>&1
pool_rc=$?
pool_line=$(grep '^selftest_pool: ran ' "$pool_out" | tail -1)
grep -v '^selftest_pool: ran ' "$pool_out"
rm -f "$pool_out"
if [ -z "$pool_line" ]; then
    fail=$((fail + 1))
    failed="$failed selftest-pool"
    printf '%-20s FAILED (the pool printed no summary line, rc %s)\n' "selftest-pool" "$pool_rc"
else
    pool_pass=$(printf '%s' "$pool_line" | sed 's/.* pass \([0-9]*\) .*/\1/')
    pool_fail=$(printf '%s' "$pool_line" | sed 's/.* fail \([0-9]*\) .*/\1/')
    pool_names=$(printf '%s' "$pool_line" | sed 's/.*failed: //')
    pass=$((pass + pool_pass))
    fail=$((fail + pool_fail))
    [ "$pool_names" = "-" ] || failed="$failed $pool_names"
    if [ "$pool_fail" -eq 0 ] && [ "$pool_rc" -ne 0 ]; then
        fail=$((fail + 1))
        failed="$failed selftest-pool"
        printf '%-20s FAILED (rc %s with no failed tool)\n' "selftest-pool" "$pool_rc"
    fi
fi
# The pool's own fault test: discovery, a failure, a silent crash, one TMPDIR each, -j 1 == -j 3.
out=$(python3 tools/selftest_pool.py --selftest 2>&1)
if [ $? -eq 0 ]; then
    pass=$((pass + 1))
    [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "selftest_pool" "$(printf '%s' "$out" | tail -1)"
else
    fail=$((fail + 1))
    failed="$failed selftest_pool"
    printf '%-20s FAILED\n' "selftest_pool"
    printf '%s\n' "$out" | sed 's/^/    /'
fi

# The scene battery is a second entry point on the same binary — it replays
# recorded fixtures rather than exercising the units — so it is run by name.
# It is the one thing here that cannot be discovered, because it is a flag and
# not a tool.
if [ -x bin/stemd ] && grep -q -- '--selftest-scenes' bin/stemd 2>/dev/null; then
    out=$(bin/stemd --selftest-scenes 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "stemd (scenes)" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed stemd-scenes"
        printf '%-20s FAILED\n' "stemd (scenes)"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# docs/CLI.md claims it is generated from each command's own --help and cannot
# drift. Nothing checked that, and on 2026-08-25 an outside acceptance run found
# it missing three commands this very loop had just exercised, while documenting
# a symlink as though it were a program. A promise nobody verifies is the same
# defect as a rule nobody enforces, so the promise is now a test.
# NOT EVERY FILE HERE IS REACHED BY A --selftest, and three were reached by
# nothing at all. The loop above globs bin/, and the modules under it are
# imported by a tool that has one — so a syntax error in `_stem_router.py` or
# `_stem_paint.py` fails the run already. Outside bin/ nothing does:
#
#   fixtures/capture.py        the tool that files evidence
#   fixtures/sample_cadence.py the tool that measures a pane
#   install.sh                 THE BOOTSTRAP A STRANGER RUNS FIRST
#
# The last one is the one that matters. It was edited five times on 2026-08-25
# and `bash -n` was run by hand each time, which is a habit rather than a
# mechanism — and a broken bootstrap is discovered by whoever is installing,
# which is the worst audience for it. This does not test what they DO; it
# proves they still parse, which is the floor and was unheld.
#
# capture.py and sample_cadence.py have since climbed off that floor — both
# have a --selftest of their own, run below — and install.sh has climbed part
# of the way: its skill-link logic is exercised by `--skill-check`, also below.
# Everything else it does still has parsing as its whole story, because the
# rest of it bootstraps launchd and rewrites $HOME.
syntax_ok=1
for f in fixtures/*.py docs/*.py; do
    [ -f "$f" ] || continue
    if ! out=$(python3 -c "import ast,io,sys; ast.parse(io.open(sys.argv[1],encoding='utf-8').read(), sys.argv[1])" "$f" 2>&1); then
        syntax_ok=0
        printf '%-20s FAILED\n' "syntax"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
done
if [ -f install.sh ] && ! out=$(bash -n install.sh 2>&1); then
    syntax_ok=0
    printf '%-20s FAILED\n' "syntax"
    printf '%s\n' "$out" | sed 's/^/    /'
fi
if [ "$syntax_ok" -eq 1 ]; then
    pass=$((pass + 1))
    [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "syntax" "install.sh + the helpers outside bin/ parse"
else
    fail=$((fail + 1))
    failed="$failed syntax"
fi

# The fixtures are EVIDENCE, and the manifest records a sha256 for each. Nothing
# compared them until 2026-08-25. The realistic threat is not vandalism: this
# project renames things, the captures are verbatim output from the era that
# used the old names, and a sweep tidying `cc-cockpit` out of a pane capture
# would be somebody being helpful while turning evidence into text written to
# agree with the classifier.
# THE WRITER AND THE CHECKER MUST AGREE. check_manifest.py verifies the
# fixtures; capture.py is the only thing that files them, and until 2026-08-25
# neither knew the other existed — `record` would write an entry with no
# provenance, which the checker rejects. Nothing failed, because every entry on
# disk happened to have one. This runs the round trip on a temp tree: file a
# fixture, then verify it. No tmux, no live bus, no real fixture touched.
# The sampler measures the number STALL_QUIET rests on, and it decided for
# itself which frames counted as a working turn: two substrings scanned over
# the whole pane. Measured against every pane fixture here, that disagreed with
# classify() on `unknown-bg-agents-typed-draft.txt` — a spinner footer reading `✻ Waiting
# for 2 background agents to finish`, with neither substring in it. It now asks
# the classifier, under the pane's own harness grammar, and this is the check
# that holds the two together.
# THE TWO PIPE FAILURES ARE MIRRORS AND BOTH WERE FOUND IN PRODUCTION.
# The writer half (tmux reports a pipe, nothing writes the file) needs a live
# tmux to induce, so fixtures/induce_pipe_break.py is run by hand. The reader
# half (the file grows, stemd stops reading it) needs neither tmux nor a fleet,
# so it runs here every time: it wedges a reader, asserts the daemon blames
# ITSELF rather than the session, and asserts the control — a genuinely silent
# pane — is still reported `stalled`. Without that control the fix would pass
# by having deleted the stall detector.
# A WEDGED SESSION CANNOT WRITE ITS OWN HANDOFF, so only an outside observer is
# left to notice — three sessions hit 97-100% context on 2026-08-27 and every
# one was found by a human. This backstop fires on a token nudge that vanished
# AND STAYED vanished, never on the disappearance: measured three minutes apart,
# a wedged session and a working one both showed pane=unknown with no note.
# Quiet cases asserted first, per docs/PROBES.md.
if [ -f fixtures/induce_wedge.py ]; then
    out=$(python3 fixtures/induce_wedge.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "wedge" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed wedge"
        printf '%-20s FAILED\n' "wedge"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# THE HEALTH CHECK MUST NOT CRY WOLF. Two shipped versions of it repaired idle
# panes on every cycle — seven sessions, indefinitely — which is how a real pipe
# failure becomes invisible. This asserts the quiet cases produce ZERO repairs
# before it asserts the broken one produces exactly one, in that order, because
# a monitor with false positives has negative value and not neutral value.
if [ -f fixtures/induce_pipe_thrash.py ]; then
    out=$(python3 fixtures/induce_pipe_thrash.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "pipe-thrash" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed pipe-thrash"
        printf '%-20s FAILED\n' "pipe-thrash"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# THE STALL VERDICT HAD NEVER BEEN CHECKED AGAINST A WEDGED SESSION. Every
# version of it was tuned by watching a HEALTHY fleet and moving a number, so
# "it stopped firing" and "it stopped working" were the same observation — six
# false positives on 2026-08-27, then two more that afternoon. This induces a
# real one on its own tmux server (private socket, own state home, never the
# live fleet) and runs the daemon's own reader and classifier over it, with two
# controls: a pane painting twice a second, and a pane that goes quiet past the
# threshold and COMES BACK. Costs ~35s and skips itself where tmux is absent.
if [ -f fixtures/induce_wedge_pane.py ]; then
    out=$(python3 fixtures/induce_wedge_pane.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "wedge-pane" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed wedge-pane"
        printf '%-20s FAILED\n' "wedge-pane"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

if [ -f fixtures/induce_reader_stall.py ]; then
    out=$(python3 fixtures/induce_reader_stall.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "reader-stall" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed reader-stall"
        printf '%-20s FAILED\n' "reader-stall"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# THE SECRETS-STORE PARTS THAT LIVE OUTSIDE bin/ — the two forced-command
# scripts the vault VM's restricted SSH keys run on fabric, and the syncer that
# runs ON the VM. They ship by copy, not on PATH, so the bin/ glob above cannot
# find them; each carries its own --selftest and this is the only thing that
# runs it. (secretsync's end-to-end half skips itself without `age`.)
for tool in deploy/secrets/fleet-secret-fetch deploy/secrets/fleet-secret-report secretsync/secretsync.py; do
    [ -f "$tool" ] || continue
    name=$(basename "$tool")
    out=$(python3 "$tool" --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "$name" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed $name"
        printf '%-20s FAILED\n' "$name"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
done

# install.sh is the bootstrap a stranger runs first, and most of it cannot be
# tested here: it bootstraps launchd agents and rewrites files in $HOME. Its
# skill-link block can, and that block had already gone wrong twice — first
# creating a dangling symlink and reporting it as linked, then, once guarded,
# DELETING the user's working link because it removed before it checked.
# `--skill-check` runs that logic in a temp tree: no $HOME, no launchctl.
# strip_block rewrites ~/.zshrc and ~/.tmux.conf — the two files in this
# installer's blast radius that belong most completely to the user. An opening
# marker with no closing one made it delete everything after that line, which
# is the shape an interrupted `cat >> "$RC"` leaves behind: an interrupted
# install became a delayed data loss on the next run.
if [ -f install.sh ] && [ "$ON_WINDOWS" = 1 ]; then
    skip_windows install-rc
elif [ -f install.sh ]; then
    out=$(bash install.sh --rc-check 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "install (rc)" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed install-rc"
        printf '%-20s FAILED\n' "install (rc)"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# The hook merge is the most dangerous thing the installer does: it rewrites
# ~/.claude/settings.json, a file it did not author, belonging to someone with
# their own hooks in it, and it is documented as safe to re-run. `--hooks-check`
# runs merge_hooks against a temp settings.json — foreign hooks survive, three
# runs leave one of ours per event, and the write goes via a temp so an
# interrupt cannot truncate the file Claude Code needs to start.
if [ -f install.sh ] && [ "$ON_WINDOWS" = 1 ]; then
    skip_windows install-hooks
elif [ -f install.sh ]; then
    out=$(bash install.sh --hooks-check 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "install (hooks)" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed install-hooks"
        printf '%-20s FAILED\n' "install (hooks)"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# A FINISHED TOOL THAT IS NOT ON PATH IS INDISTINGUISHABLE FROM ONE NOBODY
# BUILT. `stem-stop` shipped green on 2026-08-27 and answered `command -v`
# misses for half an hour, which was read — reasonably — as a missing build.
# Nothing had drifted: the link loop globs bin/* and would have caught it on its
# next run, and there was no next run because linking only happened inside a
# full install that restarts the daemon and rewrites two rc files.
#
# The absence WAS the finding, so it is a check now. It passes on a clone that
# has never installed (nothing to be inconsistent with) and fails only when this
# machine has links into this repo and a command is missing from them — the one
# state that can hide a finished tool.
if [ -f install.sh ] && [ "$ON_WINDOWS" = 1 ]; then
    skip_windows install-links
elif [ -f install.sh ]; then
    out=$(bash install.sh --link-check 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "install (links)" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed install-links"
        printf '%-20s FAILED\n' "install (links)"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

if [ -f install.sh ] && [ "$ON_WINDOWS" = 1 ]; then
    skip_windows install-skill
elif [ -f install.sh ]; then
    out=$(bash install.sh --skill-check 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "install (skill)" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed install-skill"
        printf '%-20s FAILED\n' "install (skill)"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# THE IMPORT-BOUNDARY GATE (monorepo M2). Its selftest builds a miniature
# three-layer tree, then injects every forbidden edge one at a time: non-zero,
# restore, green. The check over the REAL three layers needs all three checked
# out, which happens in the monorepo's workflow (M3); here it proves it fires.
if [ -f $TOOLS/boundaries.py ]; then
    out=$(python3 $TOOLS/boundaries.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "boundaries" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed boundaries"
        printf '%-20s FAILED\n' "boundaries"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# THE MONOREPO ASSEMBLER (M3/M5) — three tiny repos, assembled, and the proof
# that nothing was rewritten or lost is asserted, not described.
if [ -f $TOOLS/monorepo/assemble.py ]; then
    out=$(python3 $TOOLS/monorepo/assemble.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "assemble" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed assemble"
        printf '%-20s FAILED\n' "assemble"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# THE RELEASE PATH (monorepo M4): a reproducible tarball + SHA256SUMS, and each
# refusal (tag vs VERSION, missing CHANGELOG section, malformed tag) proven.
if [ -f $TOOLS/release.py ]; then
    out=$(python3 $TOOLS/release.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "release" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed release"
        printf '%-20s FAILED\n' "release"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

if [ -f fixtures/sample_cadence.py ]; then
    out=$(python3 fixtures/sample_cadence.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "sample_cadence" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed sample_cadence"
        printf '%-20s FAILED\n' "sample_cadence"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# FILE LOCKS ARE PORTABLE (R18, the real Windows run at gb a4c0683: `import fcntl` at the top of five
# tools meant secrets, ops, pin, grant and import could not load on Windows). bin/_stem_flock.py is the one
# place that touches fcntl or msvcrt; this lints bin/ for any other, and proves the helper: two processes
# contend, and the Windows branch is driven with a fake msvcrt.
if [ -f tools/flock_lint.py ]; then
    out=$( { python3 tools/flock_lint.py --selftest && python3 tools/flock_lint.py; } 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "flock_lint" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed flock_lint"
        printf '%-20s FAILED\n' "flock_lint"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# TEXT-MODE APPENDS NAME THEIR NEWLINE (the real Windows run R18 at gb c194b6e): the bus, the board
# and every .jsonl here are read by byte offset, and a text-mode append writes CRLF on Windows.
if [ -f tools/text_append_lint.py ]; then
    out=$( { python3 tools/text_append_lint.py --selftest && python3 tools/text_append_lint.py; } 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "text_append_lint" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed text_append_lint"
        printf '%-20s FAILED\n' "text_append_lint"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# NO BARE POSIX IDENTITY CALLS (finding 9): os.getuid / os.geteuid / pwd raise on Windows; owner
# checks go through _stem_winacl, which reads the owner and ACL by SID there.
if [ -f tools/posix_id_lint.py ]; then
    out=$( { python3 tools/posix_id_lint.py --selftest && python3 tools/posix_id_lint.py; } 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "posix_id_lint" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed posix_id_lint"
        printf '%-20s FAILED\n' "posix_id_lint"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# A .CMD TMUX WRAPPER GETS ITS ARGUMENTS INTACT (Windows row 19): every argument quoted for cmd and for the C runtime,
# backslash runs before a quote doubled; the test parses the payload with the runtime's own rules.
if [ -f tools/cmd_quote_test.py ]; then
    out=$(python3 tools/cmd_quote_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "cmd_quote_test" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed cmd_quote_test"
        printf '%-20s FAILED\n' "cmd_quote_test"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# STDOUT AND STDERR ARE UTF-8 AT LOAD (Windows rows 24/21): a cp1252 pipe turns an em dash into byte 0x97. Every
# entry point imports _stem at module level or carries the reconfigure loop; the selftest runs real cp1252 children.
if [ -f tools/utf8_stdio_lint.py ]; then
    out=$( { python3 tools/utf8_stdio_lint.py --selftest && python3 tools/utf8_stdio_lint.py; } 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "utf8_stdio_lint" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed utf8_stdio_lint"
        printf '%-20s FAILED\n' "utf8_stdio_lint"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# EVERY HOME SET SETS USERPROFILE TOO (717a8d7): on Windows ~ is USERPROFILE, so a HOME alone left
# a selftest writing into the real profile there. _stem.scratch_home(path) gives both.
if [ -f tools/scratch_home_lint.py ]; then
    out=$( { python3 tools/scratch_home_lint.py --selftest && python3 tools/scratch_home_lint.py bin tools $( [ -d ../tools ] && echo ../tools ); } 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "scratch_home_lint" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed scratch_home_lint"
        printf '%-20s FAILED\n' "scratch_home_lint"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# ONE RESOLVER FOR A SESSION'S PANE (katra: option C): session_target() is the raw id on a server whose ids are unique
# and the qualified =SESSION:INDEX.PANE where they repeat (psmux); a model server shows a key lands in the named session.
if [ -f tools/session_target_test.py ]; then
    out=$(python3 tools/session_target_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "session_target_test" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed session_target_test"
        printf '%-20s FAILED\n' "session_target_test"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# WINDOW AND PANE IDS THAT REPEAT PER SESSION (psmux; the real Windows run of row 19): survey reads each session through
# its own qualified target, so four sessions are not one window. A model server where a bare id resolves in the first
# session only, with a control that reproduces the report and a tmux case that must not change.
if [ -f tools/psmux_ids_test.py ]; then
    out=$(python3 tools/psmux_ids_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "psmux_ids_test" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed psmux_ids_test"
        printf '%-20s FAILED\n' "psmux_ids_test"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# H1, the remote half: the target side of a send from another host. Every refusal, the allow file, expiry, replay and restart,
# the door's own verdict carried back. The door is a recorder, so "nothing typed" is read off its log.
if [ -f tools/remote_send_test.py ]; then
    out=$(python3 tools/remote_send_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "remote_send_test" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed remote_send_test"
        printf '%-20s FAILED\n' "remote_send_test"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# H1: schema/events.md's "Remote send" table against what the code writes (the same states, every documented key written, every
# written key documented): a rename on either side fails here rather than in a reader's log.
if [ -f tools/remote_send_events_doc_test.py ]; then
    out=$(python3 tools/remote_send_events_doc_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "remote_send_events" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed remote_send_events"
        printf '%-20s FAILED\n' "remote_send_events"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# proc_start on Windows: the creation FILETIME as a decimal string (measured on a real Windows machine), off Windows through a fake kernel32
if [ -f tools/proc_start_windows_test.py ]; then
    out=$(python3 tools/proc_start_windows_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "proc_start_windows" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed proc_start_windows"
        printf '%-20s FAILED\n' "proc_start_windows"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# every flag CLI.md documents for stem-send appears as an argument in a case of its own --selftest
if [ -f tools/stem_send_flags_covered_test.py ]; then
    out=$(python3 tools/stem_send_flags_covered_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "stem_send_flags" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed stem_send_flags"
        printf '%-20s FAILED\n' "stem_send_flags"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# docs/API.md's data claims against stemd: ports, narrow tokens and their limit, body and session limits, the loopback-only pair, the gate codes,
# the health body's top-level keys, and the stability labels against the surface gate (the route index itself is tools/route_drift.py)
if [ -f tools/api_md_stemd_test.py ]; then
    out=$(python3 tools/api_md_stemd_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "api_md_stemd" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed api_md_stemd"
        printf '%-20s FAILED\n' "api_md_stemd"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

# D-10, THE NO-SURFACE TEST: with nothing configured for any operator surface, the whole loop works end to end on a
# throwaway loopback stemd in scratch state: mint an ask, answer it with stem-answer-sign and a test key, stem-ask
# --verify exits 0, the asker is woken (its wake is queued to its pane), and one stem-sweep pass writes no finding.
# Its last line is `PASS surface-free 5/5`. Runs under both transports, as this whole file does.
if [ -f tools/surface_free_test.py ]; then
    out=$(python3 tools/surface_free_test.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "surface-free" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed surface-free"
        printf '%-20s FAILED\n' "surface-free"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

if [ -f fixtures/capture.py ]; then
    out=$(python3 fixtures/capture.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "capture" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed capture"
        printf '%-20s FAILED\n' "capture"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

if [ -f fixtures/check_manifest.py ]; then
    out=$(python3 fixtures/check_manifest.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "check_manifest" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed check_manifest"
        printf '%-20s FAILED\n' "check_manifest"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi

    out=$(python3 fixtures/check_manifest.py 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "fixtures" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed fixtures"
        printf '%-20s FAILED\n' "fixtures"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

#
# TWO SUITES, NOT ONE, because they assert different things: that the checker
# works, and that the file is current. A mutation campaign replaced --check's
# comparison with `if True:` and every suite stayed green — the verifier had no
# test of its own, which is the defect it exists to prevent, one level up.
if [ -f docs/gen-cli.py ]; then
    out=$(python3 docs/gen-cli.py --selftest 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "gen-cli" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed gen-cli"
        printf '%-20s FAILED\n' "gen-cli"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi

    out=$(python3 docs/gen-cli.py --check 2>&1)
    if [ $? -eq 0 ]; then
        pass=$((pass + 1))
        [ "$quiet" -eq 1 ] || printf '%-20s %s\n' "docs/CLI.md" "$(printf '%s' "$out" | tail -1)"
    else
        fail=$((fail + 1))
        failed="$failed cli-docs"
        printf '%-20s FAILED\n' "docs/CLI.md"
        printf '%s\n' "$out" | sed 's/^/    /'
    fi
fi

echo
if [ "$fail" -eq 0 ]; then
    # GREEN MEANS "WHAT RAN PASSED", NEVER "EVERYTHING RAN", and the gap between
    # those is invisible by construction. The tools here are DISCOVERED — globbed
    # from bin/ and kept if they mention `--selftest` — which is the right rule
    # and has one failure mode: a suite that stops being discovered takes its
    # coverage with it and the run still says "all green", just with a smaller
    # number nobody was watching. Renaming the flag, deleting a tool, or turning
    # one into a symlink all do it silently.
    #
    # So the count is checked against the one in README.md, which is the number a
    # reader is given. That kills two birds with the same string: coverage cannot
    # vanish quietly, and the README figure cannot drift — it was bumped by hand
    # three times on 2026-08-25 alone, twice a cycle late.
    #
    # Adding a suite means editing that sentence. That is the intended cost: the
    # count is a claim made to a stranger, and a claim nobody checks is the thing
    # this whole suite spent a week finding.
    want=$(sed -n 's/.*It is \([0-9][0-9]*\) suites.*/\1/p' README.md 2>/dev/null | head -1)
    # NO NUMBER IS A FAILURE, NOT A PASS. This read `[ -n "$want" ] && [...]`,
    # so a README that stopped carrying the sentence disabled the guard in
    # silence — and that is exactly what happened on 2026-08-25, when a rewrite
    # of the First-success section replaced the sentence with a sample-output
    # code block. The guard whose entire job is "coverage must not vanish
    # quietly" then vanished quietly, and three suites were added over it
    # without a word.
    #
    # A check that skips itself when its input is missing cannot fail, which is
    # the defect this file keeps finding elsewhere. So an absent claim is now
    # its own error.
    if [ -z "$want" ]; then
        echo
        echo "COVERAGE CLAIM MISSING: $pass suites ran, README.md makes no"
        echo "  'It is N suites' claim to check them against. Restore the"
        echo "  sentence — a guard with nothing to compare is not a guard."
        exit 1
    fi
    if [ "$want" != "$((pass + skipped))" ]; then
        echo
        echo "COVERAGE MISMATCH: $pass suites ran ($skipped skipped on Windows), README.md says $want."
        echo "  A suite that stops being discovered is silent — this is the guard."
        echo "  If you added one, update the sentence in README.md; if a tool"
        echo "  lost its --selftest or stopped being executable, that is the bug."
        exit 1
    fi
    [ "$skipped" -eq 0 ] || echo "skipped on Windows:$skipped_names"
    echo "all green — $pass suites · transport $transport"
    exit 0
fi
[ "$skipped" -eq 0 ] || echo "skipped on Windows:$skipped_names"
echo "$fail of $((pass + fail)) FAILED:$failed · transport $transport"
exit 1
