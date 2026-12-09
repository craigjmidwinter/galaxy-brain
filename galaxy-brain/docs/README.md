# Documentation — Galaxy Brain

Eighteen documents in `docs/` besides this index, plus design proposals and notes in `docs/notes/`. This page is
the index, organized by **Diátaxis** (tutorial / how-to / reference / explanation) so a reader
looking for a narrative walkthrough is never dropped into an exhaustive option table, and vice
versa. Nothing here needs to be read in order except the first two.

**One deliberate deviation from a strict four-way split, stated up front per the standard:**
`TASKS.md` mixes how-to recipes with a handful of small reference facts inline (exact exit
codes, exact log lines to grep for) rather than linking out to CLI.md/ERRORS.md for each one.
This project is small enough that a recipe needing one fact from a reference page reads worse
split across two files than it does with the fact quoted in place; CLI.md, API.md, EVENTS.md,
and MCP.md remain pure reference, and TASKS.md still links to them for anything beyond the one
fact a given step needs.

## Tutorial — learn by doing

| document | read it when | length |
|---|---|---|
| **[QUICKSTART.md](QUICKSTART.md)** | You want the shortest real path from clone to a runner answering. Every step shows the output it actually produced on the first proof (2026-08-17), and the steps that cannot run yet say so instead of showing a staged success. | short |

## How-to — task-oriented recipes

| document | read it when | length |
|---|---|---|
| **[TASKS.md](TASKS.md)** | You know what you want to do (install a runner, admit a peer, post, watch or cancel a job, recover a daemon that will not start, diagnose an unassigned job, archive the bus) and want the numbered procedure for it, not the mental model. | long |
| **[MIGRATION-loopback-identity.md](MIGRATION-loopback-identity.md)** | You are upgrading from a release where a loopback caller was the conductor with no bearer (before 2026-11-27): what to check before you install, and what to change. | short |
| **[INSTALL.md](INSTALL.md)** | You are deploying to a target — darwin, linux, or Windows (experimental; interactive sessions through psmux). Includes what the installer **refuses** to do and why, plus troubleshooting. | long |
| **[ACTIONS-RUNNERS.md](ACTIONS-RUNNERS.md)** | You want GitHub Actions jobs for a private repo to run on your own machine (`gb-actions`): the pieces, the trust boundaries, and the steps per host. Default off, and **needs a security review before first use**. | medium |

## Reference — exhaustive, examples-first

| document | read it when | length |
|---|---|---|
| **[CLI.md](CLI.md)** | You are driving Galaxy Brain by hand. Every `gb`/`gbd`/`fab` subcommand, every flag, exit codes, real output. The fourth installed binary, `gb-mcp`, is MCP.md's. | long |
| **[EVENTS.md](EVENTS.md)** | You are writing a consumer. The bus line format, every state, every payload, offsets and cursors, mirroring. Every example is a real captured event. This is the interface the cockpit's UI half consumes. | long |
| **[API.md](API.md)** | You are calling a runner over HTTP: **ten routes, all GET**. Every parameter, status code, response header, body field and error body, with real captured responses. Written so a UI can be built in another repo without asking us anything. | long |
| **[MCP.md](MCP.md)** | You want an agent to query Galaxy Brain as tools over stdio: eight read tools, **no write tools**, and the open question that gates them. | medium |
| **[ERRORS.md](ERRORS.md)** | Something failed and the message needs decoding: what it means, what causes it, what to do about it. | reference |
| **[CONTRACT.md](CONTRACT.md)** | You are changing the code. Every module signature, every invariant, §16's rulings. **Authoritative over every document here.** | very long |

## Explanation — understanding-oriented

| document | read it when | length |
|---|---|---|
| **[CONCEPTS.md](CONCEPTS.md)** | You have never seen this system. The mental model with no code required: job, runner, claim, worktree, federation, and **where the k8s analogy breaks**. | medium |
| **[ARCHITECTURE.md](ARCHITECTURE.md)** | You want the shape of the whole thing: the modules, the dispatch path end to end, and why each boundary sits where it does. | medium |
| **[ATTACH.md](ATTACH.md)** | You want to watch something run. The **two** kinds of attach and why they differ: the read-only offset-resumable stream, and `ssh -t <runner> tmux attach` for a human. The ring buffer's real limits, the measured `pipe-pane` startup gap, and why no route accepts input. | medium |
| **[CLOUD.md](CLOUD.md)** | You want a throwaway cloud machine that joins nothing until you admit it, and you want to know exactly what it can cost and what it never does. | short |
| **[PARITY.md](PARITY.md)** | You want the acceptance bar for hopping into a Claude Code or Codex session through `fab`, and what has been measured against it. | medium |
| **[HARNESS-PARITY-NOTES.md](HARNESS-PARITY-NOTES.md)** | You run a mixed Claude + Codex fleet: the constraints recorded before the harness-parity work and how each was spent. | medium |
| **[PLAN-OF-RECORD.md](PLAN-OF-RECORD.md)** | You want the original decision and its reasoning: the three layers, what was rejected, and what the first proof was planned to be. Historical — dated 2026-08-16, superseded in places, and says so. | short |
| **[../ROADMAP.md](../ROADMAP.md)** | You want to know what is done, what is proposed and awaiting a ruling, and what is blocking. Start here for status. | short |
| **[notes/PROPOSALS-ONBOARDING.md](notes/PROPOSALS-ONBOARDING.md)** | You are thinking about how a new host joins. Why curl-pipe-sh is rejected on a technical ground, and what replaces it. Design only. | short |
| **[notes/PROPOSALS-CONDUCTOR.md](notes/PROPOSALS-CONDUCTOR.md)** | You are thinking about the conductor layer above Galaxy Brain: a per-project PM tier, a cheap-model bus router, and model-tier policy. Design only, priced against a measured bus. | medium |
| **[notes/PROPOSALS-PROJECT-CONDUCTORS.md](notes/PROPOSALS-PROJECT-CONDUCTORS.md)** | You are deciding whether per-project conductors are worth building. Converged through an adversarial pass and two review rounds; the recommendation changed twice. Design only. | medium |
| **[notes/PROPOSALS-PROJECT-MANIFEST.md](notes/PROPOSALS-PROJECT-MANIFEST.md)** | You are wondering whether Galaxy Brain should declare each project's runtime environment. Answer: not yet, and the reasons are worth reading before provisioning anything. Design only. | short |

