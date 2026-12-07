#!/bin/sh
# Exercise the regression guard and per-binary deploy in a SANDBOX prefix.
set -u
ROOT=/tmp/fabinst
rm -rf "$ROOT"; mkdir -p "$ROOT"
PREFIX="$ROOT/prefix"
SRC=$(cd "$(dirname "$0")/.." && pwd)   # the galaxy-brain directory this script lives in

pass=0; fail=0
ok()   { pass=$((pass+1)); echo "  PASS  $1"; }
bad()  { fail=$((fail+1)); echo "  FAIL  $1"; }

echo "=== 1. fresh full install ==="
sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
    --no-service --no-preflight >/dev/null 2>&1
[ -f "$PREFIX/lib/galaxybrain/galaxybrain/tui/observe.py" ] \
    && ok "tui deployed" || bad "tui missing"
[ -f "$PREFIX/lib/galaxybrain/.install-stamps/fab" ] \
    && ok "stamp written for fab" || bad "no stamp for fab"
grep -q "^branch=tui" "$PREFIX/lib/galaxybrain/.install-stamps/fab" 2>/dev/null \
    && ok "stamp records the branch" || bad "stamp missing branch"

echo
echo "=== 2. THE CLOBBER: install from a tree that does not contain what is deployed ==="
# A checkout parked on the commit before today's TUI work — exactly the `main` situation.
OLD="$ROOT/oldsrc"
git -C "$SRC" worktree add --detach "$OLD" HEAD~9 >/dev/null 2>&1 || \
    git clone -q "$SRC" "$OLD" >/dev/null 2>&1
# The old tree predates the guard, so give it the NEW installer: the case being tested is two
# sessions that BOTH have the guard, one of them simply behind. (Until this lands on main the
# other session's older installer can still clobber — a transition gap, not a design gap.)
cp "$SRC/install/install.sh" "$OLD/install/install.sh"
out=$(sh "$OLD/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
        --no-service --no-preflight 2>&1)
rc=$?
if [ "$rc" != 0 ] && echo "$out" | grep -qi "REGRESS"; then
    ok "refused the regressing install (rc=$rc)"
else
    bad "did NOT refuse (rc=$rc)"
fi
[ -f "$PREFIX/lib/galaxybrain/galaxybrain/tui/observe.py" ] \
    && ok "tui survived the refused install" || bad "tui was destroyed anyway"
echo "$out" | grep -q "fab —" && ok "named the binary at risk" || bad "did not name the binary"

echo
echo "=== 3. --force overrides, loudly ==="
out=$(sh "$OLD/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
        --no-service --no-preflight --force 2>&1)
echo "$out" | grep -qi "force" && ok "warned when forced" || bad "forced silently"
[ ! -f "$PREFIX/lib/galaxybrain/galaxybrain/tui/observe.py" ] \
    && ok "forced install did replace the tree" || bad "force did not take effect"

echo
echo "=== 4. --only fab restores the TUI without touching the plumbing ==="
# Mark a plumbing file so we can prove a partial deploy leaves it alone.
sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
    --no-service --no-preflight --force >/dev/null 2>&1
echo "# SENTINEL-DO-NOT-TOUCH" >> "$PREFIX/lib/galaxybrain/galaxybrain/runner.py"
sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
    --no-service --no-preflight --only fab >/dev/null 2>&1
[ -f "$PREFIX/lib/galaxybrain/galaxybrain/tui/observe.py" ] \
    && ok "--only fab deployed the TUI" || bad "--only fab did not deploy the TUI"
grep -q "SENTINEL-DO-NOT-TOUCH" "$PREFIX/lib/galaxybrain/galaxybrain/runner.py" 2>/dev/null \
    && ok "plumbing left byte-for-byte alone" || bad "partial deploy clobbered the plumbing"
[ -f "$PREFIX/lib/galaxybrain/.install-stamps/gbd" ] \
    && ok "other binaries' stamps preserved" || bad "lost another binary's stamp"

echo
echo "=== 5. --only with an unknown binary is refused ==="
out=$(sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
        --no-service --no-preflight --only nonsuch 2>&1); rc=$?
[ "$rc" != 0 ] && ok "rejected unknown binary" || bad "accepted unknown binary"

echo
echo "=== 6. re-installing the same tree is not a regression ==="
out=$(sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
        --no-service --no-preflight --only fab 2>&1); rc=$?
[ "$rc" = 0 ] && ok "idempotent re-install allowed" || bad "re-install refused"

echo
echo "=== 6b. rebasing your OWN branch is a rewrite, not a clobber ==="
# Simulate: the stamp names a commit that is not in this tree, but on the SAME branch.
sed -i.bak "s/^commit=.*/commit=$(git -C "$SRC" rev-parse HEAD~3)/" \
    "$PREFIX/lib/galaxybrain/.install-stamps/fab" 2>/dev/null
sed -i.bak2 "s/^branch=.*/branch=$(git -C "$SRC" rev-parse --abbrev-ref HEAD)/" \
    "$PREFIX/lib/galaxybrain/.install-stamps/fab" 2>/dev/null
out=$(sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
        --no-service --no-preflight --only fab 2>&1); rc=$?
[ "$rc" = 0 ] && ok "same-branch rewrite allowed" || bad "blocked own rebase (rc=$rc)"

echo
echo "=== 7. an UNVERIFIABLE stamp refuses rather than assuming it is safe ==="
# The sharp edge agent-fabric flagged: when the installed commit is absent from this checkout,
# `merge-base --is-ancestor` exits non-zero for "cannot look it up", which is indistinguishable
# from its "no". Reading that as "no ancestry, safe to overwrite" would be the exact bug.
sed -i.bak 's/^commit=.*/commit=deadbeefdeadbeefdeadbeefdeadbeefdeadbeef/' \
    "$PREFIX/lib/galaxybrain/.install-stamps/fab" 2>/dev/null
out=$(sh "$SRC/install/install.sh" --prefix "$PREFIX" --state "$ROOT/state" \
        --no-service --no-preflight --only fab 2>&1); rc=$?
if [ "$rc" != 0 ] && echo "$out" | grep -qi "does not have at all"; then
    ok "refused an unverifiable stamp and said to fetch"
else
    bad "accepted an unverifiable stamp (rc=$rc)"
fi

echo
echo "$pass passed, $fail failed"
git -C "$SRC" worktree remove --force "$OLD" >/dev/null 2>&1
[ "$fail" = 0 ]
