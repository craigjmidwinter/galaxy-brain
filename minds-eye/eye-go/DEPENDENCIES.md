# eye-go dependencies

Written by EC-01 under the security approval B0-3 (`security/RULING-eye-B0-3-go-deps-2026-12-23.md`). Only EC-01 and
ET-01 change `go.mod`, `go.sum`, `vendor/` or this file. Every build after the one networked step is offline
(`tools/eye_build.sh`: `CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local`).

## Toolchain

`go1.27.5 linux/amd64`, pinned in `go.mod` as `go 1.27` with `toolchain go1.27.5`.

## The networked step (B0-3 rules 3 and 4)

Run once on a test machine, 2026-12-23, with
`GOPROXY=https://proxy.golang.org` (no `direct` fallback), `GOSUMDB=sum.golang.org`, no `GOPRIVATE`, `GONOSUMDB` or
`GOFLAGS` from the environment, and a lane-private module cache. Versions were picked by rule: for each direct module,
the newest release with no prerelease suffix whose proxy timestamp is on or before **2026-12-09T23:59:59Z** (14 days
before 2026-12-23). Then `go get` of exactly those versions, `go mod tidy`, `go mod verify` (all modules verified),
`go mod vendor`, and govulncheck.

**A first attempt** of the same script, minutes earlier, stopped part-way: it had also tried Bubble Tea v2 under
`github.com/charmbracelet/bubbletea/v2`, whose `go.mod` declares itself `charm.land/bubbletea/v2`, and it had put
OS-specific imports in one file. It downloaded the same v1 set plus v2's module zip into the lane's cache, vendored
nothing that was kept, and did not reach govulncheck. The second run is the one of record. Both are in the lead's
log; this is stated so that "one networked step" is read as one step in two attempts.

**govulncheck `golang.org/x/vuln` v1.10.0** (the newest release on or before the cutoff), installed into the lane,
never vendored, run against the vendored tree with `-tags eyedeps` so every vendored package is in scope:

| scan | GOOS | result |
|---|---|---|
| symbol | linux | No vulnerabilities found |
| symbol | darwin | No vulnerabilities found |
| symbol | windows | No vulnerabilities found |
| package | linux | No vulnerabilities found |
| module | linux | not run: the script passed a package pattern, which module mode refuses (a usage error, exit 2). The package scan above is the wider of the two the ruling needs |

