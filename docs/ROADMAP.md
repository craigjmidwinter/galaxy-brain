# Roadmap

What is planned for Galaxy Brain, brainstem and minds-eye, by horizon. **Nothing here is a promise or a date.**
Items move as they are measured. A shipped item leaves this page and appears in the CHANGELOGs.

This page is written for readers of the public tree. The project's working roadmap is a dated record kept in the
development repository and is not part of a release.

## Now

- **The first public release.** One tree, a fresh-install path that works on its own, and the release checks
  (see [STABILITY.md](../STABILITY.md) for what the version number promises).
- **Per-machine credentials everywhere.** Every cross-machine read presents a per-node credential, never a shared
  token: this covers the federation view and the remote screen. The legacy shared token is then removed.
- **Windows as a first-class runner.** [WINDOWS.md](WINDOWS.md) has no partial row left (31 works, 4 n/a); what
  remains is brainstem's own test suite on Windows, six suites still failing in CI.
- **Cross-machine sessions that talk both ways.** A session on another machine reports its turn endings to the
  conductor, and messages reach it in both directions. Typing into a session on another machine is built and off
  by default until its review passes ([brainstem/docs/REMOTE-SEND.md](../brainstem/docs/REMOTE-SEND.md)).
- **The ask and decision record.** Asks a human answers asynchronously, recorded and signed, as the one way an
  agent waits on a person.
- **Skills and memory, scoped.** Agent-authored skills and searchable memory, each scoped to a project.

## Next

- **Cloud scaling (the top of Next).** Ad hoc and autoscaled cloud nodes that are first-class: visible in the
  cockpit and `eye`, hoppable, stoppable and cost-capped, on DigitalOcean, AWS, Azure and GCP. The first slice is
  built and off by default: a provider interface with a no-spend fake, an AWS adapter, a hard cost cap with an
  on-machine TTL and a kill switch, cloud-init, and a scrubbed private image
  ([galaxy-brain/docs/CLOUD.md](../galaxy-brain/docs/CLOUD.md)).

  **Built since (the cloud parts off by default):**
  - **First-class nodes:** `gb cloud create --join` admits a new cloud node to the operator's fleet and revokes it
    when the node is destroyed. It is held for review and not yet measured on a real account.
  - **A cloud panel with a stop button** in the cockpit, showing each node's cost and time to live.
  - **The node name as a built-in selector** (`node=<name>`), so any node can be targeted without hand-set labels.
  - **A DigitalOcean adapter**, against the same conformance tests as AWS, chosen by `cloud.json`'s provider; tested
    on the fake only.

  **Still to do, in order:**
  1. **A real-account measurement** of joining a cloud node, on AWS and then DigitalOcean.
  2. **Autoscaling**: queued work starts a node within the cap, idle nodes are torn down, with an optional warm pool.
     Nothing acts on queued work yet.
  3. **Azure and GCP adapters.**
  4. **Unattended join and secret delivery**, after a security design.

  The ranking and its reasons are in the cloud-runners epic, `katra/epics/2026-11-28-cloud-runners.md` in the
  development repository.
- **Standalone install.** Install one layer without the others, with a clear upgrade path.
- **Drive your agents from the web.** Watch and steer sessions from a browser, without a terminal. The
  [operator console](../brainstem/docs/CONSOLE.md) already shows the fleet, what waits on you, and one session's
  screen or transcript read-only, and queues a message to a session on its own machine; pressing keys and answering
  asks from the browser are not built.
- **Structure as config.** A fleet's roles and project lifecycle states declared in a repo file, not in code.
- **Session lifecycle.** A fast jump list, close, and hibernate/resume for sessions across machines.
- **Durability.** Every external emitter writes through the bus's own append path.
- **Placement uses capacity.** Job placement reads the capacity signal the sessions already report.

## Later

- **A credential broker.** No feature that hands an agent a credential it does not already hold ships before
  this.
- **Fleet nodes and panel deploy.** Joining a machine with one line; deploying panels to the fleet.
- **Teams.** More than one operator over a fleet.
- **Proving what is asserted.** Turning the remaining documented claims into measured tests.
