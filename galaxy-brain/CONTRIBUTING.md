# Contributing

Thanks for looking. Galaxy Brain is small on purpose — stdlib-only Python, no build step, plain
`unittest` tests — and the conventions below are most of what you need to send a PR that
lands.

## The one thing to understand first

**The bus is an append-only event log, and the runner *pulls*.** A job never gets pushed to a
runner; the runner tails the conductor's bus on its own schedule and claims what matches its
own labels. Nothing in this codebase invents a path that pushes work onto a machine, and
nothing rewrites a line already appended — the bus is corrected by appending a new event, never
by editing or truncating an old one (`docs/CONTRACT.md` §3, and the "append-only forever" note
at §16). The second half of the same idea: **one attempt per job, no retries, no
live migration.** If a runner dies mid-job, that job is done — a human or a fresh `gb post`
tries again, `galaxybrain/claim.py` never does it for you. Read `docs/CONTRACT.md` before
touching `galaxybrain/bus.py`, `claim.py`, `placement.py`, or `runner.py`; it is the ruled,
authoritative spec, and this file, `docs/EVENTS.md`, and `docs/API.md` all derive from it, not
the other way round.

## Get set up

No build, no `pip install` — `galaxybrain/` and `bin/` are Python standard library only, down
to the test suite.

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain
cd galaxy-brain/galaxy-brain
python3 -m unittest discover -s tests -q
```

The repository holds the whole stack; Galaxy Brain is its `galaxy-brain/` directory, and every
path in this file is relative to that directory. That's the whole setup. It should be green on a clean checkout. If it is not, that is a bug —
open an issue with the output and your `python3 --version`.

| Command | What it runs |
| --- | --- |
| `python3 -m unittest discover -s tests -q` | The full suite — plain `unittest`, no third-party test framework. |
| `./run-tests.sh -q` | The same suite, plus the per-suite tmux leak check: it fails, naming the PID, if the run left a test tmux server (label `fabtest*`, socket under `/tmp/fmux-*`) behind. CI runs this form. The check and the private-server helper are `tests/_tmux_private.py`. |
| `ruff check --config ruff.toml .` | Lint, per the committed `ruff.toml` (pyflakes + pycodestyle core, tuned to this codebase's dense, %-formatted, py3.8-targeted style — see the comments in that file before adding a rule back). Requires `ruff` on your machine (`pip install ruff` or `brew install ruff`); it is a dev-only tool, not a runtime dependency of the package. |
| `python3 tests/sync_published_counts.py` | Rewrites the published test count on `site/index.html`, README's one live claim, the front page of the repository and the approximate one in `AGENTS.md`'s setup block so `tests/test_published_claims.py` passes. **Run it after adding or removing a test** — the guard tells you to, and this is the command it names. `--check` reports without writing (exit 1 if stale). It deliberately leaves README's dated capture block alone: that records what one run printed, and syncing a record to the present stops it being evidence. |
| `python3 tests/prove_guards.py` | Runs the doc-vs-code guards against deliberately broken input and reports DETECTED / `*** MISSED ***` per case. **Add a case when you add a guard.** A guard written while the repo is already clean has only ever been seen green — and green is what a broken guard looks like too; three separate ones passed while the defect they targeted was present before this existed. |
| `sh tests/install_guard.sh` | **Laptop-local only — not part of CI.** It installs into a sandbox prefix under `/tmp/fabinst` (deleting whatever is there first), then adds a git worktree at `HEAD~9` and installs from it to exercise the installer's own regression guard (an older checkout must never clobber a newer per-binary deploy). It needs a history at least nine commits deep, which a fresh clone of the public snapshot does not have. Run it by hand before a deploy if you're touching `install/`; otherwise ignore it. |

CI is the stack's one workflow, `.github/workflows/ci.yml` at the repository root. It runs every
layer on Linux (Python 3.8 in a container, 3.12 and 3.14), with `fail-fast: false` so a 3.8-only regression doesn't hide behind an unrelated 3.12
failure, and runs `ruff check` in its own job. macOS runs on a maintainer's Mac
(a self-hosted workflow kept out of the public tree), and Windows from the job scripts on a real Windows host (see `docs/CI.md`). Test on whatever `python3` you have locally;
if you can also get a 3.8 interpreter, run the suite under it before touching anything the
py3.8-compat guard covers (see Invariants, below) — that guard checks syntax shape, not
runtime behavior, and has been wrong before.

**Tests must never touch your real state.** Every test sets `GB_STATE` and `FABRIC_STATE` (and
both `GB_BUS` and `FABRIC_BUS` where relevant) to a `tempfile.mkdtemp()` before importing anything
that reads them — both spellings, because `GB_*` wins wherever both are read, so redirecting only
one leaves the other pointing at real state (CONTRACT hard rule 2). A test that
appends to `~/.fabric/events.jsonl` or `~/.cockpit/events.jsonl` has corrupted somebody's live
job history — there is no cleanup for that, only prevention. If you run `gb` or `gbd` by hand
while developing, do the same with the pair you export:

```sh
GB_STATE=/tmp/gb-scratch GB_BUS=/tmp/gb-scratch/bus.jsonl python3 bin/gb --help
```

Never run `gb post` or `gb submit` against your real state unless you mean to place a real
job — those are the two commands that actually cause work to happen.

## Repo layout

```
galaxybrain/          the library: spec, placement, claim, worktree, runner, api, transport,
                       sessions, creds, preflight, envelope, federation, dispatch, agents,
                       submit, fabup, labels, json_or_yaml, yamlsubset, observed, projectfile,
                       ids, bus, events, addresses, jobarchive, jobbodies, proc, screen,
                       wezterm, winacl, projects, projectcli, projectops, evict, rehydrate,
                       cloud/ (the cloud provider layer) and tui/ (the fab TUI's implementation)
bin/gb                conductor-side CLI — local acts only; posting and cancelling a job are
                       never network-exposed (CONTRACT §10.2)
bin/gbd               the runner daemon — claims jobs, runs them in worktrees, serves the
                       GET-only HTTP surface (CONTRACT §10.1)
bin/gb-mcp            the MCP server, stdio transport — read-only tools only, no write tools
bin/fab               the fab TUI, a k9s-style, stdlib-curses, read-only client of the API
install/              install.sh (darwin, linux), install.ps1 and the other Windows scripts,
                       launchd plist, systemd unit — no package manager, no `curl | sh`, no `sudo`
tests/                `test_<module>.py` for most modules in `galaxybrain/` (bus is tested in
                       `test_bus_durability.py`, winacl in `test_preflight.py` and
                       `test_transport.py`), feature and doc-guard tests, `test_py38_compat.py`
                       (the syntax guard) and `install_guard.sh` (laptop-local, see the table above)
docs/                 CONTRACT (authoritative spec), API, EVENTS, CONCEPTS, CLI, MCP, ATTACH,
                       ERRORS, INSTALL, ARCHITECTURE, QUICKSTART, TASKS, CLOUD, PARITY and
                       the rest indexed in docs/README.md
branding/             BRAND.md (voice, palette, name treatment), contrast.py (the WCAG gate)
```

There is no single `where does my change go` table yet beyond `docs/CONTRACT.md` §1's
file-ownership list — read that section for which module owns which behavior before adding to
one that isn't yours.

## Invariants a PR must not break

These come from `docs/CONTRACT.md`, which is authoritative — if this list and that document
ever disagree, the contract wins and this list is stale.

- **Every route a runner serves is `GET`.** No `POST`, `PUT`, `PATCH`, or `DELETE` anywhere in
  `galaxybrain/runner.py`'s routing table; any other method on any route returns 405
  (CONTRACT §10.1). Jobs arrive because the runner *pulls* the conductor's bus — nothing is
  ever pushed to it. Posting and cancelling are local acts on the conductor (`gb post`,
  `gb submit`, `gb cancel`), never network-exposed. §10.2 specifies loopback-only conductor
  routes (`POST /api/jobs`, `POST /api/jobs/<id>/cancel`); no code on main serves them yet.
- **A job's `requester` is `"conductor"` or a session subject `fsession/<runner>/<name>`, and
  `spec.parse` checking it is a format gate, not the authorization gate.** Whether a session may
  post, and within which operations and budget, is the admission envelope's job at post time
  (`gb submit` → `galaxybrain/envelope.py`); on a single-UID deployment that is a cooperative
  bound plus an audit trail, not a security boundary (§4.1).
- **Credentials travel by name, never by value.** `needs:` entries in a job spec are names
  only (`^[A-Z][A-Z0-9_]*$`); a secret value never appears on the bus, in a log, in an
  exception, or in a health payload (hard rule 5, §4.1, §6). `creds.agent_auth_expiry` reports
  *timestamps and state only* — never a token, not even truncated, not even a length.
- **The bus is append-only.** Nothing rewrites or shrinks `events.jsonl` in place; a
  correction is a new appended event, never an edit of an old line (§3, §16).
- **`--ref` is a full 40-hex commit sha, never a branch.** `spec.py` enforces this so
  "checked-out commit == spec ref" is a real check, not a tautology (§4.1).
- **Python 3.8 compatible, standard library only.** No pip dependencies, ever. Banned because
  they're 3.9+: `list[str]`/`dict[str, int]` at runtime, `X | Y` type unions, `dict1 | dict2`,
  `str.removeprefix`/`removesuffix`, `zoneinfo`, `graphlib`, `math.lcm`. Every module starts
  with `from __future__ import annotations` so annotations stay lazy.
  `tests/test_py38_compat.py` finds these by parsing every module, not by grepping; it's not
  optional (hard rule 1).
- **No public bind.** `transport.resolve_bind` raises `BindRefused` for `0.0.0.0`, `::`, or
  any globally-routable address — no flag overrides it, and `trusted-networks` cannot widen it
  to one (§5.1, hard rule 6). A runner physically cannot
  serve a public interface.
- **Never write to real state during a test.** See "Tests must never touch your real state,"
  above (hard rule 2) — a test that touches `~/.fabric` or `~/.cockpit` corrupts real job
  history with no way back.

## Pull requests

- **One concern per PR.** A new event type and an unrelated CLI cleanup are two PRs.
- **Tests with the change**, in the same commit — a new state needs a test that names what it
  guarantees, a new failure path needs a test that hits it.
- **`python3 -m unittest discover -s tests -q` and `ruff check --config ruff.toml .` green**
  before you push.
- **Docs updated in the same PR** when you touch what they describe: a new event or state →
  `docs/EVENTS.md`; a new route → `docs/API.md`; a new CLI subcommand or flag → `docs/CLI.md`;
  anything `docs/CONTRACT.md` specifies → the contract itself, with the reasoning, not a
  silent edit.
- **No new third-party dependency, ever.** The whole point of this project is a job runner
  with nothing to `pip install`. If you think you need one, open an issue first.

## License

This project is licensed under the **[MIT License](LICENSE)**; the copyright line is in that
file. By contributing, you agree that your contributions are licensed under the same terms.

## Reporting a security issue

Do not open a public issue for anything involving credentials, tokens, or the bind guard.
Report it privately through GitHub's private vulnerability reporting, as the stack's
[SECURITY.md](../SECURITY.md) says. If you're looking at `galaxybrain/creds.py` or
`galaxybrain/transport.py`: the only credential surface a job ever sees is `needs:` names
resolved to environment variables at spawn time (`creds.env_for`), and the bind guard in
`transport.resolve_bind` is what stands between a runner and the open internet — treat changes
to either as security-sensitive, not routine.
