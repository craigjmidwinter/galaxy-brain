# AGENTS.md — Galaxy Brain

Canonical, **harness-neutral** operating guide for any coding agent (Claude, Codex, or a human)
working in this repo. `CLAUDE.md` is a one-line import of this file; Codex reads this file directly.
Nothing here assumes a particular harness.

## What this is

Galaxy Brain places headless agent and command jobs on whichever of your machines fits the work
(capability-label placement, once, at dispatch), runs each in an isolated git worktree, and reports
over an append-only event bus. Python, **stdlib only**, floor **3.8**. Full picture: `README.md`;
reference under `docs/`; the authoritative contract is `docs/CONTRACT.md`.

## Setup & commands (green on a clean checkout)

There is **no build and no `pip install`** — it is stdlib-only. Clone and run:

```sh
python3 -m unittest discover -s tests -q          # full suite (~4100 tests, about 4 min on 8 cores)
./run-tests.sh -q                                  # the same, plus the tmux leak check (what CI runs)
ruff check --config ruff.toml .                    # lint (dev-only tool: pip/brew install ruff)
python3 bin/gbd --selftest                         # daemon self-check (routing/bind guard)
python3 bin/gb selftest                            # CLI end-to-end in a temp dir
```

If the suite is not green on a clean checkout, that's a bug — open an issue. Verify on whatever
`python3` you have; CI is the stack's one workflow, `.github/workflows/ci.yml` at the repository
root: Linux on **3.12 and 3.14** plus **3.8** in a `python:3.8` container, one macOS 3.12 cell, a
Windows ratchet job, and `ruff` in its own job.
`tests/install_guard.sh` is a laptop-local two-worktree integration check, **not** part of CI.

**Never touch real state from a test or a by-hand run.** Every test sets **`GB_STATE` and
`FABRIC_STATE`** (and **both** `GB_BUS` and `FABRIC_BUS` where relevant) to a
`tempfile.mkdtemp()` — CONTRACT §0 rule 2, which says the same. Both spellings, because `GB_*`
wins wherever both are read: a test that redirects only one leaves the other pointing at real
state, and twenty-one files had exactly that hole on 2026-08-25. The same applies to any
**child process** a test spawns — one configured with `FABRIC_*` inherits the parent's `GB_*`
and reads the parent's state.

By hand you only need the pair you actually export, since nothing is inheriting anything:

```sh
GB_STATE=/tmp/gb-scratch GB_BUS=/tmp/gb-scratch/bus.jsonl python3 bin/gb --help
```

**Never** run `gb post` or `gb submit` against real state unless you mean to place a real job.

**A scratch harness that starts its own tmux server must use `tests/_tmux_private.py` (`PrivateServer`), or kill the server it started before its scratchpad is deleted.** A deleted
socket dir leaves a server that nothing can reach except by PID.

## Invariants a change must not break (from `docs/CONTRACT.md`)