**Two findings in a required module** (govulncheck v1.10.0, GOOS=windows, `-show verbose`, run
eye-go/20261223T082354Z-1704665 on ET-01's tree; recorded in full on `epic/eye-terminal`). Both are in
`golang.org/x/text` v0.3.8, which this branch carries:

- **GO-2026-6629**: a panic parsing crafted input in `x/text/secure/precis`. Fixed in v0.41.0.
- **GO-2026-5970**: an infinite loop on invalid input. Fixed in v0.39.0.

The eye calls neither, and both are accepted by the security ruling L17, item 4. Raising x/text needs its own B0-3.

## Bubble Tea: v1, provisionally (EPIC-eye-core decision 2)

Bubble Tea **v1.3.11**, lipgloss **v1.1.1**, bubbles **v1.0.1**. v2 exists (bubbletea v2.3.0 by the cutover rule,
lipgloss v2.1.1, bubbles v2.2.2) but only under the import paths `charm.land/bubbletea/v2`, `charm.land/lipgloss/v2`
and `charm.land/bubbles/v2`: the `github.com/.../v2` path is refused by Go because the module names itself
`charm.land/...`. B0-3 approves the `github.com/charmbracelet/*` set by name, so v2 would be a new approval. ET-01
measures key fidelity on both majors and, if it re-opens the choice, brings v2's paths to the security review with its own B0-3
(rule 6). Views keep Bubble Tea's types out of their interfaces until then (decision 2).

Ten-line probe (`tea.NewProgram` with one lipgloss style), `CGO_ENABLED=0 -trimpath -ldflags "-s -w"`, offline:

| target | probe bytes | eye-go skeleton bytes |
|---|---|---|
| linux/amd64 | 3,125,408 | 1,712,288 |
| linux/arm64 | 3,080,352 | 1,704,096 |
| darwin/arm64 | 3,064,562 | 1,688,978 |
| windows/amd64 | 3,346,944 | 1,889,792 |

`internal/deps` (every vendored package, `-tags eyedeps`) builds offline for all four targets.

## Modules in `vendor/`

Licences read from each module's licence file; all are MIT, BSD-2/3, Apache-2.0 or ISC (rule 2). The hash is the
`h1:` line of the module in `go.sum`.

| module | version | released | licence | | hash | needed by |
|---|---|---|---|---|---|---|
| `github.com/atotto/clipboard` | `v0.1.4` | 2021-02-24 | BSD-3-Clause | indirect | `h1:EH0zSVneZPSuFR11BlR9YppQTVDbh5+16AmcJi4g1z4=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/aymanbagabas/go-osc52/v2` | `v2.0.1` | 2023-03-06 | MIT | indirect | `h1:HwpRHbFMcZLEVr42D4p7XBqjyuxQH5SMiErDT4WkJ2k=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/charmbracelet/bubbles` | `v1.0.1` | 2026-11-30 | MIT | direct | `h1:qs8FBY+RDyVk8jjBpRrgD/nHByC4H/zmMKjYA2zmrSw=` | EC-06 (text input, viewport, key help), RO views |
| `github.com/charmbracelet/bubbletea` | `v1.3.11` | 2026-11-30 | MIT | direct | `h1:WwUn0joW0ZisQUYyXsBHcl2LJTOzq9vSevGgDLe0KXk=` | EC-06 (the shell), every view |
| `github.com/charmbracelet/colorprofile` | `v0.4.1` | 2025-12-11 | MIT | indirect | `h1:a1lO03qTrSIRaK8c3JRxJDZOvhvIeSco3ej+ngLk1kk=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/charmbracelet/harmonica` | `v0.2.0` | 2022-04-15 | MIT | indirect | `h1:8NxJWRWg/bzKqqEaaeFNipOu77YR5t8aSwG4pgaUBiQ=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/charmbracelet/lipgloss` | `v1.1.1` | 2026-11-30 | MIT | direct | `h1:VIoGs3r434Pg4i5ce7w4HwUponuyIPuTNwQz9J5tC+A=` | EC-06, every view |
| `github.com/charmbracelet/x/ansi` | `v0.11.6` | 2026-02-04 | MIT | indirect | `h1:GhV21SiDz/45W9AnV2R61xZMRri5NlLnl6CVF7ihZW8=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/charmbracelet/x/cellbuf` | `v0.0.15` | 2026-02-03 | MIT | indirect | `h1:ur3pZy0o6z/R7EylET877CBxaiE1Sp1GMxoFPAIztPI=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/charmbracelet/x/term` | `v0.2.2` | 2025-10-31 | MIT | indirect | `h1:xVRT/S2ZcKdhhOuSP4t5cLi5o+JxklsoEObBSgfgZRk=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/clipperhouse/displaywidth` | `v0.9.0` | 2026-02-01 | MIT | indirect | `h1:Qb4KOhYwRiN3viMv1v/3cTBlz3AcAZX3+y9OLhMtAtA=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/clipperhouse/stringish` | `v0.1.1` | 2025-10-14 | MIT | indirect | `h1:+NSqMOr3GR6k1FdRhhnXrLfztGzuG+VuFDfatpWHKCs=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/clipperhouse/uax29/v2` | `v2.5.0` | 2026-02-01 | MIT | indirect | `h1:x7T0T4eTHDONxFJsL94uKNKPHrclyFI0lm7+w94cO8U=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/dustin/go-humanize` | `v1.0.1` | 2023-01-10 | MIT | indirect | `h1:GzkhY7T5VNhEkwH0PVJgjz+fX1rhBrR7pRT3mDkpeCY=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/ebitengine/purego` | `v0.11.3` | 2026-11-01 | Apache-2.0 | direct | `h1:OB+JLpdm7ioymhyA+6s5kbb/uOuYycAgL8NNTFc5MLg=` | EC-10 only (Security.framework / CoreFoundation, darwin; B0-3 limits it to that) |
| `github.com/erikgeiser/coninput` | `v0.0.0-20211004153227-1c3628e74d0f` **pseudo** | 2021-10-04 | MIT | indirect | `h1:Y/CXytFA4m6baUTXGLOoWe4PQhGxaX0KpnayAqC48p4=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/lucasb-eyer/go-colorful` | `v1.3.0` | 2025-09-08 | MIT | indirect | `h1:2/yBRLdWBZKrf7gB40FoiKfAWYQ0lqNcbuQwVHXptag=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/mattn/go-isatty` | `v0.0.20` | 2023-10-17 | MIT | indirect | `h1:xfD0iDuEKnDkl03q4limB+vH+GxLEtL/jb4xVJSWWEY=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/mattn/go-localereader` | `v0.0.1` | 2022-06-17 | MIT (stated in its README; the module has no LICENSE file) | indirect | `h1:ygSAOl7ZXTx4RdPYinUpg6W99U8jWvWi9Ye2JC/oIi4=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/mattn/go-runewidth` | `v0.0.19` | 2025-09-29 | MIT | indirect | `h1:v++JhqYnZuu5jSKrk9RbgF5v4CGUjqRfBm05byFGLdw=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/muesli/ansi` | `v0.0.0-20230316100256-276c6243b2f6` **pseudo** | 2023-03-16 | MIT | indirect | `h1:ZK8zHtRHOkbHy6Mmr5D264iyp3TiX5OmNcI5cIARiQI=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/muesli/cancelreader` | `v0.2.2` | 2022-06-22 | MIT | indirect | `h1:3I4Kt4BQjOR54NavqnDogx/MIoWBFa0StPA8ELUXHmA=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/muesli/termenv` | `v0.16.0` | 2025-02-21 | MIT | indirect | `h1:S5AlUN9dENB57rsbnkPyfdGuWIlkmzJjbFf0Tf5FWUc=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/rivo/uniseg` | `v0.4.7` | 2024-02-08 | MIT | indirect | `h1:WUdvkW8uEhrYfLC4ZzdpI2ztxP1I582+49Oc5Mq64VQ=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/sahilm/fuzzy` | `v0.1.1` | 2023-05-30 | MIT | indirect | `h1:ceu5RHF8DGgoi+/dR5PsECjCDH1BE3Fnmpo7aVXOdRA=` | transitive, through bubbletea/lipgloss/bubbles |
| `github.com/xo/terminfo` | `v0.0.0-20220910002029-abceb7e1c41e` **pseudo** | 2022-09-10 | MIT | indirect | `h1:JVG44RsyaB9T2KIHavMF/ppJZNG9ZpyihvCd0w101no=` | transitive, through bubbletea/lipgloss/bubbles |
| `golang.org/x/sys` | `v0.51.0` | 2026-12-02 | BSD-3-Clause | direct | `h1:GiQbI5SIsPK6ijvHbEJTccHfVpu1NeUOzk2I0ojkU/s=` | EC-11 (Credential Manager), ET-02 (pty), EC-12 |
| `golang.org/x/text` | `v0.3.8` | 2022-10-11 | BSD-3-Clause | indirect | `h1:nAL+RVCQ9uMn3vJZbV+MRnydTJFPf8qqY42YiA6MrqY=` | transitive, through bubbles (runeutil) |

Modules in the build list but not vendored (test-only requirements of the modules above; not compiled into any
eye-go binary): `github.com/MakeNowJust/heredoc`, `github.com/aymanbagabas/go-udiff`,
`github.com/bits-and-blooms/bitset`, `github.com/charmbracelet/x/exp/golden` (pseudo-version),
`github.com/kylelemons/godebug`, `golang.org/x/exp` (pseudo-version), `golang.org/x/mod` (pseudo-version),
`golang.org/x/tools`. Their `/go.mod` hashes are in `go.sum`.

## Named exceptions to B0-3 (ACCEPTED by the security review, 2026-12-23: `security/RULING-eye-lead-L-questions-2026-12-23.md`, L4)

1. **Three vendored modules are pseudo-versions** (rule 1 says none): `github.com/erikgeiser/coninput`
   (2021-10-04), `github.com/muesli/ansi` (2023-03-16), `github.com/xo/terminfo` (2022-09-10). None has a tagged
   release; each is the exact commit Bubble Tea v1.3.11 or lipgloss v1.1.1 (through termenv) requires, so no
   released version can replace it. All are MIT, years older than the 14-day floor, and checked against
   sum.golang.org. `coninput` is Windows console input; `terminfo` and `ansi` are colour-profile detection.
2. **`github.com/mattn/go-localereader` v0.0.1 has no licence file;** its README says MIT. Used only by
   Bubble Tea's Windows key reader. Recorded as "MIT per README; no LICENSE file".
3. **The v1 `github.com/charmbracelet/*` paths stand for now.** `charm.land/*` (v2) is approved for ET-01's
   measurement probe only (L9), not for vendoring.

These are the only exceptions: the three pseudo-versions are allowed at exactly the versions in `go.sum`, and no
other pseudo-version is allowed.

No `replace` directive exists (rule 5); `CGO_ENABLED=0` everywhere.
