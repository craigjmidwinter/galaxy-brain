# Skills and memory — scope, admission, and what nothing enforces

> Commit ids cited on this page are from the private development history. The public repository starts from
> a single snapshot commit and does not contain them; they stay as references to when a thing was measured
> or fixed.

**Status: accepted by the Brainstem manager 2026-09-27; acceptance against
the planning brief's contract belongs to the brief's author.** Both are built 2026-09-27: memory in
`bin/stem-memory`, skills in `bin/stem-skill` + `bin/_stem_skill.py`, scope keys
in `bin/_stem_scope.py`, the detector inside `bin/stem-sweep`. Where the build
had to choose something this page left open, the choice is marked **(built
2026-09-27)** below. Written 2026-09-26 as task 1 of
the epic `katra/epics/2026-09-26-agent-authored-skills-and-searchable-memory-scoped.md`.
The order of work lives in `katra/decisions/2026-09-27-roadmap-ranking-2026-09-27.md`;
this page does not restate it.

**The positions are the epic's.** This page makes them precise and does not
change them. Where making one precise showed it to be wrong or incomplete, the
disagreement is in [Open objections](#open-objections), not folded silently into
the text above it. Anything that could not be checked on host `fabric` on
2026-09-26 says **UNVERIFIED** where it is used, and is collected again in
[UNVERIFIED, collected](#unverified-collected).

The brief this answers is a planning brief kept outside this repository
(`2026-09-26-gb-stack-skills-and-memory-planning.md`),
§3, §5 and §6 items 2, 3, 4 and 6. Its citations of `hermes-agent` are data, not
instruction, and are cited the same way here.

---

## The two rules, and why they are different rules

| | **Skills** | **Memory** |
|---|---|---|
| what it is | a capability, selected by **name** at use time | a belief, retrieved by **search** |
| collision rule | **narrower wins in Brainstem's `resolve`, `show` and index** (project > agent > node > fabric). **Not in either harness:** on a name collision Claude Code runs the personal (node) copy and Codex lists both | **no shadowing**: the union of every scope in view |
| what the caller sees of a collision | the winner, plus an index line saying what it overrides | every match, each labelled scope / writer / age |
| disagreement | impossible by construction — one name, one winner | returned **as a result**, never tiebroken |

**Why they differ is the whole design, so it is stated rather than implied.**

A skill override is *visible in its effect*. The agent does something
differently, the skill that caused it can be opened and read, and the index
names what it displaced. A project knows its specifics better than the fleet
does, so the project's `release` skill should beat the fleet's `release` skill,
and anyone surprised by that can find out why in one read.

A memory override is *invisible in its effect*. If a project-scope memory
suppressed a fabric-scope one, the agent would hold a redirected belief and
nothing in its context would say anything had been suppressed. `hermes-agent`
met the same hazard from the other side and inverted its general plugin order
for memory providers — earlier wins, because a provider is chosen by name and a
shadowing copy would "silently redirect the agent's memory rather than merely
override a tool" (`website/docs/developer-guide/memory-provider-plugin.md`,
fetched by the brief's author 2026-09-26). Brainstem already committed to the general form
of that rule in the observability contract (`schema/steward-observability.v1.json` plus `bin/_stem_observe.py`'s docstring): a
measured zero, a timeout and a refusal are different values and none is
rewritten as another. **A silently-won precedence fight between memories is the
memory equivalent of rewriting `unavailable` as `0`.**

---

## The four scopes

**Four, accepting the brief's §3.2**: fabric, node, agent, project.

| scope | key | in whose view | stored (v1) | skill admitted by | status |
|---|---|---|---|---|---|
| **project** | normalised `origin` remote, or `unkeyed:<realpath>` | every session whose cwd resolves to that key | `$state_home` on each node | the owning project session | v1 |
| **agent** | the logical session identity, `actor()` | that identity only | `$state_home` on each node | that agent | v1 — see the identity gap below |
| **node** | hostname | every session on the host | `$state_home` | the Director session on that host | v1 |
| **fabric** | the literal `fabric` | every session on every admitted node | not built | **The operator, by a file line** | **gated** |

`$state_home` is `$CC_COCKPIT_STATE`, else `~/.cockpit` (`bin/_stem.py`
`state_home()`). On `fabric` it is `~/.fabric`, measured in this
session's environment 2026-09-26; `docs/NOTIFY.md` records that this is true
on `fabric` only and that the Windows machine uses `~/.cockpit`.

### The caller's view

A caller's view is the set `{project(cwd), agent(actor()), node(hostname)}`,
plus `fabric` once it is ungated. A scope the caller cannot key — no git
repository, no agent identity — is **not silently dropped from the view**; it
appears in every search result with status `unavailable` and the reason. See
[Memory](#memory-union-with-provenance) for why that matters.

### Project identity — the remote, never the directory

**The obvious implementation keys on cwd, and on this fleet it is wrong.**
An alias inventory kept outside this repository (`ALIASES.md`, 2026-08-25) lists seven directories whose name
is not their repo — `devlog/` is `alice/katra`, `agent-fabric-tui/`
is a second checkout of `galaxy-brain` — and three dead-name symlinks. It also
turns out to be host-dependent: `devlog/` and `sett/` do not exist under
`~/workspace` on `fabric` at all (checked 2026-09-26), so a
directory-keyed scope would not even name the same project on two nodes.

The key is computed as:

1. `git -C <cwd> rev-parse --show-toplevel` → repo root. Not a repository → the
   project scope is `unavailable`, reason `cwd is not inside a git repository`.
2. `git -C <root> remote get-url origin`. **`origin` only.** A repo with other
   remotes and no `origin` is unkeyed — choosing among remotes is a guess.
3. Normalise: drop the scheme (`https://`, `ssh://`, `git://`), drop any
   `user@`, turn the scp form's `:` into `/`, drop a trailing `.git` and `/`,
   lower-case the host. On `github.com` lower-case the whole key, because GitHub
   owner and repo names are case-insensitive (`ALIASES.md` lists
   `alice/ResumeWiz`). On any other host the path is kept verbatim.

   | remote | key |
   |---|---|
   | `https://github.com/alice/brainstem.git` | `github.com/alice/brainstem` |
   | `git@github.com:alice/brainstem.git` | `github.com/alice/brainstem` |
   | `ssh://git@GitHub.com/alice/ResumeWiz` | `github.com/alice/resumewiz` |

4. **No `origin` → `unkeyed:<realpath of repo root>`.** The prefix is part of
   the key, so an unkeyed project can never merge with a keyed one, and every
   result carrying it prints `unkeyed`. When the repo later gains an `origin`,
   its unkeyed records stay under the old key; they are not migrated
   automatically, because a migration is a claim that the two are the same
   project and only the owning session knows that.

Consequences stated so nobody discovers them: two worktrees or two checkouts of
one remote share a project scope (`agent-fabric-tui/` and `galaxy-brain/` would
be one project — correct, they are one repo). A fork with its own `origin` is a
different project. A submodule is keyed by its own remote, not its parent's.

### Declared layers — one repository, several projects (built 2026-09-27, M1)

**Ruled by the reviewer under delegation, `[ask:20260927-f1937c]`: option A,
per-layer keys**, for the monorepo that puts galaxy-brain, brainstem and
minds-eye behind one remote.

- **The declaration.** A repository may commit `.stem/projects`, one path per
  line relative to its root (`#` comments allowed). A line that is absolute,
  contains `..`, or is empty between slashes is **refused and reported**, never
  guessed at (`bin/_stem_scope.py` `declared_layers()`).
- **The key.** A cwd inside a declared path keys `<remote>#<path>`. With
  nested declarations, the deepest one that contains the cwd wins. The repo
  root, or any undeclared directory, keys `<remote>` alone.
- **No file, no change.** A repository with no `.stem/projects` keys exactly as
  before, and every existing key and test is unchanged.
- **Renaming a checkout changes nothing.** The path is declared by the
  repository and committed, not taken from a directory name.
- **A layer's view holds BOTH project keys, narrowest first** (binding
  condition 1): `<remote>#<layer>`, then `<remote>`. Memory searches both, so
  root knowledge is readable from every layer, and it still never orders by
  scope. Without this the ruling would in effect be option B.
- **Skill precedence, stated once** (binding condition 2): layer project >
  root project > agent > node > fabric (`_stem_scope.rank()`).
  - Layer project skills materialise into `<repo>/<layer>/.claude/skills` and
    `<repo>/<layer>/.agents/skills`: Claude Code's documented "Nested"
    location and Codex's `$CWD/.agents/skills`.
  - Root project skills go into `<repo>/.claude/skills` and
    `<repo>/.agents/skills`.
  - A root/layer name clash is materialised and reported as `skill-collision`
    for both harnesses. Codex lists both, per its docs. **Claude Code's order
    between the repo root and a nested directory is UNVERIFIED**, because its
    published text ranks enterprise, personal and project only, and the
    collision says so.
- **Why not one shared project key (option B):** admissions are keyed
  `(scope, key, name)`. At one shared key, a second layer admitting the same
  name would retire the first layer's skill without an error (Codex's finding).
  Per-layer keys keep both, and the selftest covers layer vs layer and layer vs
  root.
- **Writing at the root from inside a layer:** `stem-memory write --scope
  project --root` and `stem-skill stage|admit|retire --root`.
- **The orphans.** The monorepo's new remote orphans every project-scoped
  memory and admission under the old repos' keys. The decision is **re-key**:
  - `stem-memory rekey --from OLD --to NEW` writes copies carrying `rekeyed-from
    <id>`, the original writer and the original `written_at`, and **keeps the
    old rows**.
  - `stem-skill rekey --from OLD --to NEW` re-admits the same hash under the
    new key and retires the old admission.
  - Both are owner-run, idempotent, and refuse a key outside the caller's
    view.
  - The keys they need exist only once the remote changes, so they are **run
    at the monorepo cutover (M6)**, after re-walking the whole store and fold.
    Measured on `fabric` 2026-09-27: 1 memory and 1 admission to carry.

### Agent identity — the session, not the pane or the harness

**Key: `_stem.actor()`** — `KATRA_AUTHOR`, which `stem-open` exports into every
session it creates (`bin/stem-open`, the `new-session` call), falling back only
to the perch home label for a borrowed pane. It is not a pane id, not
`@cc_session_id` (a harness conversation id, new on every `/clear` and every
rehost), and not `@stem_harness`. So rehosting a session between Claude Code and
Codex keeps its agent scope, which is the property
the stack-boundaries map's release check 7 asks of subscriptions:
"Brainstem resolves the current pane and harness at delivery."

`actor()` deliberately refuses `#{session_name}` as a fallback — perch moves
panes between sessions, so a derived name would attribute a borrowed pane to
perch (`bin/_stem.py`, `actor()` docstring). This page keeps that refusal.

**The gap, measured, and it lands on exactly the sessions the scope is for.**
On `fabric` 2026-09-26, `tmux show-environment -t <s> KATRA_AUTHOR` answered
`unknown variable` for two co-located supervising sessions and
`brainstem`. None of the three was created with it. So today, agent scope
would be `unavailable` for both supervising sessions whose co-location motivated it
(the brief's §3.2). v1 must not paper over that with a derived name; it reports
`unavailable: no agent identity (KATRA_AUTHOR unset)`, refuses agent-scope
writes, and the fix is to create those sessions through a path that exports the
variable. Which path creates those supervising sessions (`gb sessions` is Galaxy
Brain's) is **UNVERIFIED** from this host.

**Agent scope is a retrieval filter, not confidentiality, and it says so in
every place it is introduced.** Measured 2026-09-26: the two supervising
sessions both run as the same uid on host `fabric`. Either can
open `memory.db` directly, run `sqlite3` against it, or set `KATRA_AUTHOR` to
the other's name. What agent scope buys is that one session's judgements do
not turn up in the other's *ordinary search results* by accident.
It does not stop a process that wants them. Isolation would need separate OS
users; that is out of scope.

### Node identity

**Key: the short hostname** (`socket.gethostname()` up to the first `.`).
Measured 2026-09-26: `fabric`, identical to Galaxy Brain's
`~/.fabric/runner-name`. For local scopes the key is only a label — the store is
on the node already. It starts to matter only when fabric scope distributes
records, and reconciling it with Galaxy Brain's peer name is that seam's
question, not this page's.

**Node scope is shared by every agent on the machine** — stated in the same
sentence as the scope, per the brief's fallback wording, because on `fabric` that
means both supervising sessions.

### Fabric scope — specified here, gated in the ranking

Fabric scope is specified below so the local design does not paint it into a
corner. **It is not rankable** until both gates in the ranking clear: (a) a
rotation receipt for the Windows machine — an evidence file (2026-09-26, containment not started) measured the exposed
identity still `ADMITTED: yes` and `~/.fabric/admitted-peers` unmodified since
2026-09-13 23:26:05 UTC — and (b) the Galaxy Brain owner's receipt on the
distribution seam. Until then every fabric-scope search returns `unavailable` with the reason
`_stem_scope.FABRIC_GATE` ("gated: fabric scope waits on the runner key-rotation receipt and the Galaxy
Brain seam receipt (katra roadmap-ranking-2026-09-27)"), and nothing is materialised from it.

---

## Skills: narrower wins in Brainstem's resolve and index — not in either harness

**Qualified 2026-09-27 where it is written** (the reviewer's verdict, Gap 1). This
section's rule is exact in `stem-skill resolve`, `stem-skill show` and the
index. Where a skill actually runs, the harness's own documented rule
decides instead: Claude Code runs the personal copy over the project copy, and
Codex lists both. See "Narrower-wins holds in Brainstem, and in neither
harness". Every collision is reported as `skill-collision`, carrying the rule of
the harness it happened in.

**Resolution, for one caller and one skill name:** collect every *admitted*
skill with that name from the scopes in the caller's view; the winner is the
one from the narrowest scope, in the order project > agent > node > fabric.
There is no tie within a scope: a scope holds at most one admitted skill per
name, and admitting a second is a replacement (the first is retired on the
bus).

**Staged, retired and unadmitted skills are never candidates.** Resolution sees
admitted skills only.

**What makes an override readable** — the reason narrower-wins is acceptable
here — is that the index records both sides: the winner is listed with
`overrides: node/release`, the loser with `overridden in: project <key>`. An
override that the index did not show would be the invisible kind this page
exists to prevent.

**Whether the harness honours it is a separate question**, answered under
[Materialisation](#materialisation--what-the-harnesses-actually-read) and in
Objection 1. Short version: narrower-wins is exact in Brainstem's own surfaces
(`stem-skill resolve`, `stem-skill show`, the index). What a harness loads
depends on which directories the skill was written into and on the harness's
own collision rule, which the published docs answer and which is **not**
narrower-wins in either (see "Narrower-wins holds in Brainstem, and in neither
harness").

---

## Memory: union with provenance

### A record

Append-only. Nothing is updated in place.

| field | type | meaning |
|---|---|---|
| `id` | text | unique; time-sortable |
| `scope`, `scope_key` | text | where it lives, per the table above |
| `subject` | text, optional | a writer-chosen key for *what the memory is about* — the only thing disagreement can be detected on (below) |
| `body` | text | the memory |
| `writer` | object | `actor`, `role` (`KATRA_AUTHOR_ROLE`), `harness`, `host` — captured at write, stored verbatim, never re-resolved (same rule as `bin/_stem.py`'s authorship block: "captured at creation, stored verbatim, never resolved later") |
| `written_at` | timestamp | writer's clock |
| `stale_after_seconds` | int, optional | the writer's own freshness budget |
| `source_ref` | text, optional | commit, path, bus offset — enough to re-check. Never a credential-bearing URL (contract §3) |
| `retracts` | id, optional | this row withdraws an earlier one |

**Retraction is not shadowing.** A writer may withdraw its own memory with a new
row. A memory in one scope can never suppress one in another, and there is no
operation that expresses "prefer mine".

### A search result

The shape takes the observability contract's value model rather than inventing
one: the observability contract, `schema/steward-observability.v1.json` plus
`bin/_stem_observe.py`'s docstring. Memory is built first (ranking of
2026-09-27), so observability reuses these statuses, not the other way round.

**Per scope in the view, exactly one of:**

| status | means |
|---|---|
| `fresh`, `count: N` | the scope was searched; `N` may be `0`, and **(`fresh`, `0`) is measured zero** — the contract's own encoding. The status names are imported from `bin/_stem_observe.py`, not re-spelled (built 2026-09-27) |
| `unavailable` + reason | could not be searched — store unreadable or locked, no key (no repo, no agent identity), or gated |
| `unauthorised` + reason | the caller named a scope outside its view (another agent's) |
| `invalid` + reason | the store answered but failed the schema version |

**Per match:** `scope`, `scope_key` (with `unkeyed` visible), `writer`,
`written_at`, `age_seconds` — always — and `freshness.state`:

- `fresh` / `stale` only when the writer declared `stale_after_seconds`;
- `unknown`, reason `no budget declared`, otherwise. Age alone does not make a
  memory stale — a two-year-old fact about a protocol may still be true — so a
  budget nobody declared is not invented at read time.

**Ordering is by text rank, then recency. Scope is never an ordering key.**
Sorting narrower-first would reintroduce shadowing through the back door: the
top result is the one that gets believed.

**Disagreement is a result.** Where two or more non-retracted matches share a
`subject` and their `body` differs (byte comparison after whitespace
normalisation), they are also returned together as
`conflicts: [{subject, ids}]`. No member is marked the winner. Without a
`subject`, disagreement cannot be *detected* — FTS5 is lexical — and the union
itself is the answer: the reader sees both, labelled. That limit is stated in
[gaps](#not-doing-and-gaps-left-open), and it is Objection 2.

**A store that does not exist yet is a measured zero, not `unavailable`**
(clarified 2026-09-27, when built): only a write creates `memory.db`, so its
absence means nothing was ever written. An unreadable or locked store is
`unavailable`; a store at a schema version this reader does not know is
`invalid`.

**Fabric is reported, not counted, while gated.** It appears in every result as
`unavailable` with the gate as its reason and `in_view: false`, and does not
turn a measured zero into exit `4` — otherwise exit `2` could never occur on any
host until the gate clears. It enters the view, and the exit rule, when ungated.

**Stemming (built 2026-09-27):** the index uses FTS5's `porter` tokenizer, so
`deploy` finds `deploys` and `deployed`. English-only. `stem-recall` does not
stem, on purpose — it hunts exact strings in transcripts.

**Exit codes keep "found nothing" apart from "could not look":** `0` matches;
`2` zero matches and every scope in view was searched; `4` zero matches and at
least one scope was `unavailable`, `unauthorised` or `invalid`. `1` usage. The
split is the contract's "`value: 0` must never stand for timeout, no
permission" applied to a process exit.

---

## The admission lifecycle

**Authoring is not admission.** Writing a skill file must not cause anything to
load it. `hermes-agent`'s wording is the property: discovery enumerates, and
"nothing runs until `memory.provider` names it".

```
authored ──stage──▶ staged ──admit──▶ admitted ──materialise──▶ materialised
                     (no harness       (a record on the bus,     (a copy in a
                      reads this)       or a line in a file)      harness dir)
                                           │
                                           └──retire──▶ retired (copies removed)
```

**Staging** is `$state_home/skills/staging/<scope>/<key>/<name>/`. No harness
reads it: it is not under `~/.claude` or `~/.codex` or any repo. `stem-skill
stage` copies the author's directory in and refuses (code) when:

- `SKILL.md` is missing, or its frontmatter lacks `name` or `description` —
  both harnesses require both (Codex: its bundled
  `~/.codex/skills/.system/skill-creator/SKILL.md`, "Required name and
  description"; Claude Code: every skill under `~/.claude/skills/synced/`
  carries both, observed 2026-09-26);
- the directory contains a symlink — the hash would cover a pointer, not the
  bytes that run;
- `name` is not the directory name.

**The content hash** that every later step refers to: SHA-256 over each regular
file in the skill directory, in byte-sorted relative-path order, feeding
`<relpath>\0<size>\0<bytes>` for each. Lower-case hex, written `sha256:<64 hex>`.
Any change to any byte is a new hash and so a new admission.

### Who admits, at each scope, and where it is recorded

| scope | who | the act | recorded |
|---|---|---|---|
| project | the owning project session — the one whose `actor()` is the session opened on that repo | `stem-skill admit --scope project <name>` | `skill-admitted` on the bus |
| agent | the agent itself | same, `--scope agent` | `skill-admitted` on the bus |
| node | the Director session on that host | same, `--scope node` | `skill-admitted` on the bus |
| fabric | **The operator** | **a line in `$state_home/admitted-skills`** | the file is the record |

A `skill-admitted` event carries `{scope, scope_key, name, hash, actor, role,
harness, host}`. **Admission is refused without `KATRA_AUTHOR`
at every scope (built 2026-09-27)** — an admission nobody can be named for is a
record worth nothing on exactly the line where it matters; staging is not, at
project and node scope, because staging loads nothing. **The admitted set is a fold over the bus**, the same
construction as the ask inbox (`_stem.fold_asks`): admitting appends,
`skill-retired` appends, and what is admitted is what is left. It cannot go
stale by construction and cannot be edited into a different history.

**Say plainly what the local-scope column is worth.** At agent scope, author
and admitter are the same agent two commands apart. What admission buys there
is not a second pair of eyes; it is a hash-pinned record that the thing now
loading is the thing somebody deliberately admitted, and a detector that fires
when that stops being true. At project scope a subagent inherits its parent's
`KATRA_AUTHOR` (`bin/_stem.py`, `CLAIM_LIMITS`: "An exported variable is
inherited by SUBPROCESSES"), so a subagent's admission is recorded as its
parent's. And any local process can append a `skill-admitted` line naming any
actor. **Who admitted is charter, not code**, on the same footing as
`docs/ENFORCEMENT.md`'s "same-host `from` is genuine — charter".

### Fabric scope: the human act

**At fabric scope admission is a security gate, not a preference** (the brief's
§5.1): a skill admitted fleet-wide runs on every node, so an agent-writable
admission path would be a cross-node code-execution path with an agent at the
writing end.

**The act:** the operator appends one line to `$state_home/admitted-skills`, modelled
on `~/.fabric/admitted-peers`, which on `fabric` is mode `-rw-------` and says
of itself "Every line here is the operator's own act (PLAN C-6)" (read 2026-09-26).

```
# admitted skills — one 'sha256:<hex> fabric/<name>' per line.
# Every line here is the operator's own act. Delete a line to retire the skill on this node.
sha256:3b0c…e91f fabric/release-notes
```

- **The line names the bytes, not the idea.** That is why a board `decide` may
  prompt it but a click is not the admission: a click answers a question whose
  wording describes a skill, and the skill's bytes can differ from the wording.
  The line pins the exact content, and a changed byte is an unadmitted skill.
- **The file is per node, and it is not distributed.** Each node's materialiser
  checks *its own* file. Galaxy Brain may carry a fabric skill's bytes to a peer
  (its half of the seam); it cannot carry the admission. **This is how the
  design interacts with the open exposure on the Windows machine**, which the brief's §5.1 asks
  to be stated rather than discovered: a holder of the exposed peer key can at
  worst deliver bytes, and bytes without a matching line on the receiving node
  are never materialised. The cost is one line per node per skill — three
  nodes today, by `admitted-peers` (`laptop`, the Windows machine, plus
  `fabric` itself).
- **Every new line produces one `skill-fabric-line` event** on the bus, not
  classified as noise, so a line the operator did not write reaches the Director
  rather than taking effect silently.
- **What "only the operator writes" means, honestly:** the file is 0600 and owned by
  the operator's uid, and every agent on the host runs as that uid. Nothing stops an
  agent appending a line. Operator-only is **charter**, exactly as it is for
  `admitted-peers`; the `skill-fabric-line` event is the **detector** that makes
  a violation visible. No code here can make it stronger without separate OS
  users.

### The escape hatch, stated as plainly as hermes states its own

**Any agent can write straight into a harness skill directory and bypass
staging entirely.** Brainstem cannot intercept Claude Code's or Codex's own
loader; `~/.claude/skills` and `~/.codex/skills` are ordinary directories
writable by the operator's uid, and so is any repo's `.claude/skills/`. `hermes-agent`
says the same of its managed scope — `HERMES_MANAGED_DIR` defeats it, and
`doctor` must report the resolved directory
(`website/docs/user-guide/managed-scope.md`).

So the guarantee is split, and each half is named with its
`docs/ENFORCEMENT.md` category:

- **code, at materialisation** — Brainstem's materialiser refuses to write
  anything without an admission record whose hash matches the staged bytes.
  That is the only path *Brainstem* writes through.
- **detector, for everything else** — a sweep check lists every entry in every
  harness skill directory it knows about and emits `skill-unadmitted` for one
  with no materialisation-ledger entry, and `skill-drifted` for a materialised
  copy whose bytes no longer hash to its admission. **This row goes in the
  `detector` column of `docs/ENFORCEMENT.md`, not `code`.**

**Two facts about the detector that cut against it, measured 2026-09-26:** no
`stemd` process was running on `fabric`, and no systemd user timer or crontab
entry schedules `stem-sweep` there (`~/.fabric/sweep.json` last written
18:53:10 UTC). A detector nothing runs is a sentence. Wherever the sweep is not
scheduled, this half of the guarantee is charter until it is. *Since (noted 2026-11-30):* on a host whose sweep
is scheduled, the detector runs; on any other host it is still only as live as that host's sweep schedule.

**The detector must not cry wolf on day one.** Two trees in the user dirs are
the harnesses' own and are classified `harness-managed`, never flagged:
`~/.claude/skills/synced/` (8 claude.ai-synced skills and a `manifest.json`)
and `~/.codex/skills/.system/` (6 bundled skills and
`.codex-system-skills.marker`). With those excluded, the count of unadmitted
entries on `fabric` today is **0**.

---

## Materialisation — what the harnesses actually read

**Materialising is copying, not linking.** A symlink into staging or the
admitted store would let an edit there change a loaded skill without a new
hash. The copy is written by the materialiser only; which copy came from which
admission is kept in `$state_home/skills/materialised.json`, outside the skill
directory, so the ledger never alters the bytes it describes. It reuses the
care `install.sh` `link_skill()` already learned the hard way (`run-tests.sh`,
the `--skill-check` block): never delete an entry it did not write, and back up
before replacing.

**Refused at materialisation (code):** a name that collides with a
harness-managed skill. Claude Code does not load a claude.ai-synced skill when a
local one has the same name (the `synced-plugin-shadowed` message in the 2.1.283
binary: "from claude.ai not loaded — … on this machine has the same name"), so
a Brainstem skill named `pdf` would silently displace one the operator synced. Rename;
it is cheap.

### What each harness reads — from its published docs, then measured

**Re-done 2026-09-27 from published documentation**, which is the parity bar,
replacing the 2026-09-26 table built from strings in the installed binaries.
Two of that table's rows were wrong in a way that mattered, and are called out.

| question | Claude Code — [code.claude.com/docs/en/skills](https://code.claude.com/docs/en/skills), fetched 2026-09-27 | Codex — [learn.chatgpt.com/docs/build-skills](https://learn.chatgpt.com/docs/build-skills) (redirected from developers.openai.com/codex/skills), fetched 2026-09-27 |
|---|---|---|
| user dir | `~/.claude/skills/<name>/SKILL.md` — "All your projects on this machine" | `$HOME/.agents/skills` (`USER`). **Not `~/.codex/skills`**, which the docs do not name at all |
| repo dir | `.claude/skills/<name>/SKILL.md` — "Sessions in this repository"; also nested `<subdir>/.claude/skills` | `$CWD/.agents/skills`, `$CWD/../.agents/skills`, `$REPO_ROOT/.agents/skills` (`REPO`); `/etc/codex/skills` (`ADMIN`); bundled (`SYSTEM`) |
| same name in two places | **"Enterprise over personal, and personal over project"** — a user-dir skill beats the repo one | **"Codex doesn't merge them; both can appear in skill selectors"** — no winner |
| picked up mid-session | yes — "picks up the change within the current session, without a restart" (not in bare mode) | "Codex detects skill changes automatically. If an update doesn't appear, restart Codex." |
| turn skills off | deny the `Skill` tool in `/permissions`; `disableBundledSkills`; per skill `disable-model-invocation` | `[[skills.config]]` with `enabled = false` in `~/.codex/config.toml`, then restart |
| required frontmatter | none strictly; `description` recommended | "must include `name` and `description`" |

**Measured on `fabric` against codex-cli 0.154.0, 2026-09-27**, with probe
skills under a throwaway `$HOME` and `codex debug prompt-input` (which renders
the model-visible input and makes **no model call**): Codex listed skills from
`~/.codex/skills`, `~/.agents/skills`, `<repo>/.codex/skills` and
`<repo>/.agents/skills`; **it did not list `<repo>/.claude/skills`**; and a name
present in both `~/.codex/skills` and `<repo>/.agents/skills` was listed
**twice**, as the docs say.

So the build writes to the **published** locations and **watches** the others:

| scope | Claude Code | Codex | watched by the detector as well |
|---|---|---|---|
| node | `~/.claude/skills/<name>` | `~/.agents/skills/<name>` | `~/.codex/skills` (codex-cli loads it; the docs do not name it) |
| project | `<repo>/.claude/skills/<name>` | `<repo>/.agents/skills/<name>` | `<repo>/.codex/skills` |
| agent | never | never | — |
| fabric | gated | gated | — |

Where 2026-09-26's binary-string table was wrong: it named `~/.codex/skills`
as Codex's user dir (the docs say `~/.agents/skills`), and it had Codex's repo
dir as UNVERIFIED (it is `.agents/skills`, published and measured). Binary
strings are not documentation; this is the reason ranking item 5 insists on
published docs.

### Narrower-wins holds in Brainstem, and in neither harness

Brainstem's rule — project over agent over node — is exact in `stem-skill
resolve`, `stem-skill show` and the index. **Neither harness implements it**,
and a node skill and a project skill of one name are both materialised, so the
harness's own rule decides what actually runs:

- **Claude Code runs the node copy.** "Personal over project" is the reverse
  of narrower-wins.
- **Codex runs neither by rule.** Both appear in its selector.

That is the invisible kind of override this page exists to prevent, so it is
never silent: `materialise` reports a `skill-collision` for each harness,
carrying that harness's documented rule in its text, and the event wakes the
Director. The cheap fix is the one the report suggests: **don't give a project
skill the name of a node skill.** Refusing the second admission was
considered and rejected, because it would let whichever scope admitted first
veto the other.

## Backend: local FTS5, and the seam for anything else

**Default: SQLite FTS5 via Python's stdlib `sqlite3`. No network, no new
dependency, no spend.** Measured on `fabric` 2026-09-26: SQLite 3.45.1, an FTS5
virtual table creates without error. The technique is already proven here:
`bin/stem-recall` (947 lines, `52ef73e`, 2026-08-27) indexes transcripts into
`$state_home/recall.db` with `sqlite3` + `fts5` and its header argues the case
against embeddings from the queries that actually came up — "an error string, a
machine model, an install id and a date range — exact recall, four times in one
evening."

**One deliberate difference from `stem-recall`: the memory table stores its
text.** `recall.db` is contentless (`content=''`, `contentless_delete=1`,
`detail=none`) because duplicating 3.2 GB of transcripts would have filled a
disk that had 5.3 GiB free; it can afford that because the transcript is the
source and the index points back at it. A memory has nowhere to point back to —
the row *is* the source. Memories are short and authored, and `fabric` has
52 GB free of 58 GB (`df`, 2026-09-26).

- **Store:** `$state_home/memory.db`, holding the project, agent and node
  scopes for this host. Fabric scope, when ungated, is a separate
  `memory-fabric.db` written only by distribution, so a local write can never
  land in it.
- **Lexical by default, stated rather than discovered.** It matches tokens, not
  meaning; "what did we decide about deploys" finds rows containing those words.
  `stem-recall --verify`'s approach — print both numbers, choose on evidence —
  is the model for anyone who wants to argue for more.
- **FTS5, per target platform:**
  - **Linux, `fabric`:** SQLite 3.45.1, Python 3.12.3, measured 2026-09-27;
    the suite exercises it.
  - **macOS and Ubuntu CI runners:** the suite exercises it in every cell it runs in
    (`docs/CI.md`); no separate macOS measurement of FTS5 itself exists.
  - **Windows:** measured. `stem-memory --selftest` and `stem-skill --selftest` pass on a real
    Windows machine on SQLite 3.45.1 with FTS5 (and contentless_delete), gb 619beb4, job
    20261129-121731-64994b (`docs/WINDOWS.md`, row 25). This replaces the earlier
    "unverified, deliberately not probed" (2026-09-26), which predates a working Windows job path.

### The provider seam

Borrow `hermes-agent`'s shape, not its providers (the brief's §5.3): of the seven
it bundles, most are third-party hosted services.

- A provider implements `search(query, view, limit)` → per-scope statuses and
  matches, `write(record)`, `retract(id)`. **Union and provenance stay
  Brainstem's**: a provider returns rows; it does not rank scopes, merge them or
  decide conflicts.
- `$state_home/memory.json` names one provider; the default is `local-fts5`.
  **A provider that is not named is enumerated, never imported** (code).
- `local-embed` — embeddings over the same rows — is possible and **off by
  default**: disk and CPU cost, and a local model is still a new dependency.
  Not built in v1.
- **Hosted providers: seam only, operator-only escalation to enable.** The loader
  refuses a provider that declares network access unless
  `$state_home/admitted-providers`, in the same one-line-per-act shape as
  `admitted-skills`, carries its name and hash. v1 ships **no** hosted
  provider, and the capability never needs one to work. No telemetry, ever
  (`PROJECT-STANDARDS.md`; the brief's §5.3).

---

## The generated index, and its freshness gate

A skills index that can drift from the skills is the failure
`docs/gen-cli.py` was written to end: `docs/CLI.md` promised it was generated
and "cannot drift from the code", nothing generated it, and on 2026-08-25 an
outside run found it wrong in both directions. So the index is generated, and
gated against its generator, the same way.

- `stem-skill index` writes `$state_home/skills/INDEX.md` and `INDEX.json`
  from the bus fold and the materialisation ledger: per skill, `name`, `scope`,
  `scope_key`, hash (first 12), who admitted it and when, where it is
  materialised, `overrides` / `overridden in`, and the `description`.
- `stem-skill index --check` exits 1 and prints the drift when:
  (a) the file differs from what the fold generates now;
  (b) a materialised copy no longer hashes to its admission (`skill-drifted`);
  (c) a harness dir holds an entry the ledger does not know (`skill-unadmitted`).
- **Where it runs:** `run-tests.sh` runs it through `stem-skill --selftest`,
  which builds a registry in a temp state home and asserts the generator and
  the checker agree on it and disagree after a hand edit or an unadmitted
  skill **(built 2026-09-27 — a temp registry rather than a committed fixture,
  because a fixture would need a fake bus and a fake `$HOME` either way)**;
  the sweep runs it against live state, which makes (b) and (c) the detector
  above — subject to the sweep actually being scheduled.

---

## Harness parity

**The bar is `PROJECT-STANDARDS.md` "Agent-harness parity"**: a Codex user
following only the published docs reaches the same result as a Claude Code
user, and skills must not become a Claude-only surface.

- **Memory has no harness surface at all.** `stem-memory search|write|retract`
  is a plain CLI; both harnesses run it identically.
- **Skills are written byte-identical to each harness's published
  directories** (table above). Both formats are `SKILL.md` with `name` +
  `description` frontmatter, which Codex requires and Claude Code recommends. Codex skills may carry
  an `agents/openai.yaml`; it is part of the directory and so part of the hash.
- **Agent identity is harness-blind.** `KATRA_AUTHOR` is set by `stem-open`
  whatever the harness, and `@stem_harness` plays no part in any scope key.
- **Not imported:** either harness's native memory — Claude Code's file memory,
  Codex's `~/.codex/memories_1.sqlite` (40,960 bytes on `fabric`, 2026-09-26).
  A read-only ingester is possible later and is unranked.
- **The receipt is ranking item 7**, from published docs only. Every
  UNVERIFIED row in the old harness table is now answered from published
  docs (2026-09-27). What parity still does NOT mean is "the same skill wins in
  both": on a name collision Claude Code and Codex behave differently, and
  differently from Brainstem, and that is reported rather than hidden.

---

## Where each rule would sit on the enforcement map

Proposed rows for `docs/ENFORCEMENT.md`, to be added **when built** and not
before — a row saying `code` for a check that does not exist yet is the failure
that file exists to prevent. *Since (noted 2026-11-30):* most of them are built and carried in
ENFORCEMENT.md's code and detector tables (the memory and skill rows, added 2026-09-27). The fabric-scope
ones are not: `admitted-skills` and its `skill-fabric-line` detector, and `memory-fabric.db`, wait on the
fabric gate (`_stem_scope.FABRIC_GATE`), and nothing emits `skill-fabric-line` yet.

| rule | category | mechanism |
|---|---|---|
| Nothing is materialised without a matching admission | **code** | materialiser refuses on missing record or hash mismatch |
| A fabric skill needs a line in *this node's* `admitted-skills` | **code** | materialiser reads the local file only |
| A staged skill has `name`, `description`, no symlinks | **code** | `stem-skill stage` refuses |
| A Brainstem skill cannot displace a harness-managed one | **code** | materialiser refuses the name |
| An unnamed provider is never imported; a hosted one needs an operator line | **code** | provider loader |
| An unsearched scope is never reported as zero | **code** | per-scope status; exit `4` ≠ exit `2` |
| Agent-scope writes need an agent identity | **code** | refused when `actor()` is empty |
| A harness skill with no admission | **detector** | `skill-unadmitted` — the escape hatch |
| A materialised skill whose bytes changed | **detector** | `skill-drifted` |
| The index matches its generator | **detector** in the sweep, **code** in `run-tests.sh` | `stem-skill index --check` |
| A new line in `admitted-skills` | **detector** | `skill-fabric-line` |
| Who appended a `skill-admitted` event | **charter** | `KATRA_AUTHOR` is an environment variable |
| Only the operator writes `admitted-skills` / `admitted-providers` | **charter** | every agent runs as the operator's uid |
| Agent scope keeps one agent's memories from another | **charter — and weaker** | a retrieval filter; any agent can read the file |
| What an admitted skill may do | **nothing** | see below |

**No capability bound on what a skill does is claimed.** The envelope
(`policy/*.yml`, `schema/envelope.schema.json`) is read by nothing —
`docs/ENFORCEMENT.md` lists envelope admission as "Designed, not built" — and
this design does not lean on it. An admitted skill can instruct an agent to do
anything that agent can already do.

New bus kinds must be classified in `_stem.event_noise` when they ship:
`skill-staged` and `skill-materialised` are noise; `skill-unadmitted`,
`skill-drifted`, `skill-collision` and `skill-fabric-line` wake the Director.
Unclassified kinds are shown by default (`docs/ENFORCEMENT.md`, "fails toward
the human"), so forgetting fails loud, not silent.

---

## Not doing, and gaps left open

- **No fabric scope, for skills or memory, until the ranking's gate clears.**
  The containment it waits on is Galaxy Brain's owner's; this project does not
  absorb it.
- **No hosted provider, no telemetry, no embeddings by default.**
- **No OS-level isolation between agents on one host.** Agent scope is a
  filter.
- **No enforcement of what an admitted skill may do.**
- **No automatic import of harness-native memory.**
- **No Mind's Eye surface.** Everything here must work with it absent.
- **No cross-node distribution.** It is Galaxy Brain's (proposed: the boundary
  map, `docs/BOUNDARIES.md` in the monorepo, places federation and peer buses
  with Galaxy Brain). Nothing here writes a Galaxy Brain cursor.
- **No materialisation of agent scope**, ever: neither harness documents a
  per-agent directory.
- **Agent identity is unpopulated on the sessions that need it** (measured
  above). Agent scope ships reporting `unavailable` for them rather than
  guessing.
- **Agent identity inherits `stem-open`'s name derivation** — the directory
  basename (`bin/stem-open`, `derive_name()`). Renaming an agent's directory
  changes its agent key and orphans its agent-scope memories. This is the
  directory-name problem project scope refuses, surviving one level down.
- **Disagreement is detected only on a shared `subject`.** Two memories that
  contradict each other in different words are both returned, labelled, and
  not flagged.
- **The detector runs only where the sweep is scheduled**, and on `fabric` on
  2026-09-26 it was not.
- **An unkeyed project that gains a remote is not migrated.**
- **A committed project skill is unadmitted everywhere else** (found building
  it, 2026-09-27). Admission is a line on one node's bus, so a copy committed
  into `<repo>/.claude/skills/` arrives on every other clone with no admission
  and the detector there reports it `skill-unadmitted` — correctly: nobody on
  that machine admitted those bytes. Whether to commit is still each project's
  call; Brainstem's own repo git-ignores `.claude/skills/`.
- **Claude Code loading a materialised skill is not shown by a run.** Codex's
  is: `codex debug prompt-input` lists the skills it loads with no model call
  (measured 2026-09-27). Claude Code has no equivalent that avoids a model
  call, so its half rests on its published docs plus the copies being where
  those docs say (`~/.claude/skills`, `<repo>/.claude/skills`), measured on
  `fabric`.

---

## Open objections

These are places where making the epic's position precise showed a problem.
The position is left as the epic states it; the ruling is the owner's.

**Ruled by the Brainstem manager, 2026-09-26:**
- **1: adopted as proposed.** Project scope materialises into the repo's own
  skill dirs, written only by that repo's owning session; committing or
  ignoring them is that project's call. Codex's repo location was UNVERIFIED
  on 2026-09-26 and is now answered: `<repo>/.agents/skills`, published and
  measured on 2026-09-27, so project scope is built for both harnesses. Agent
  scope is never materialised; it is reached through `stem-skill show`.
- **2: accepted.** The acceptance check is the conditional one: a shared
  `subject` with a different body is flagged; contradictions phrased
  differently are returned side by side, labelled, and not flagged.
- **3: accepted, and not a design change.** Agent scope reduces accidental
  retrieval only. Real confidentiality between co-located supervising sessions needs
  separate OS users, which this plan does not do; the gap is stated in the
  planning reply to the brief's author (`[answer:20260926-bf4681]`).

**1. The harness user dirs cannot carry project or agent scope.** The epic says
admitted skills are materialised into `~/.claude/skills` and `~/.codex/skills`.
Both are per-uid and host-wide (table above), so a project skill written there
loads in every repo on the host and an agent skill loads for every agent —
project and agent scope would exist in Brainstem's index and nowhere in what a
harness actually does, and narrower-wins would be unimplementable, because one
directory has one entry per name for every session at once. This is exact for
node and fabric scope and wrong for the other two.
*Proposed resolution, not adopted here:* project scope materialises into
`<repo>/.claude/skills/` (documented for Claude Code by its own binary text;
Codex's repo location UNVERIFIED), which means writing into a repository's
tree — so only the owning session may do it, and whether the copy is committed
or git-ignored is that project's call. Agent scope is not materialised at all:
it is reachable through `stem-skill show`, because no per-agent directory is
known to either harness. v1 behaviour until ruled: admit and index both, do not
materialise either — the safe direction, since it loads less rather than more.

**2. "Disagreement is a result" promises more than lexical search can
deliver.** The position reads as though Brainstem will notice when two scopes
disagree. With FTS5 it can notice only structural disagreement — a shared
`subject` with a different `body` — and only when writers use `subject`
consistently. The union-with-provenance half of the rule holds without
qualification; the detection half is conditional, and the brief's acceptance
check should be written against the conditional version, not the reading that
implies semantic comparison.

**3. The co-location of supervising sessions that motivated agent scope is not protected by
it**, and the brief's own argument for the fourth scope (§3.2) was
confidentiality — "different remits and different confidentiality". The epic
already concedes agent scope is a filter, so this is not a disagreement with
the epic; it is a flag that the brief's stated concern stays open after this
design ships, and should be re-read as reducing accidental retrieval only.

---

## UNVERIFIED, collected

Items 1–5 and 8 of the 2026-09-26 list are **answered from published docs on
2026-09-27** (see "What each harness reads"). Item 1 was answered by a
measurement as well. What remains open:

1. Codex: whether a user skill shadows a bundled `SYSTEM` skill of the same
   name. The docs say duplicates are not merged; bundled skills were not
   probed. `stem-skill` refuses the names of skills under
   `~/.codex/skills/.system` anyway.
2. How the two co-located supervising sessions are
   created, and so where `KATRA_AUTHOR` would have to be exported for them.
3. ~~FTS5 in Python's `sqlite3` on the Windows machine.~~ Answered (noted 2026-11-30): measured on a real
   Windows machine, `stem-memory` and `stem-skill` selftests pass on SQLite 3.45.1 with FTS5 (see "FTS5, per
   target platform" above; `docs/WINDOWS.md` row 25).
4. Claude Code loading a materialised skill, shown by a run rather than by its
   docs.

## Sources

Read for this page, 2026-09-26:
`katra/epics/2026-09-26-agent-authored-skills-and-searchable-memory-scoped.md`,
`katra/decisions/2026-09-26-roadmap-ranking-2026-09-26.md`,
the planning brief (`2026-09-26-gb-stack-skills-and-memory-planning.md`),
the observability contract §3, the stack-boundaries map's release checks and
`ALIASES.md` (all three kept outside this repository), `PROJECT-STANDARDS.md`
("Agent-harness parity", "The bar"), [`docs/ENFORCEMENT.md`](ENFORCEMENT.md),
[`docs/PARITY.md`](PARITY.md), [`docs/NOTIFY.md`](NOTIFY.md),
`bin/stem-recall`, `bin/_stem.py` (`state_home()`, `actor()`, the authorship
and claim blocks), `bin/stem-open`, `install.sh` `link_skill()`,
`docs/gen-cli.py`, `~/.fabric/admitted-peers` (header only),
`~/.codex/skills/.system/skill-creator/SKILL.md`, and the installed Claude Code
2.1.283 and codex-cli 0.154.0 binaries.
