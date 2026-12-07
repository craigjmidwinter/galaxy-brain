#!/bin/sh
# galaxy-brain's suite: `python3 -m unittest discover -s tests` plus the per-suite tmux leak check.
#
#   ./run-tests.sh            # the whole suite; extra arguments go to unittest discover (e.g. -q)
#
# Before the suite it snapshots this user's tmux servers that look like test servers (label
# fabtest*, or a socket under /tmp/fmux-*); afterwards it fails, naming each PID, on any such
# server that is new. Servers are matched by label or socket path only, so a shared machine's
# other tmux servers never count, and a concurrent suite run's servers are told apart by the
# GB_TEST_SUITE_RUN token they inherit (Linux). The check lives in tests/_tmux_private.py, the
# same helper the real-tmux tests start and kill their private servers with.
#
# Exit status: the suite's if it failed, else 1 if a test tmux server was left, else 0.
cd "$(dirname "$0")" || exit 2
PY=${PYTHON:-python3}
snap=$(mktemp "${TMPDIR:-/tmp}/gb-tmux-snapshot.XXXXXX") || exit 2
trap 'rm -f "$snap"' EXIT
GB_TEST_SUITE_RUN="$$-$(date +%s)"
export GB_TEST_SUITE_RUN
if ! "$PY" -m tests._tmux_private snapshot "$snap"; then
    echo "run-tests.sh: could not snapshot tmux servers" >&2
    exit 2
fi
"$PY" -m unittest discover -s tests "$@"
suite=$?
"$PY" -m tests._tmux_private check "$snap"
leak=$?
if [ "$suite" -ne 0 ]; then
    exit "$suite"
fi
exit "$leak"
