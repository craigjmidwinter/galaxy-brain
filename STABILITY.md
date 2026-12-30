# Stability policy

Galaxy Brain, Brainstem and Mind's Eye ship as **one version**: the root [`VERSION`](VERSION), the tag `v<VERSION>`,
and one root [`CHANGELOG.md`](CHANGELOG.md). `tools/release.py versions` enforces the one version in every CI cell.
This file defines what that number promises.

**Status:** adopted from the first public release, v0.1.0 (2026-12-07), from the C2 proposal (2026-11-27). Both parts that were
policy before code are now enforced in CI: the event `schema` marker and the surface gate (`tools/stability.py`).
Each section below names the job and the test that hold it.

## Public API

These surfaces are covered by the rules below. Anything not listed is internal.

1. **gbd HTTP:** every route in [`galaxy-brain/docs/API.md`](galaxy-brain/docs/API.md), including its method, auth,
   query parameters, status codes, documented body fields, the `X-Fabric-*` headers, and the GET-only/405 rule.
2. **stemd HTTP:** every route in `brainstem/docs/API.md` (the stemd reference). **A route is public only if it is
   documented there.** An undocumented route is internal and may change in any release.
3. **CLI:** every entry point in [`MANIFEST.json`](MANIFEST.json), with its documented subcommands and flags, its exit
   codes, and the key names and types of `--json` output. Human-readable output is not covered.
4. **gb-mcp:** the tool names and their input and output schemas in [`galaxy-brain/docs/MCP.md`](galaxy-brain/docs/MCP.md).
5. **Bus events:** the line format, the ten base keys, the payload keys, the `session` prefixes, every documented
   state (event kind) and every documented payload field ([`galaxy-brain/docs/EVENTS.md`](galaxy-brain/docs/EVENTS.md),
   [`brainstem/schema/events.md`](brainstem/schema/events.md)).
6. **Input documents:** the job spec, the session spec, the envelope and the project file, each with its own `version`.
7. **Federation:** mirroring (`origin`, `origin_offset`, the identity rule), the peer record keys, and the bus-fetch
   offset semantics.
8. **Environment variables** documented as configuration (`GB_STATE`, `GB_BUS`, and so on).
9. **Operator config files** in the state home: `operator.json` (who the operator is: `name`, `board_login`,
   `overview_actor`, and the optional `s1_fallback_before`) and `answer-keys.json` (the answer route's trust root:
   `keys`, `keys_url`), each carrying
   `"version": 1` ([`brainstem/docs/API.md`](brainstem/docs/API.md)). A **minor** release may add optional keys; a
   reader ignores keys it does not know. Removing or renaming a key, or changing what one means, needs a **major**
   version of the file: the reader refuses an unknown major version and says why. `infra-members` and
   `lease-relays` are plain line formats, covered the same way.

### Control and sensitive routes: published, never stable

Some stemd routes act as the operator or can expose secrets. They are **documented, so that nobody has to discover
them, but they are internal and unstable**: this policy makes no promise about them, and they may change or disappear
in any release. They are listed in the "Unstable HTTP routes" section of
[`brainstem/SECURITY.md`](brainstem/SECURITY.md#unstable-http-routes), linked from the stemd API reference, and never
in the stable reference itself. That section states what each route can do, which routes are loopback-only, and the
credential the rest need off loopback:

| route | power |
|---|---|
| `/api/type`, `/api/press`, `/api/send`, `/api/enqueue` | run commands as the operator |
| `/api/pane/` | terminal text, which may include secrets |
| `/api/transcript` | a session's transcript |
| `/api/unlock` | needs the LAN token |
| `/api/secret-inventory` | secret names only; there is no read path for values |
| `/api/sessions-index`, `/api/focus` | read only: every session stemd knows, with its records, and where the operator last pointed the mirror |

The release conditions on these routes (a local-only default bind, scoped tokens refused on type, pane and unlock, and
no route that returns a secret value) are security requirements, tracked in `brainstem/SECURITY.md`, not stability
promises. The surface gate lists these routes as `unstable: true`.

## Versioning while the version is 0.x

- **PATCH** (0.2.0 to 0.2.1): bug fixes, docs, and changes that bring behaviour back to what is documented. A patch
  never adds, removes or changes a public surface.
  One exception: a security fix may make an existing flag or route refuse more than it did, when the old behaviour broke a safety
  promise in these docs. The changelog says so under Security.
- **MINOR** (0.2 to 0.3): may add surfaces, such as routes, flags, event kinds, optional fields or new commands. It
  may remove or change a surface only after the deprecation rule below has been met.
- **1.0 and later:** a breaking change requires a major release. Pre-release tags (`-rc.N`) promise nothing.
- **Federation:** within one MINOR, peers at any PATCH interoperate. Peers at different MINOR versions are not
  supported in 0.x. `/api/health` reports each node's `version`.

## Deprecation

A public item is removed or changed incompatibly only when all of these hold:

1. a `Deprecated` entry in the root CHANGELOG, and a katra entry tagged `layer:<name>`, name the item, its replacement
   and the earliest removal version;
2. the deprecation shipped in a released MINOR, and the removal lands at least one MINOR later (deprecated in 0.N,
   removed in 0.N+1 at the earliest);
3. while deprecated, the item warns at runtime:
   - **CLI:** one line on **stderr** (never stdout, so `--json` stays clean). The exit code does not change.
   - **HTTP:** `Deprecation` and `Sunset` response headers (RFC 9745, RFC 8594).
   - **Events:** a documentation notice only, because a bus line cannot warn its reader.

## Event schema

- Every event a stack component writes carries the top-level key `"schema"`, outside the ten base keys. An event
  without the key is schema 1, because the bus is append-only and old lines stay as they were written.
  - **What the number means: the version of that line's shape, for its kind.** The grant lines (`grant-recorded`,
    `grant-revoked`, `ruling-recorded`) are at 2: their top-level `"schema": 2` is fleet-grant's, written flat on
    the base keys (`brainstem/schema/events.md`, Grants), and they are left exactly as they are. Every other kind is
    at 1. A line without the key is 1. **No generic reader refuses a number above 1:** only a reader that knows a
    kind may judge that kind's number.
  - **The writers now stamp it.** It is added at the write point (`galaxybrain.bus.append`,
    `_stem.append_event`, and the few direct writers: `stem-open`, `stem-focus`, the `stem-hook` fallback and
    `cc-flag.sh`), never in a constructor, and a number the writer already set is kept. `stem-grant` writes its
    own lines unchanged. Readers use `galaxybrain.events.schema_of` or `_stem.event_schema`, where missing means
    1. A federation mirror copies a peer's line verbatim and does not stamp it.
  - **Enforced by:** the CI job `suite` (`.github/workflows/ci.yml:75`, every cell) runs
    `galaxy-brain/tests/test_event_schema.py`, which fails when a galaxybrain writer omits the key
    (`test_append_stamps_every_line`, `test_no_writer_in_the_package_skips_the_marker`, lines 97 and 152) and when a
    generic reader refuses a number above 1 (`test_generic_readers_accept_a_number_above_one`, line 125). The same job
    runs brainstem's `run-tests.sh` (`.github/workflows/ci.yml:78`), whose `stem-hook --selftest` checks every
    brainstem writer and scans `bin/` for an unstamped one (`brainstem/bin/stem-hook`; the assertion is "the scan must catch an unstamped writer").
