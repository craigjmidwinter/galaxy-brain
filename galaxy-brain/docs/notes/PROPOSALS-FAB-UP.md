# Proposal — `.fabric.yml` + `fabric up`: a project's fabric surface, declared

> **Status 2026-08-18.** Decisions made (the operator): format is **subset-YAML + JSON** (§3); the
> command lives in the write CLI as **`fabric up` / `fabric down`** (`fab` stays read-only), with
> the read view (`fab ps` / the TUI project surface) folding the bus. **BUILT so far:** the
> loader (`agentfabric/projectfile.py` + `agentfabric/yamlsubset.py`), the `up`/`down` orchestration
> (`agentfabric/fabup.py`), **`fabric up`** — proven end-to-end (`.fabric.yml` → resolve `HEAD`
> → post → the laptop claimed + ran it) — and **`fabric down`** (end a project's labelled
> sessions on this machine; ended sessions stay folded as `session-ended`, not removed).
> **Next:** the `fab ps` read surface (the TUI session's).

**Scope split (the operator, 2026-08-18):** the `.fabric.yml` + `fab up` **backend/CLI** is this
session's (plumbing on `main`); the interactive **TUI surface** (a project view / an "up" action
inside `fab`) belongs to `agent-fabric-tui`. This is the contract the two agree on before either
builds — the data model and the CLI shape, so the surface and the backend cannot drift.

## 1. What this is — and what the manifest ruling says it must NOT be

`PROPOSALS-PROJECT-MANIFEST.md` ruled **"not yet"** for a provisioning manifest, and the reasons
are load-bearing here, not overturned:

- **The fabric never provisions.** `requires:` can refuse a job because Postgres is down; nothing
  in the fabric brings Postgres up. `.fabric.yml` does **not** change that — it has no `services:`,
  no `compose:`, no lifecycle-owning keys. A project that needs Postgres invokes `docker compose`
  from its own job/session **argv**, owning it there (with §7's caveats: `-p fabric-<id>`, no
  fixed ports, `down -v` on every exit) — `.fabric.yml` does not model that resource.
- **Description in the repo, authority fabric-side.** `.fabric.yml` *describes* what a project
  puts on the fabric. It grants nothing. `needs:` entries are **requests**; the value must exist
  in the runner's operator-owned `runner.env` or the runner refuses. No `env:` and no values,
  ever — the bus is append-only and replayed forever (§0.5).
- **Pre-claim probes test stable host prerequisites only.** `requires:` in `.fabric.yml` is for
  stable facts (a runtime exists, an arch, a tool version) — never volatile service readiness,
  which is a post-claim concern the fabric has no redispatch loop for.

So `.fabric.yml` is a **thin binding over primitives that already exist** — `fabric session
request` and `fabric post`. It owns no resources, holds no leases, provisions nothing. It is the
"shape that survives" from the manifest ruling §7: convenience over the primitives, with all
authority left where it already lives.

## 2. `.fabric.yml` schema (version 1)

```yaml
version: 1
project: orchard            # identity: a safe slug [a-z0-9-_]; namespaces sessions + tags jobs

# Long-lived sessions the project brings up. Each maps 1:1 to `fabric session request`.
sessions:
  - name: manager             # session name; recorded as <project>/<name> on the bus
    kind: pinned              # pinned | job   (default: pinned)
    select: {os: linux}       # placement selectors, ALL must match (optional)
    labels: {role: manager}   # labels recorded ON the session (optional)
    requires: ["docker --version"]   # STABLE host prereqs, pre-claim only (optional)
    needs: ["ANTHROPIC_API_KEY"]     # credential NAMES — requests, values stay in runner.env
    cwd: /srv/orchard       # a directory ON THE RUNNER (optional)
    command: ["bash", "-lc", "exec orchard-manager"]  # argv, never a shell string; omit = idle shell

# Jobs posted on `fab up`. Each maps 1:1 to `fabric post`. Ephemeral, ref-pinned.
jobs:
  - name: test-suite          # a label for `fab up` output and de-dup (not sent on the wire)
    repo: .                   # a LOCAL git dir on the runner (the fabric does not clone URLs);
                              #   default "." = the project repo path resolved on the runner
    ref: HEAD                 # resolved to a full 40-hex sha at `fab up` time (D-18); a branch
                              #   name or "HEAD" is resolved via `git rev-parse` in `repo`
    select: {os: linux}
    requires: ["node --version"]     # STABLE host prereqs only
    needs: []
    artifact: test-report.txt        # the relative path the job must produce (required)
    timeout: 1800                    # seconds, 1..86400
    command: ["npm", "test"]         # a COMMAND job; XOR with `prompt:`
    # prompt: "run the suite and write test-report.txt"   # an AGENT job (needs agent auth)
```

Rules the loader enforces (total, never raises — returns a list of problems the CLI prints):