- **The bus is append-only and never rewritten/shrunk in place.** Append only through
  `galaxybrain.bus.append` — it is the locked, `fsync`ing, `MAX_RECORD_BYTES`-bounded path; a raw
  `open(...,"a").write()` bypasses the cross-process lock. (Any external emitter — including another
  harness's hooks — must call `bus.append`, not append directly.)
- **Every runner HTTP route is `GET` and non-mutating** (pull model — no inbound request causes
  execution). No new non-GET route; no `GET` that mutates. This covers requests *to* a runner
  only. What it pulls runs only when its pinned conductor signed it (`remotesig.verify_exec`); the
  credential it sends before the server is authenticated is the open known issue in
  [../SECURITY.md](../SECURITY.md).
- **A job's `requester` is `"conductor"` or a session subject `fsession/<runner>/<name>`, and
  `spec.parse` checking it is a FORMAT gate — not the authorization gate.** Whether a session
  subject may post, bounded to which operator-authored operations and what budget, is the
  admission envelope's job at post time (`gb submit` → `galaxybrain/envelope.py`). On a
  single-UID deployment that envelope is a cooperative bound plus an audit trail, **not** a
  security boundary. See CONTRACT §4.1. (This line read "must be the literal `conductor`"
  until 2026-08-25 — an absolute the code had already outgrown when the narrow OQ4 answer
  shipped.)
- **`--ref` must be a full 40-hex sha**, never a branch. **Credentials travel by name only** —
  never a value on the bus, in a log, in an exception, or on `/api/health`.
- **Python 3.8, stdlib only.** `tests/test_py38_compat.py` must pass; no third-party runtime dep.
- **Fabric owns its own event/cursor domain even on the shared `~/.cockpit` transport.** Fabric
  cursors live under `$GB_STATE`/`~/.fabric` (`federation/*.cursor`); Fabric **never** writes
  `~/.cockpit/events.cursor*` or any Brainstem cursor. See `READINESS-REPORT.md` (stack boundaries)
  and the canonical map it links.

## Layout

`galaxybrain/` (library: spec, placement, claim, worktree, runner, api, transport, bus, events,
creds, federation, sessions, preflight, dispatch, envelope, submit, cloud/, tui/ and more; the full
list is in `CONTRIBUTING.md`) · `bin/gb` `bin/gbd` `bin/gb-mcp` (+ `bin/fab` TUI) ·
`install/` · `tests/` · `docs/` · `branding/`.

## Git transport (fleet rule)

**Push over HTTPS with the existing `gh` credentials; never invoke the hardware security key.** If
`git remote get-url origin` is SSH (`git@github.com:…`), push via the explicit
`https://github.com/OWNER/REPO.git` URL or `git remote set-url origin https://…` first. Commits are
made **unsigned** (`git -c commit.gpgsign=false commit`) — the signing key is a hardware key that
needs physical presence and fails headless. A genuinely SSH-only workflow must name why and wait for
approval of a dedicated **non-hardware** key. (`gh repo rename` rewrites origin to SSH — reset it to
HTTPS immediately after.)

**`-c commit.gpgsign=false` covers `commit` and NOTHING ELSE.** Any command that creates a
commit of its own — `rebase`, `cherry-pick`, `merge`, `revert` — makes it internally, does not
inherit that `-c`, and reaches for the hardware key. It fails with

```
Signing /var/folders/.../.git_signing_buffer_tmpXXXX failed: device not found?
fatal: failed to write commit object
error: could not commit staged changes.
```

which reads like a corrupt repository and is not one. **A `git config --local commit.gpgsign
false` does not fix it either** — measured 2026-08-25, it still signed. Use the per-command
flag, which does work (also measured, on a scratch branch that really replayed a commit):

```sh
git rebase --no-gpg-sign <base>
git cherry-pick --no-gpg-sign <sha>
git merge --no-gpg-sign <branch>
git revert --no-gpg-sign <sha>
```

If you are mid-rebase when you hit this, `git rebase --abort` is safe and loses nothing — the
branch and every commit on it are intact.

## Rehosting this session between harnesses (Claude ⇄ Codex)

A session may be re-hosted from one harness to another **in place**, preserving its identity:

- **Preserve cwd and the tmux pane/session** — rehost inside the SAME pane so window/session
  identity (what the cockpit/Brainstem tracks) is unchanged. Do not open a new window.
- **Onboarding is this file + `docs/`** — a fresh harness needs nothing Galaxy-Brain-specific beyond
  AGENTS.md and the published docs to reach first success (run the commands above).
- **Harness is stamped by Brainstem**, not by this repo: Brainstem discovers the pane, stamps the
  harness (`@stem_harness`), classifies liveness, and its lifecycle hooks emit `working`/`done`/`idle`
  events carrying a top-level `harness` field (`claude`|`codex`, absent ⇒ `claude`) with `source`
  still the writer. This repo neither classifies a composer nor injects keystrokes — that is
  Brainstem's domain (see the stack-boundaries receipt in `READINESS-REPORT.md`).
- **Never terminate the outgoing session before the incoming one has proven first success** and the
  harness gate has passed.
