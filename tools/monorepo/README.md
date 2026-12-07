# tools/monorepo — building the galaxy-brain monorepo

> **Retired (2026-11-27).** `assemble.py` built this monorepo once (M5). Its `root/` files are that build's
> snapshots and are NOT kept in step with the live root: the real root README (the lap-2 front door), CI and docs
> have moved on. A run refuses unless `--rebuild` is passed, writes only into a new `--out` directory, and takes the
> commit identity as `--author-name` / `--author-email` (never a hard-coded personal address). Change the live root
> files, never these templates.

`assemble.py` builds the monorepo from the three repositories at pinned SHAs
(monorepo tasks M3 and M5). Run it with `--selftest` to watch it assemble three
toy repos and assert its own proofs.

**`root/` holds the files the monorepo's root will carry, INACTIVE here and
committed so they can be reviewed before M5.** In this repository they sit
outside `.github/workflows/`, so GitHub runs none of them.

| file | becomes | what to review |
|---|---|---|
| `root/ci.yml` | `.github/workflows/ci.yml` | as assembled: the matrix (3.8, 3.12, 3.14 on ubuntu; 3.12 on macos); every layer in every cell; no path filters; the boundary gate over the real tree with `--map docs/BOUNDARIES.md`; a `suite-windows` job (windows-latest × 3.12), enabled under `[ask:20260927-d0bbeb]` option (b). The live `ci.yml` has since dropped the macOS cell and `suite-windows` (2026-12-03, cost): macOS runs from `mac.yml`, Windows from the job scripts on a real Windows host |
| `root/release.yml` | `.github/workflows/release.yml` | tag → `tools/release.py check` → the whole ci.yml matrix → tarball + `SHA256SUMS` |
| `root/pages.yml` | `.github/workflows/pages.yml` | the one path-filtered workflow, a publish trigger (`galaxy-brain/site/**`) |
| `root/VERSION`, `root/CHANGELOG.md` | the root's | one version for all three layers, starting `0.1.0` |
| `root/AGENTS.md`, `root/CLAUDE.md`, `root/README.md` | the root's | the cross-layer brief; `CLAUDE.md` is one line |
