# Security policy

Galaxy Brain is a **one-maintainer, pre-1.0 project**. This file says where to send a security
report, what counts as one here, and what response you can actually expect. Everything below is
what can be promised rather than what reads well.

## Reporting

**Report privately. Do not open a public issue for a security problem.**

Use GitHub's **private vulnerability reporting** on this repository: the *Security* tab →
*Report a vulnerability*. That keeps the report between you and the maintainer until there is
something to say publicly.

> **Maintainer note — this must be switched on before the repository is public.** Private
> vulnerability reporting is not enabled as of 2026-08-26 (`gh api
> repos/OWNER/REPO/private-vulnerability-reporting` returns 404), and the repository is still
> private, so no outside reporter exists yet. Enable it at *Settings → Code security* at the
> same time the repository is published. A `SECURITY.md` that names a channel nobody can reach
> is worse than none, because the reporter believes they have reported.

If that channel is unavailable to you, open a public issue containing **only** the words
"security report, requesting a private channel" and no details, and wait to be contacted.

## What response you can expect

**There is no SLA, and this project will not pretend to one.** A single person maintains it
alongside other work.

- **Acknowledgement: best effort, usually within a week.**
- **If two weeks pass with no reply, assume the report did not arrive** and ping the public
  issue tracker with no details, as above.
- **No bounty, no swag, no guaranteed timeline for a fix.** Credit in the release notes if you
  want it.

A 48-hour triage commitment is the kind of promise this project cannot keep, and making it
would be the same forward-promise failure the rest of these documents work to avoid.

## Scope — read this first, it will save you time

**Galaxy Brain is designed for a single operator running it on machines they own and trust.**
`README.md` states that above the fold, along with the two properties that follow from it. Those
properties are **documented design, not vulnerabilities**, and a report that restates one will
be closed with a pointer here:

- **Jobs run unsandboxed, as you.** A job gets an isolated git *worktree* — filesystem
  workspace isolation, not process isolation. It runs with your uid, your PATH and your
  credentials. There is no container and no user separation.
- **The bus is not a trust boundary.** Authorization is checked when posting through the CLI,
  not on the bus file, which has no write authentication. Any process already running as your
  uid can append a job event and have it executed.

**So: an attack that requires the attacker to already run code as the operator's own uid is
out of scope.** That is the threat model this project openly declines to defend against, and
the README says so before anything else.

### In scope

These are the promises the project *does* make, in `docs/CONTRACT.md`. A way to break one is a
real report, and a valuable one:

| promise | where it is stated |
|---|---|
| **A credential value never reaches the bus, a log, an artifact, or an error string** — `needs:` carries names only | CONTRACT §0 rule 5 |
| **Every runner HTTP route is `GET` and non-mutating** — no request *to* a runner causes execution. This does not cover what a runner pulls: there it runs only what its pinned conductor signed, but it sends its credential before it has authenticated the server (the known issue in [../SECURITY.md](../SECURITY.md)) | CONTRACT §10.1 |
| **The daemon refuses to bind an unspecified or globally routable address**, under every configuration, including an operator file that asks for one | `transport.is_allowed_bind`, CONTRACT §5.1 and §16.1 |
| **Every caller needs a bearer — its per-node credential, or the shared token only while the legacy switch is on. A loopback socket peer confers no identity (bar the anonymous `/api/health` probe and the off-by-default `loopback-trusted` opt-in), and the peer address comes from the socket, never a header** | `api.RunnerHandler._principal`, `api.ANONYMOUS_PATHS`, `transport.loopback_trusted` |
| **`--ref` is a full 40-hex sha, never a branch**, so a job cannot be redirected by moving a ref | `spec.SHA_RE`, CONTRACT §4.1, `AGENTS.md` |
| **`gb selftest` writes nothing outside its temporary directory** | its own `selftest passed (nothing was written outside the temporary directory)` line |

Also in scope, though less dramatic: a path traversal through a session or job name, a way to
make one job read or write another's worktree, and anything that causes a runner to execute
work it was never sent.

## Supported versions

`main` only. There is no tagged release yet and no backport branch; if a fix lands, it lands on
`main`. Anything you have cloned before that is unsupported.

## Disclosure

Report privately, give a reasonable window to fix it, then publish whatever you like. If a
fix takes longer than you think reasonable, say so and publish — an unmaintained embargo helps
nobody. There is no minimum embargo demanded here.
