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

## What each layer's attack surface is

Each layer states its own surface, its trust boundaries and what it does not defend against:

- [galaxy-brain/SECURITY.md](galaxy-brain/SECURITY.md): the runner, the HTTP API, federation between machines and the
  bus.
- [brainstem/SECURITY.md](brainstem/SECURITY.md): reading terminal panes and typing into them, the daemon's control
  transport and its gate.
- [minds-eye/SECURITY.md](minds-eye/SECURITY.md): the tmux workspace, which has no server and no network listener.

Where a layer's file and this one disagree about *where to report*, this file wins.