The four `notes/PROPOSALS-*` rows above are the ones most worth reading; **[notes/](notes/)**
holds the rest — plans, open questions, and the remaining design papers, with an index. They
record how decisions were reached, not what shipped, so the contract and the code win any
disagreement with them.

**Building a consumer:** EVENTS.md and API.md are the two you cannot skip. ARCHITECTURE.md
first if you want to know why they look like that.

**Deploying:** QUICKSTART.md, then INSTALL.md for your target, then `gb preflight` — which
names what is missing rather than leaving you to guess, and exits 1 while anything is.

**Changing the code:** CONTRACT.md, and it wins any argument with the rest of these.

---

## What phase 1 is

**A job queue that lets a piece of work name what it needs from a machine, and then run on a
machine that has it.** A conductor places each job; a runner on the chosen machine claims it,
runs it in an isolated git worktree, and reports the outcome. The queue is not a service — it
is events appended to a text file each machine already keeps, read by byte offset. A runner's
entire inbound surface is **read-only and GET-only**: jobs arrive because the runner *pulls*
the conductor's bus, so no request to a runner can start work. What the runner pulls is
another matter: see the known issue in [SECURITY.md](../../SECURITY.md). Nothing is exposed
beyond the trusted LAN declared in `trusted-networks`, and that is enforced by a bind guard in
code with no flag to override it (CONTRACT §16.1). Alongside jobs, a runner hosts **sessions**
— tmux sessions whose output the cockpit streams read-only, attaching and detaching as an
observer. Session creation is wired (CONTRACT §16.28) and federation runs as a daemon thread,
both since 2026-08-17 — see `../ROADMAP.md` and the README's own Status section for current,
per-item state rather than this page's summary.

## What phase 1 deliberately does not do

Named here so nobody reaches for a feature that does not exist (CONTRACT §8):

**Sessions as requesters, beyond the envelope** — `requester` is `"conductor"` or a session
subject `fsession/<runner>/<name>`; `spec.parse` checks only the format, and what a session may
ask for is decided by `gb submit`'s admission envelope (`galaxybrain/envelope.py`, CONTRACT
§4.1), which on a single-user machine is a cooperative bound and an audit trail, not a security
boundary. The MCP write tools stay unregistered (MCP.md §8.1). **Containerized orchard** is
an open question. **Live migration of anything** — ephemerality means
restartable from spec. **A mesh of agent-to-agent channels** — rejected until a problem demands
it, because independence between agents is an instrument. **Write federation** — every machine
appends only to its own bus. **A web UI in this layer** — the cockpit is brainstem's
(`brainstem/` in this repository); galaxy-brain's own interfaces are the CLI and the `fab`
terminal UI, so its documents show terminal captures. **The conductor-side HTTP control surface** of CONTRACT §10.2 — not built;
today the only conductor-side control is the `gb` CLI, run by a human on that machine.
**No TLS, no mutual pinning on the wire**: authentication is a per-node bearer credential
(the shared token only while the legacy switch is on) plus the trusted LAN
(`trusted-networks`), with the cost stated in API.md §3. **Rotation of the bus is forbidden
and nothing in code enforces that** — the bus is append-only forever; `galaxybrain/bus.py`
states its measured growth and the capacity lines, and TASKS.md task 15 is how to seal and
archive it.

Every document above states what it does not cover, in its own last section. A doc that
describes phase 2 in the present tense is how someone reaches for a feature that does not
exist.

## What is (and is not yet) true

Read this before trusting any present tense elsewhere. **Phase 1 is built and tested, and the
first proof ran green on 2026-08-17** (`QUICKSTART.md`): a job posted on the laptop was
claimed and executed on a second machine over the trusted LAN, its result federated back,
and the boundary held both directions. Windows is a native runner: `install/install.ps1`'s
header records installation, psmux interactive sessions, jobs, cancellation and supervised
restart measured on native Windows on 2026-09-13, with `install-windows-stack.ps1` registering
the supervision (`docs/INSTALL.md` §6). Still open: sessions as requesters beyond the
envelope, the MCP write tools, and containerized orchard (previous section). The honest,
per-item version of this list is in [../README.md](../README.md#status) and
[QUICKSTART.md](QUICKSTART.md); the captured output in those two documents is real, and
everything not yet capturable is marked pending rather than staged.
