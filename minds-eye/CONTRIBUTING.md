# Contributing to Mind's Eye

The command is `eye`. It composes a tmux workspace and **moves** live agent
panes into it. That one fact shapes everything below: a bug here does not
produce a wrong pixel, it can strand somebody's running conversation.

## Before you change anything

Read [`docs/CONTRACT.md`](docs/CONTRACT.md). It is numbered, and every rule in
it exists because something broke once. A change that touches borrowing, keys,
or the pane lifecycle should say in its commit message which section it
satisfies.

`AGENTS.md` is the short version, and it is the canonical context file for any
agent — Claude, Codex, or a human reading over one's shoulder. `CLAUDE.md` is a
one-line import of it; do not maintain two copies.

## Run it

Stdlib-only Python 3. Nothing to install to work on it.

```sh
python3 -m unittest discover -s tests        # stdlib unittest, no tmux needed
sh -n install.sh                             # the installer is shell; syntax-check after edits
ruff check --config ruff.toml .              # zero findings expected
sh install.sh --prefix /tmp/eye-check        # a real install into a throwaway prefix
```

CI runs the first three when `ci.yml` is dispatched by hand or `release.yml` calls it (hosted runners are off since 2026-12-01). It does **not** run
`tests/parity_check.sh` and cannot: that harness drives a real agent session,
types into a live composer and interrupts generations. It is an acceptance test
you perform by hand against throwaway sessions —
[`docs/PARITY.md`](docs/PARITY.md) says how, and says which harnesses it has
actually been run against.

## The rules that will get a change sent back

1. **A borrowed pane IS the conversation** (CONTRACT §2.1). Moved, not copied,
   not re-attached. There is no second copy anywhere.
2. **Never bind into a server-global key table** (§3.1) and **never address a
   numbered pane or window** (§3.2). `pane-base-index 1` is a real
   configuration on somebody's machine.
3. **A malformed layout costs the offending slot, never the workspace** (§4.1).
4. **eye does not know what a note is** (§4.4). A slot hosts a command. The
   moment eye grows an opinion about what runs in one, it has become something
   else.
5. **Do not sweep the `perch` namespace.** `@perch-slot-id`,
   `@perch-home-session` and the rest are stamped on panes that are borrowed
   right now, and they are how `eye release` finds a pane's way home. Renaming
   them in place strands provenance for a running workspace. They get a
   migration with a fixture; the README explains what is and is not fair game.

## Tests

The suite fakes tmux, so it runs anywhere and touches nothing. When you fix a
bug, the test that would have caught it goes in the same commit — a test named
after the symptom is worth more than one named after the function.

If a change cannot be unit-tested because it only shows up against a real
terminal, say so in the commit message and add a probe to
`tests/parity_check.sh` instead. That harness grades a probe against a direct
baseline (CONTRACT §5.2) and refuses to grade what it cannot measure; keep new
probes to that standard rather than asserting the nested result alone.

## Commits and pull requests

Commits are **unsigned**, pushed over HTTPS with existing `gh` credentials — a
hardware key touch is never an automation dependency. Write the message for
someone bisecting a year from now: what was wrong, what is different, and what
was measured. Numbers where you have them.

A PR says which CONTRACT sections it touches, what it ran, and what it did not
run. "Tests pass" is not a report; `206 tests, green on 3.11 (CI) and 3.14 (local)` is.
