# Security policy

Galaxy Brain is a **one-maintainer, pre-1.0 project**. This file says where to send a security report and what to
expect. It covers all three layers in this repository: galaxy-brain, brainstem and minds-eye.

## Reporting a vulnerability

**Report privately, and do not open a public issue for a security problem.**

Use GitHub's **private vulnerability reporting** on this repository: the **Security** tab, then **Report a
vulnerability**. The report stays between you and the maintainer until there is something to say publicly. There is
no email address for reports, on purpose: the GitHub channel needs no personal mailbox and keeps every report in one
place.

If that channel is unavailable to you, open a public issue that says only "security report, requesting a private
channel", with no details, and wait to be contacted.

In a first report, please leave out live session names, hostnames, tokens and transcript excerpts. Describe the class
of problem and how to reproduce it on a fresh install.

> **Maintainer note: switch this on before the repository is public.** Private vulnerability reporting is a
> per-repository setting (*Settings*, *Code security*). A policy that names a channel nobody can reach is worse than
> none, because the reporter believes they have reported.

## What you can expect

- **There is no SLA and no bug bounty.** One person maintains this alongside other work.
- **Acknowledgement:** best effort, usually within a week. If two weeks pass with no reply, assume the report did not
  arrive and ping the public issue tracker, with no details, as above.
- **Credit** in the release notes, if you want it.

## Scope

**Galaxy Brain is built for one operator running it on machines they own and trust.** Jobs and agent sessions run
unsandboxed, as you, and the bus is not a trust boundary. So an attack that needs the attacker to already run code as
the operator's own user is out of scope. [galaxy-brain/SECURITY.md](galaxy-brain/SECURITY.md) says what that rules out
and which promises *are* in scope.

**Permission prompts are off for the conductor, by default.** `cccond` (and `prefix` + `g`) starts Claude Code with
`--dangerously-skip-permissions`, so the conductor runs commands, edits files and uses the network without asking you
first. Anything that can put text in front of it can act as you, and while the known issue below is open, a forged
job or bus line that reaches a session with prompts off does more harm than one that reaches a prompted session.
Details and what to do: [brainstem/SECURITY.md](brainstem/SECURITY.md#known-accepted-risks).

## Known issue: machine-to-machine credentials on an untrusted network (2026-12-08)

**Do not run federation over a network you do not fully trust.** A server that answers at a peer's address can
capture credentials. Use a tunnel, or keep to one machine, until the fix ships.

When one machine fetches from another (a runner polling its conductor, the conductor mirroring a runner, a runner
fetching a job), galaxy-brain sends that machine's per-node bearer over plain HTTP, and it does so **before** it has
checked which machine answered. The only check made first is that the address is inside your declared
`trusted-networks`. So anyone on that network who can read the traffic, or who can answer at a peer's address, can
capture the credential. This applies to gb's own fetches whatever `bearer=` label a peer carries. In brainstem,
`bearer=lan-http` behaves the same way, and only `bearer=pin:<sha256>` checks the server before sending anything.

**What is checked today, and what it does not cover.**
- A reply that names no fingerprint, or a different one, is refused. That check reads the reply, so the credential
  has already been sent, and the fingerprint header is a claim, not a proof: a server that knows the fingerprint (it
  is not a secret) can state it.
- The conductor signs job dispatches, job cancels and session requests, and a runner verifies the signature against
  the conductor key it pinned before it runs or cancels anything. A server that only answers at the conductor's
  address cannot forge one. A runner on a build from before this signing does not check, so upgrade every runner.
- Neither check keeps the traffic or the credential private.

**What to do until the fix ships:**
- Carry the links over an SSH tunnel (`gb link` declares and runs one). Plain HTTP over the LAN is not recommended.
- A WireGuard or Tailscale link you set up yourself also works; declare those addresses instead (for
  brainstem, `bearer=tailnet-http`). Inside a tailnet, any node holding a peer's tailnet address is still trusted,
  so keep the tailnet to your own machines.
- If you think a credential was exposed, revoke that machine (`gb revoke`) and admit it again.

**The fix:** pinned TLS, so that the client authenticates the server before it sends any credential. It is designed
([DESIGN-link-auth](galaxy-brain/docs/notes/DESIGN-link-auth-2026-12-22.md)) and **not built**. A GitHub security
advisory will be published when the fix ships. Details are in [docs/SECURITY-MODEL.md](docs/SECURITY-MODEL.md#what-is-not-claimed).

## What each layer's attack surface is

Each layer states its own surface, its trust boundaries and what it does not defend against:

- [galaxy-brain/SECURITY.md](galaxy-brain/SECURITY.md): the runner, the HTTP API, federation between machines and the
  bus.
- [brainstem/SECURITY.md](brainstem/SECURITY.md): reading terminal panes and typing into them, the daemon's control
  transport and its gate.
- [minds-eye/SECURITY.md](minds-eye/SECURITY.md): the tmux workspace, which has no server and no network listener.

Where a layer's file and this one disagree about *where to report*, this file wins.