- **Additive changes keep the number:** a new state, a new optional payload field, or a new payload key (one payload
  key per line still applies). This is the "additive only" rule `brainstem/schema/events.md` already states.
- **The number goes up** when a field is removed, renamed or retyped, when a field becomes required, or when a state
  changes meaning. That is a public break under the deprecation rule.
- **Consumers must ignore unknown top-level keys, unknown payload fields and unknown states.** `events.validate` is a
  gate for writers; do not run it on lines you read.
- **Input documents are the opposite: strict.** An unknown key is refused. A new key bumps that document's own
  `version`, and an older receiver refuses the newer version with a message that names both numbers.

## Not stable

These may change in any release, without notice:

- Python modules and their names: `galaxybrain.*`, `mindseye.*`, `brainstem/bin/_stem*.py`, `tools/`.
- Every `--selftest`, `tests/`, `fixtures/`, `brainstem/vendor/` and `katra/`.
- The state-directory layout, apart from the bus file, and caches (`fab-bus-index`, `sessions-index`, the recall and
  memory schemas).
- `msg` text and every human-readable string; the `Server` header; JSON key order.
- TUI layout and rendering; dashboard panels and any hosted operator surface.
- Charters and templates under `brainstem/charters/`.
- The control and sensitive stemd routes listed above.

## How this is checked

**Enforced by** the CI job `surface` (`.github/workflows/ci.yml:310-326`): its fault test, `check` and `compare`.
`tools/stability.py` generates a surface file from the code (argparse trees, `MANIFEST.json` entry points, event
states and keys, the gbd and stemd route tables, input-document versions), fails CI on an uncommitted diff, and
compares it with the last tag: a removed or changed item needs an earlier `Deprecated` entry and a higher MINOR, an
added item needs an `Added` line, and a PATCH with any surface change fails. A flag or argument that only accepts more (new choices, or a
flag that became repeatable) counts as added.

- **What ships now:** `tools/stability.py generate` writes [`docs/SURFACE.json`](docs/SURFACE.json) from the
  code. It covers:
  - the `MANIFEST.json` entry points;
  - each entry point's argparse tree: subcommands, flags, positionals, nargs, choices and `required`. Hidden flags,
    help text and defaults are not surface;
  - the gbd and stemd route tables, with the control routes above marked `unstable: true`;
  - the event surface: the ten base keys, the payload keys, the `session` prefixes, every state galaxybrain writes,
    every kind `brainstem/schema/events.md` documents, and each kind whose `schema` is not 1;
  - the `version` of each input document (job spec, envelope, project file).

  The CI job `surface` runs `tools/stability.py check`, which fails with the diff when the committed file is stale.
  It first runs a fault test proving that an added flag, an added route and an added event state each fail it. An
  entry point that does not parse with argparse (`fab`, `eye`, `stem-usage-capture`) is recorded as
  `{"argparse": false}`: its flags are not captured yet.
- **The comparison with the last release:** `tools/stability.py compare` reads the surface, `VERSION` and
  `CHANGELOG.md` at the newest `v*` tag and applies the rules above. Each item is named by what a CHANGELOG line
  would mention (a flag, a route path, a state), and that word must appear under `### Added` in the new version's
  section, or under `### Deprecated` in an earlier one. Unstable routes are left out. With no tag yet, or no surface
  file at the tag, it says so and passes. CI runs it on every push to `main`, on every pull request, and when `release.yml` calls it; see `docs/CI.md`.
