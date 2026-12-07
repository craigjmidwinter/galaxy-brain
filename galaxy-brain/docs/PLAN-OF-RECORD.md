# Galaxy Brain — plan of record

Planning space for the layer that lets agents run on whichever of the operator's machines fits
the work, without dissolving the cockpit's conductor layer above it. (This project has
carried three names — `skein`, then `agent-fabric`, now **Galaxy Brain** — the title above
is corrected; nothing else on this page is rewritten to match later decisions. See the
note below.)

Decided 2026-08-16, in conversation between the operator and the conductor. This repo is the
plan of record; `conductor/GROUND-UP.md` in cc-cockpit carries the same design from the
cockpit's side.

**This page is a historical decision record, not current status.** Two things below were
true on 2026-08-16 and are not true now: the security boundary was tailnet-only (CONTRACT
§16.1, settled 2026-08-17, replaced this with a trusted-LAN model — see
`docs/QUICKSTART.md` and `docs/CONTRACT.md` §16.1), and the first proof has since run
green (`docs/QUICKSTART.md`). Both are left as originally written below, dated, rather
than edited to agree with later decisions — that is what a plan of record is for.

## The two ideas, deliberately decoupled (the operator's framing)

1. **The agent fabric** — where agents run: substrate, placement, ephemerality. This repo.
2. **The cockpit/conductor layer** — hierarchy, bus, project management, judgment across
   simultaneous projects. Already exists, stays centralized, must not be dissolved by the
   fabric. "I do find the conductor abstract layer to be really useful currently despite
   needing refinement and more features." — the operator

## The settled shape — three layers

### 1. Substrate: one runner per machine
`cockpitd` already is one. host-a and the Windows box get one. A runner hosts:
- **pinned sessions** (tmux) — work welded to hardware or native apps. The genuinely
  pinned set is small: willow (Premiere, Windows/Mac hardware cases), anything
  capture- or GPU-attached.
- **jobs** (headless `claude -p`, worktree-isolated) — everything else.

Mac and Windows machines can never be pods: there is no macOS container runtime (Docker
on a Mac is a Linux VM) and Premiere automation needs the native OS. This is why the k8s
IMPLEMENTATION is out while its SEMANTICS are in. k8s is an analogy, not a dependency.

### 2. Fabric: a job queue on the existing bus
- Runners advertise **capability labels**: `os=darwin`, `os=windows`, `premiere=true`,
  `docker=true`, `gpu=true`.
- A **job spec**: prompt, repo ref, selectors, requester, restart policy.
- Any qualifying runner claims the job; results land on the bus addressed to the requester.
- **Sessions can be requesters** — willow mid-task posts "run this validation,
  needs `os=windows`". The conductor is just one requester among several.
- **Placement at dispatch only.** No continuous reconciliation. `restart: always` is
  cockpit-sweep generalised and gets added when something needs it, not before.
- **Ephemerality = restartable from spec, never live migration.** k8s itself kills and
  reschedules; it does not migrate. Briefs are already restart specs — orchard survived
  two /clears in one day on its brief.

Proven prototype of the job shape: the fable fitter agent (2026-08-16) — spawned into an
isolated worktree, worked, reported, vanished. Its result shipped after adversarial
reconciliation with the session's independent lap.

### 3. Control plane: the conductor, unchanged
Plans, ledger, briefs, verification, judgment. Deliberately centralized. Its state is
entirely files + bus, making it the most restartable agent in the system. The day's
evidence for keeping arbitration central: the fitter fix came from two agents kept
INDEPENDENT, reconciled by an arbiter — independence is an instrument; a mesh
manufactures consensus.

## Key reclassification

Most "sessions" are long-lived jobs with a composer attached. orchard's pipeline is
containerizable onto any `docker=true` runner (python/stockfish/ffmpeg/API calls) — it is
pinned today only by habit and credentials. Its interactive session anchors to wherever
the operator's composer and creds are.

## Rejected / deferred

- **Standing agent-to-agent channels (the mesh):** rejected until a problem demands them.
- **Stateless consults** (partyline shape — fresh `claude -p` in a target project's
  context): possible later primitive, separable, read-only in spirit.
- **k8s as implementation:** revisit only if the `docker=true` Linux slice grows to need
  real bin-packing — then it slots UNDER that one runner; the job spec is the interface
  and nothing above changes.

## Security boundary (as decided 2026-08-16 — superseded by CONTRACT §16.1, see the note above)

Tailnet only. No public exposure. Runners accept job claims and return results; no runner
exposes raw keystroke entry off-box. The `/api/type`-on-LAN question stays where it is
(cockpit ledger, the operator's call).

## First proof (as planned 2026-08-16 — it has since run; see `docs/QUICKSTART.md`)

Tailnet + a runner on host-a + orchard's dual cross-check as the first posted job.
Long, machine-agnostic, currently hostage to the laptop lid. (What actually ran, 2026-08-17,
used the LAN transport and a Proxmox VM in place of host-a — CONTRACT §16.1.)
