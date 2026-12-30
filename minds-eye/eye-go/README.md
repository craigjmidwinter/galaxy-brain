# eye-go

The Go eye: one static binary per target that talks to stemd over `eye-contract/1` and draws the
fleet, the mirror, the two-up and the asks. It shares no code with the Python eye in `../mindseye/`,
which stays the default until `PARITY.md` passes and the cutover (plan: `EPIC-ship.md`, SH-08).

Status: **in progress; nothing installs it yet**. The views and the read-only build are in this tree;
sending from it is not. `eye-go` with no stemd configured says so and exits 3.

## Build

Everything builds offline from the committed `vendor/` tree:

```sh
tools/eye_build.sh                 # this host's target
tools/eye_build.sh --all           # linux/amd64 linux/arm64 darwin/arm64 windows/amd64
tools/eye_build.sh --all --tags readonly
```

The script sets `CGO_ENABLED=0 GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local`, so a build that
needs the network fails. Binaries go to `dist/` (git-ignored), one `BUILT <path> <bytes>` line each.

Run the builds and tests on a machine that runs no stemd you depend on.

## Dependencies

`go.mod`, `go.sum` and `vendor/` are written by two stories only, EC-01 and ET-01, each under one
supply-chain approval (B0-3). `DEPENDENCIES.md` lists every module with its version, licence,
`go.sum` hash and the story that needs it. `internal/deps` holds them in the module before any story
imports them; it is built only under the `eyedeps` tag, which no build sets.

## Exit codes

| code | meaning |
|---|---|
| 0 | ok |
| 2 | usage |
| 3 | no stemd configured, or the configured one cannot be used |
