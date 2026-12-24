# Security — Mind's Eye

Mind's Eye composes a tmux workspace. It has no server, no network listener, no
credentials and no dependencies, so most of the usual surface is simply absent —
and saying so is more useful than a page of boilerplate. What is left is small,
specific, and written out below.

**Verified against `main` on 2026-08-25.** Where a claim is a measurement, the
command that produced it is given. Where it is not, it says so.

## Reporting a vulnerability

Report privately, **not** as a public issue:

* GitHub → the repo's **Security** tab → **Report a vulnerability** (private
  advisory). *Unverified:* whether private reporting is enabled on this repo has
  not been checked from an account that can see the setting.
* If that is unavailable, open a public issue that says only *"security report,
  please open a private channel"* — no detail — and wait to be contacted.

There is no SLA and no bounty. This is one person's tooling; expect a human
answer rather than a process. Do not include live session names, hostnames or
transcript excerpts in a first report.

## What is in scope

The repo's own code — `mindseye/`, `bin/eye`, `install.sh`,
`tests/parity_check.sh` — and the installed layout it produces.

**Out of scope, and it matters here:** Galaxy Brain and Brainstem are separate
repos with their own boundaries, and tmux, ssh and the agent CLIs are upstream.
eye drives tmux; it does not sandbox it. See `docs/CONTRACT.md` §1.

## The threat model, stated plainly

**eye assumes it is running as you, on your machine, for you.** Everything it
does — moving a pane, starting a command, binding a key — is something the
operator's own shell could already do. It grants no privilege, and it draws no
boundary between the operator and the code it starts, because there is nothing
underneath it to enforce one.

Two consequences that are real rather than theoretical:

1. **The layout file is code execution.** A slot hosts a command and eye runs
   its argv (`docs/LAYOUT.md`; `eye` deliberately has no opinion about what runs
   in one — CONTRACT §4.4). So anything that can write
   `~/.fabric/mindseye-layout.json` — or the pre-migration `perch-layout.json`
   it still falls back to — can run a command as you the next time you open a
   workspace. That is by design and it is the same trust as `~/.bashrc`. It is
   worth knowing on a shared or multi-agent machine, where "same UID" and "same
   person" are not the same sentence.

2. **A borrowed panel IS a live conversation.** eye *moves* a pane into a panel
   with `join-pane` rather than copying or re-attaching it (CONTRACT §2.1).
   Anyone who can reach your tmux server can therefore reach that conversation —
   which was already true of the session, and stays true inside a workspace. The
   security-relevant part is availability, not confidentiality: killing the
   workspace without `eye release` destroys the session. That is the failure
   this project spends most of its guards on.

## What the sweep looked at, and what it found

Run 2026-08-25 against `main`.

| checked | result |
|---|---|
| dependencies | **none.** Stdlib-only Python 3; `grep -h '^import\|^from' mindseye/*.py` yields `json`, `os`, `shlex`, `subprocess`, `sys` and the package's own modules. Nothing vendored, nothing to audit, no lockfile to go stale. |
| `shell=True`, `os.system`, `eval`, `exec` | **none.** Every subprocess is an argv list — `subprocess.call` / `subprocess.run` with a list, never a string. |
| deserialization | `json.load` on the layout only, wrapped so a corrupt file costs the arrangement and never the workspace (CONTRACT §4.1). No `pickle`, no YAML, no `marshal`. |
| network | **none.** eye opens no socket and fetches nothing. `install.sh` reaches no network and needs no sudo. |
| secrets in the tree | none found (`git log -p` spot-check for key/token patterns, plus a working-tree grep). eye handles no credential of any kind. |
| paths written | `bin/eye`, the `bin/perch` compat symlink, `lib/mindseye/` (+ a `lib/perch` compat symlink), an install stamp, and the layout file. The installer refuses to overwrite a deployment this tree does not contain (`docs/INSTALL.md`). |
| shell injection | **one finding, fixed in this pass** — see below. |

### The one finding: the remote-attach command was unquoted

`slot_command` builds the remote case as `ssh -t <host> "<tmux attach …>"`.
ssh's remote command is a **string handed to a shell on the far host**, and the
argv was joined with plain spaces. A remote session named `x; <anything>` would
therefore have run `<anything>` on that node as soon as an operator pointed a
panel at it. Session names come off the fabric — from whoever created the
session — so they are not a trust boundary.

Fixed by quoting every element (`shlex.quote`) before the join. `shlex.quote` is
a no-op on ordinary names, so the command produced for every real session is
byte-identical to before. The guard is
`tests/test_workspace.py::SlotCommandTest::test_a_remote_target_is_QUOTED_for_the_far_shell`,
written first and seen to fail.

Severity, honestly: **low**. It needs an attacker who can name a session on a
node you already `ssh` into, and an operator who then selects it. It is
nonetheless the exact class of bug this file exists to look for, and it was
sitting in the only place in the codebase where a name becomes shell syntax.

### What was NOT verified

* **No fuzzing, no formal review, no third-party audit.** This is a sweep — an
  hour of targeted reading, per the fleet standard — not an audit.
* **`tests/parity_check.sh` was not run** in this pass. It types into a live
  agent session and interrupts generations; it is an acceptance harness, run by
  hand against throwaway sessions.
* **The remote path was not exercised against a real remote node.** The ssh
  command shape is unit-tested; nothing here has attached to a node that
  actually hosts an agent session.
* **No Codex session has been through the parity harness** (`AGENTS.md`,
  `docs/PARITY.md`). Not a security claim, but it is the one place this repo's
  "proven" list is narrower than it reads.

## Supported versions

minds-eye has no releases of its own: it ships in the galaxy-brain releases, tagged at the root of the
repository. `main` is the only supported version; a fix
lands there.
