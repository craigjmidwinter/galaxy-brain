# Windows-native Galaxy Brain fabric

## Outcome

host-b runs the full Galaxy Brain stack without WSL. Interactive Codex and
Claude sessions are first-class workloads, not a jobs-only exception. A user on
any admitted fabric machine opens the same Mind's Eye control surface, sees the
same conductor and fleet state, and dispatches through Brainstem's guarded input
path.

## Architecture

- Galaxy Brain remains the lifecycle, placement, identity, event, and read-only
  runner API layer.
- WezTerm mux is the native Windows interactive-session substrate. Galaxy Brain
  records pane, window, and randomized workspace identity and will only operate
  on an exact identity match. Unix hosts retain tmux.
- Brainstem remains the sole guarded input owner. Its web UI is the canonical
  cross-machine Mind's Eye surface on Windows; it captures and types through the
  WezTerm adapter while preserving the same classifier and queue gates.
- A limited, interactive-user Scheduled Task runs a hidden supervisor. It keeps
  WezTerm mux, `gbd`, `stemd`, and the pinned conductor available, and restarts
  daemon children without recreating a live conductor.
- `mindseye` and `eye` open `http://host-b:7431/` by default. LAN requests
  require Brainstem's bearer credential; Galaxy Brain's LAN GET surface has its
  own bearer credential and its existing trusted-network bind guard.

## Proven on host-b

- A real Codex conductor is live in WezTerm and classified correctly as working,
  dialog, and prompt-idle across its startup turn.
- Brainstem can capture the pane and deliver a queued send exactly once.
- Both LAN surfaces return 401 without a credential and 200 with the correct
  credential.
- Brainstem's Windows selftest passes all rig, fixture, transcript, queue,
  transport, and UI assertions.
- Killing both daemon children causes the supervisor to replace them while the
  conductor's exact pane/window/workspace identity remains live.
- A real command job completed the full placement-to-artifact lifecycle, including
  worktree isolation, reuse-proof PID identity, and artifact hashing.
- A real native Codex job completed in 19 seconds and returned the exact requested
  artifact. Windows `.cmd`/`.bat` entry points are resolved through `PATHEXT` and
  launched through a tested, quoted command-processor boundary.
- Windows credential files are judged by native ACLs rather than synthetic POSIX
  mode bits; ACL inspection fails closed and never exposes values to the shell.
- `.fabric` and `.cockpit` use protected, explicit current-user/SYSTEM/Administrators
  directory ACLs. Every job log is separately hardened before its child is created;
  ACL failure refuses the spawn.
- Re-registering the hardened Scheduled Task preserved both live daemon PIDs and pane
  6/window 6/workspace `gb-conductor-aede16b71145`, proving supervisor adoption still
  works after the security change.
- The native stack installer has a reproducible firewall contract: when elevated it
  creates a stack-specific rule for its Python executable, TCP 7431/8787, and the
  trusted LAN CIDR. A non-elevated run reports that it made no firewall change.
- The complete native repository audit passes: 1,779 tests, zero failures, with
  45 explicit platform-mechanism skips.

## Remaining work

1. Add the verified peer record to `admitted-peers`. The self fingerprint is
   already present in `runners`. Never invent the peer at `192.0.2.20`; recover its
   announce bundle or console access and verify its fingerprint out of band.
2. Restore Claude authentication on host-b. Codex is authenticated now, but
   Galaxy Brain correctly refuses Claude placement because the cached token is
   expired.
3. Test Mind's Eye from a second physical fabric machine using the hostname and
   token unlock flow; local LAN-address tests prove binding/authentication but
   do not prove the remote firewall path.
4. Perform one real Windows logoff/logon or reboot acceptance check. The task has
   an enabled at-logon trigger, a five-minute watchdog, limited privileges, and
   `IgnoreNew`; stop/start, re-registration/adoption, and child replacement are
   proven, but a cold user-session transition has not been performed during active work.
5. Run the stack installer once elevated to materialize the scoped firewall rule.
   host-b currently has a broad user-created “Allow Python” rule; it was not
   narrowed automatically because unrelated Python services may depend on it.
6. Port or replace tmux-only layout mutation in the legacy Mind's Eye terminal
   composer only if it adds value beyond the web surface. It is not required for
   consistent cross-machine operation.

## Rejected pivot

Do not replace Galaxy Brain with orgtree. Borrow its proven ideas selectively,
but keep Galaxy Brain's fabric identity, guarded dispatch, lifecycle records,
and separation between read-only runner transport and Brainstem-owned input.
The Windows work reinforces that boundary instead of collapsing it into a
terminal-specific orchestrator.
