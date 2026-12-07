# Changelog

All notable changes to Galaxy Brain are recorded here, in the format of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Entries are written for the person
running the tool, not as a commit-log dump.

**No version has been tagged and no GitHub release exists yet.** Everything below lives under
`[Unreleased]` honestly — this project has not reached a first release, and this file will not
invent a version number or a date to pretend otherwise. When the first tag lands, this section
becomes that release's notes and a new `[Unreleased]` opens above it.

## [Unreleased]

### Added

- **A session's rendered screen, read-only** (2026-11-28, rubric H2).
  `GET /api/sessions/<name>/screen` returns what a gb session's pane shows right now, as tmux
  renders it, because `/stream` reads 0 bytes for a full-screen TUI that redraws without
  newlines. SENSITIVE (it reads a pane): visible screen only, never scrollback; SGR colour kept and
  every other escape stripped on the server; the pane taken from gbd's own record; 256 KiB cap;
  one read per caller per session per second, 10/s and 2 in flight per daemon (429 +
  `retry_after`). Not attach: no observer event, no input. Never the legacy shared token.
  `/api/health` gains a content-free `screen` read counter. Not yet measured on psmux.
- **A large COMMAND argv no longer rides the bus** (2026-11-27). About 5 MB of base64 argv had
  landed in `events.jsonl` through `job-queued`. An argv over 4096 bytes of canonical JSON, bound
  for a runner whose `runner-health` advertises `job_bodies: 1`, is stored on the conductor
  (`<state>/job-bodies/`, 0700/0600, hardened) and rides as `command_ref: {sha256, bytes, head}`.
  The runner reads or fetches it (`GET /api/job-bodies/<digest>`, assignee of a live job only),
  verifies it, and runs the full argv; the claim hash is unchanged. An argv over 1 MiB is
  refused at post. Older runners keep receiving the full argv. CONTRACT §4.1a.
- **Runners report their own addresses, and the conductor follows them** (2026-10-07). A
  runner's pull of the conductor's bus now carries `X-Fabric-Runner-Report` — fingerprint and
  every current LAN address — when its addresses change and once per heartbeat. The conductor
  keeps them per fingerprint in `runner-addresses.json` (an overlay on the `runners` `host=`
  labels, never an edit to them), puts `runner-address-changed` (old -> new) on the bus, and
  tries the address that last answered, then the reported ones, then the label. Runners now
  state `X-Fabric-Fingerprint`, so a machine that has since taken a shared dock's lease is an
  absence, never mistaken for the one that held it. `gbd --bind lan` serves loopback plus every
  trusted LAN address, one socket each, re-bound as interfaces change — still never `0.0.0.0`
  — and is the installers' default on Linux, macOS and Windows. Found when a Windows runner went dark
  on a USB-C dock with its address frozen into a Scheduled Task.
- **MIT License.** The project is now released under the [MIT License](LICENSE) (© 2026 Craig
  Midwinter) — use, modify, and redistribute freely.
- **Job spec, placement, and claim** — a job names what it needs from a machine (`os=windows`,
  `docker=true`, a probe that must exit 0), placement matches it against a hand-maintained
  runner inventory, and claiming is `O_EXCL`-based with pid-and-start-time reuse protection so
  a job runs **at most once** — no retries, no live migration.
- **A GET-only runner HTTP surface with a bind guard.** Every route a runner serves is `GET`;
  any other method returns 405. `transport.resolve_bind` refuses to bind `0.0.0.0`, `::`, or
  any public address, so a runner physically cannot expose an execution surface to the open
  internet — enforced in code, not asserted in docs.
- **The `gb` CLI** — conductor-side control: `post`, `submit`, `cancel`, `jobs`, `job`, `logs`,
  `runners`, `peers`, `admit`, `remove`, `conductor`, `identity`, `sessions`, `session`,
  `attach`, `preflight`, `selftest`. Posting and cancelling are local acts only, never
  network-exposed.
- **`gb-mcp`**, a stdio MCP server exposing read-only tools over the same data the CLI reads —
  no write tools, matching the pull-only, no-remote-execution model everywhere else in the
  project.
- **`gb preflight`** — checks a machine before it's asked to run anything and names what's
  missing, rather than failing eight minutes into a job.
- **Installers for darwin, linux, and Windows** (`install/install.sh`, `install/install.ps1`).
  Windows is jobs-only by design — no `tmux` there, so no fabric sessions — and is otherwise
  covered the same as darwin/linux: idempotent, refuses unsupported platforms, never runs
  `sudo`, never starts the service on its own (a runner that can't resolve a bind address
  should stay down and visible, not flap).
- **The first cross-machine proof**: a job posted on one machine was claimed, executed, and had
  its artifact verified on a separate runner over a plain network connection, with the
  authentication boundary measured in both directions (401 without the token, 200 with it).