- `version` must be `1`; `project` must be a safe slug.
- Each `sessions[]` entry: `name` slug required; `kind` in {pinned, job}; `command` an argv list
  (never a string); `needs`/`requires` lists of strings; `select`/`labels` string→string maps.
- Each `jobs[]` entry: exactly one of `command` (argv list) / `prompt` (string); `artifact`
  required; `ref` defaults to `HEAD`; `repo` defaults to `.`; `timeout` 1..86400 (default 3600).
- Unknown top-level or entry keys are a problem, not silently ignored (a typo'd `requires:`
  that runs nothing is exactly the failure §2 of the manifest proposal warned about).

## 3. The stdlib-only wrinkle — decision needed

CONTRACT §0.1 is **stdlib-only**; there is no YAML parser in the standard library, and PyYAML is
off the table. Two honest options:

- **(A) A hand-rolled YAML *subset* loader** (recommended): block mappings, block sequences, flow
  maps `{k: v}` / flow lists `[a, b]`, scalars, single/double-quoted strings, `#` comments,
  optional leading `---`. It is bounded because the schema is fixed and small, and it is fully
  testable. Keeps the `.fabric.yml` name the operator used. Cost: ~150 lines + a thorough test file, and
  it must refuse the YAML features it does not implement rather than mis-parse them.
- **(B) `.fabric.json`** — parse natively with `json`. Zero parser risk, but a worse authoring
  experience and not the name the operator used.

**RULED (A):** subset-YAML + JSON. The loader tries `json.loads` first (JSON is valid subset-YAML,
so it never mis-parses), then the strict subset parser (`agentfabric/yamlsubset.py`), which
accepts the block/flow/scalar shapes above and **refuses everything else by name** (tabs, block
scalars `| >`, anchors/aliases/tags `& * !`, explicit keys `?`) rather than guessing. So
`.fabric.yml` and `.fabric.json` both work.

## 4. CLI shape

```
fabric up   [-f FILE] [--repo-local DIR] [--select k=v]... [--only sessions|jobs] [--dry-run] [--json]
fabric down [-f FILE] [--json]                 # NEXT
fab ps      [-f FILE] [--project NAME]         # NEXT — the TUI session's read surface
```

**The requester wall shapes what `down`/`ps` can do.** CONTRACT §4.1 fixes `requester` to
`conductor`, so a **job cannot carry a project identity on the bus** — only sessions can (via
labels). So `fabric up` tags each **session** with a `project` label (found later by `down`/`ps`),
while **jobs are fire-and-forget**: `up` posts them and prints their ids, and they then belong to
the fleet like any other posted job (`fabric cancel <id>` to stop one; they are ephemeral and
finish on their own). `down` and `ps` are therefore **session-oriented**, which is correct —
sessions are the long-lived things a project brings up and later tears down.

- **`fab up`** — load the file (default `./.fabric.yml`); resolve every job's `ref` to a full sha;
  `dispatch.request_session(...)` each session and `dispatch.post(...)` each job (posting judges
  the target's `/api/health` exactly as `fabric post` does). `--select k=v` augments every entry's
  selectors; `--only` limits to one kind; `--dry-run` prints the fully-resolved requests/posts and
  touches nothing. Output: one line per entry — `requested <name> -> <runner>` /
  `queued <job_id> -> <runner>` / `refused <name>: <reason>`.
- **`fab down`** — end the project's declared **sessions**. NOTE the honest limit: `session end`
  is **local-only** (a runner is GET-only; there is no remote end — CONTRACT §16.28), so `fab
  down` ends sessions this machine owns and, for sessions on other runners, prints the `fabric
  attach` line a human runs there. Still-queued jobs tagged to this project are cancelled by
  append (`job-cancel-requested`); running jobs are ephemeral and left to finish.
- **`fab ps`** — read-only: fold the bus for sessions/jobs whose subject/requester belongs to this
  project. No network. This is the seam where the **TUI surface** plugs in (an interactive project
  view over the same fold).

## 5. Ownership boundary (backend vs surface)

- **Backend (this session):** `agentfabric/projectfile.py` — pure `load(path) -> ProjectFile` with
  `.problems`, `.session_requests()`, `.job_posts()`; the `fab up/down/ps` command logic; the ref
  resolution (`git rev-parse`); tests. All plumbing, no curses.
- **TUI surface (agent-fabric-tui):** any interactive project view or in-`fab` "up" action, built
  on `fab ps`'s fold and the same `projectfile.load`. The backend returns data; the surface
  renders and drives it.

## 6. Not in scope (deliberately, per the manifest ruling)

No services/containers/provisioning; no resource leases or orphan collection (the fabric has
neither — §7 of the manifest ruling); no volatile-health-derived placement; no authority in the
repo file. Those remain out until the operational contract §6 of the manifest ruling names exists.