- **The project's rename to Galaxy Brain** — package `galaxybrain`, commands `gb`/`gbd`/
  `gb-mcp`, brand voice and palette fixed in `branding/BRAND.md`. Some live identifiers
  (state directory paths, the service name, environment variable fallbacks) are deliberately
  left unchanged on already-deployed machines so the rename can't break a running fleet; see
  the Status section of the README for exactly which.

### Fixed

- **A loopback caller is no longer the conductor** (2026-11-27, security). `gbd` used to name
  every connection from `127.0.0.1` the conductor on every route, so anything that forwards to
  loopback (an `ssh -L`, a local proxy or tunnel, the SSH rendezvous topology in CONTRACT
  §16.1-SSH) handed a remote caller the bus, every job's spec and log, and live session output
  with no credential. A bare loopback caller is now anonymous, like an unauthenticated LAN peer:
  `401` everywhere except `/api/health`, which local probes may still read. Local tools present
  a credential like any other caller. A single-user machine that wants the old rule creates
  `loopback-trusted` in the state home. It is off by default and read on every request. The
  shared token over loopback is now judged as legacy, so it counts toward the sunset and leaves
  `legacy-auth` lines. The security review's conditions on c1763b5:
  - anonymous `/api/health` is only `ok`, `version`, `methods` and `routes`, with no
    `X-Fabric-Fingerprint` header; authenticated health is unchanged plus `loopback_trusted`;
  - `loopback-trusted` counts only as a regular file (judged by `lstat`, so never a symlink)
    owned by gbd's uid and not group- or world-writable; anything else is ignored and reported
    as `loopback-trust-ignored`;
  - the opt-in coming on (startup included) is a stderr warning and one `loopback-trusted` bus
    event, and `gb preflight` NOTEs it, or FAILs it on a LAN-bound unit;
  - **migration**: what breaks for SSH tunnels to 127.0.0.1, bare local scripts and browser
    `EventSource`, how to fix and check each, and the fleet's local callers to tick before
    install: [docs/MIGRATION-loopback-identity.md](docs/MIGRATION-loopback-identity.md).

- **`gb selftest` no longer fails — or writes to your real bus — when `GB_STATE`/`GB_BUS` are
  set.** It redirected only the legacy `FABRIC_STATE`/`FABRIC_BUS`, but `GB_*` takes
  precedence over `FABRIC_*` everywhere those are read. So on any machine whose shell exported
  the current names — which the README instructs you to do — the sandbox was silently ignored:
  the command exited 1 with three failures on a clean install, and appended its three phantom
  job events to whatever bus `GB_BUS` pointed at. The bus is append-only, so those could not be
  taken back. Both selftests now redirect through one helper that sets every spelling.
  `gbd --selftest` carried the same defect; its checks read no state, so it failed silently
  rather than loudly.
- **The installer's closing summary no longer contradicts its own output.** A `--no-service`
  run printed "skipped (--no-service)" at the service step and then "service written, not
  started" in the summary two screens later.
- **The installer's PATH advice names the directory it actually installed to.** After
  `--prefix`, it told you to add `~/.local/bin` — which is not where it had just put `gb`.
- **The installer's "not done for you" footer describes the current transport.** It still
  described an SSH reverse tunnel to a rendezvous host, superseded on 2026-08-17 by the
  trusted-LAN design (CONTRACT §16.1 vs §16.1-SSH).
- **`docs/INSTALL.md` no longer tells you to `cd` into a repo directory that does not exist**
  (`~/workspace/agent-fabric`, dead since the rename).
- Docs quoting pre-rename captures now say so where they did not: `docs/INSTALL.md` and
  `docs/ERRORS.md` gained the note `docs/QUICKSTART.md` already carried. The captures
  themselves are left unedited — rewriting measured output to match a later build is how a
  document starts lying about what it measured.

### Changed

- **Working papers moved out of the repo root into [`docs/notes/`](docs/notes/).** The root
  carried 26 markdown files, 19 of them plans, proposals and open questions — deliberation
  mixed in with the front door, so a first-time reader could not tell which files were the
  project and which were its notes. The root is now 7: README, LICENSE-adjacent project files,
  and the two status documents. `docs/notes/README.md` indexes what moved and says plainly that
  these record how decisions were reached, not what shipped, so the contract and the code win
  any disagreement with them. Nothing here was published before and nothing is now — GitHub
  Pages serves `site/`, not `docs/`.
  - Every citation was rewritten with it (48 across `docs/`, `galaxybrain/`, `bin/`, `install/`
    and `tests/`), including four real links in `docs/README.md`. All 89 relative links in the
    repo resolve; `PLAN.md`'s D-numbers and `PROPOSALS-OQ1-3.md`'s measured hardware facts are
    cited from code and docs, so both keep working from their new home.

### Known gaps

- No git tag, no GitHub release, no published package of any kind (no `pip`, no Homebrew tap,
  no signed binary). Install is `git clone` plus a shell or PowerShell script.
- Windows is proven for command jobs; interactive-agent login for agent jobs on Windows has
  not yet been exercised.
