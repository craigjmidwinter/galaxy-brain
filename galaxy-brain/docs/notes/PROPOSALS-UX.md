# Proposal — the UX control plane: web UI + a thin attach launcher

Design only. Reviewed once by Codex with a refutation mandate; **REQUEST_CHANGES, twelve
findings**, and it was right on the two that mattered most: the "loopback control behind a tailnet
web server" is a confused deputy, and "the k9s CLI does not nest the director" is **factually
false**. This is the rewrite. The headline changed: **the full k9s TUI is not built first — most
of its function is the web UI, and the terminal deliverable shrinks to a thin, stateless attach
launcher until measured use proves a TUI is needed.**

The operator ruled two **complementary** deliverables. What survives that ruling intact is the *web UI as
home* and *host-independent attach*; what the review dismantled is the idea that a persistent
two-pane TUI is a different thing from a home.

## 0. The tension, resolved honestly this time

The cockpit decided **"not a TUI"** (`cc-cockpit` GROUND-UP §4) and the operator dislikes the nested-tmux
smell (§5.2) and prefers to leave the terminal. The draft claimed a k9s TUI escapes this because
it is an "operator tool, not a home". **The review demolished that**, correctly:

- A TUI with resource lists, live refresh, drill-in, logs, shells and a persistent split **is a
  home surface by function.** "It's only for operator moments" is a usage claim, not an
  architecture, and cannot be enforced.
- **Every k9s feature except the interactive attach duplicates the web UI.** The lists, the
  hierarchy, the logs, the health — all of it is the web UI's job.
- **The split-of-ssh-attaches IS nested tmux.** A local pane running `ssh` whose remote foreground
  is a tmux client is nested tmux; who owns the remote session is irrelevant. Prefix collisions,
  copy-mode, resize, detach-key propagation all apply. The draft's "it does not nest the director"
  was simply wrong.

So the resolution is not a clever framing — it is a scope cut. **The web UI carries everything the
TUI would have shown. The terminal carries only what a browser genuinely cannot: two live
terminals you type into.** And even that is not a TUI the fabric builds — it is two attach
commands the *native terminal emulator* splits.

---

## 1. The web UI control plane

### 1.1 What it shows

Nodes and labels, jobs (state/node/spec/artifact), the session hierarchy (director → managers →
subagents), a session's live read-only stream, a job's log, and the asks needing the operator — plus the
lists, drill-in, and health that the k9s TUI would otherwise have duplicated.

### 1.2 It is not "largely an assembly job" — that claim is withdrawn

The review was right that raw endpoints are observations, not a coherent distributed model. The
web UI needs a **director-side read projection**: a rebuildable derived cache (not a new source of
truth, but real state) that supplies what raw events cannot —

- globally unique node/job/session identities, and resolving a selected row to the *correct node*;
- snapshot-plus-stream race handling, reconnect cursors, retention expiry;
- federation dedup/ordering/partition recovery already handled by `federation.py`'s
  `(origin, origin_offset)` identity, surfaced to the UI;
- stale-node and unknown-state representation, per-node version skew;
- live-update fan-out to browsers with backpressure;
- log rotation/truncation/interleaving and unavailable-node behaviour.

This is a **read gateway on the director**, holding node bearer credentials **server-side** so they
never reach JavaScript, and giving browsers short-lived read sessions. It is the single biggest
piece of real work in this proposal and the draft hid it.

### 1.3 The hierarchy needs explicit identity, not `toolUseId` inference

`toolUseId` describes an *invocation*, not durable ownership — it cannot answer manager restart,
reassignment, a subagent outliving its spawning tool call, or a project rename. So the manager
tier's events must carry explicit immutable fields: `project_id`, `role`, `manager_id`,
`parent_agent_id`, `session_id`, `generation`, and lifecycle timestamps, with authoritative
relationship-change events. This is a **requirement the manager tier build must satisfy**, fed back
into `ARCHITECTURE-RATIFIED.md`, not something the UI can reconstruct.

### 1.4 The security model — corrected, because the draft's was a confused deputy

**A tailnet-reachable web server that proxies into the director's loopback control is not
loopback-only.** A remote click becomes inbound-request → local POST → runner execution, with the
web server as confused deputy. So:

- **Two capability planes, not one token.** The **tailnet surface is strictly read-only.** Reads
  get short-lived read sessions with origin/CSRF protection; the runner bearer credentials live
  only server-side in the read gateway.
- **Mutation requires a genuinely local channel**, and here is the mechanism the draft hand-waved:
  browser JavaScript **cannot open a Unix-domain socket**, so "answer via the local channel" needs
  a named bridge. The bridge is a **local mutation agent** — a small process running on the
  director's own machine (part of the native shell the cockpit already decided on, GROUND-UP §4)
  that listens on the UDS and is the *only* client of it. **The bridge, named concretely:** the
  native shell is a WKWebView/Tauri app (GROUND-UP §4), and the webview reaches the local agent
  through **native-host IPC — a message-handler the webview host injects (e.g. `postMessage` to a
  Swift/Rust bridge) that the app process relays to the UDS.** This is a capability of *the app*,
  not of a URL: it exists only inside the native shell's own webview, cannot be reached by
  navigating a plain browser to any address. But **"absent from the served HTML" is not by itself
  the boundary** — the handler lives in the webview's JS world, so *whatever content that webview
  runs* could call it. The enforcement, stated as requirements the native shell must meet:
  (a) **the mutation webview only ever loads trusted local content** — the app's own bundled UI or
  the director's own loopback origin, never a tailnet or remote URL; navigation away from the
  allowlisted origin is blocked, not merely discouraged; (b) the native handler **validates the
  calling origin on every message** against that allowlist and **rejects subframes and any
  untrusted origin**; (c) the mutation UI runs in an **isolated content world** separate from any
  page content, so injected page script cannot see the handler; (d) **per-request authorization** — the ask-id and
  idempotency key give *correlation and replay control*, which is **not permission**; so the local
  agent additionally validates an **unforgeable authorization** minted by the director and bound to
  the exact mutation, the ask-id, the trusted principal/session, the scope, and an expiry, and
  **rejects a mismatch, a reuse, an expired token, or an ask the principal is not entitled to
  answer**. (This is the mutation half of §1.5's ledger-owned CAS: the ledger authorises, the agent
  enforces.) A *separate* read-only webview (or a plain browser) may show the tailnet page; it
  has no handler and no navigation path to the mutation world. Explicitly **rejected: a loopback
  HTTP endpoint** — binding `127.0.0.1` is not enough, since any page the browser loads can POST to
  localhost (DNS-rebinding / CSRF), so a loopback mutation port would be remotely drivable. Native
  IPC under (a)–(d) has no such surface — but it is secure by those four **enforced** properties,
  not by "the handler isn't in the HTML".
- **So "answering an ask from the phone" is not available in this design.** The phone reads and
  watches; answering happens at the director's own machine (native shell) or is a separate,
  explicitly-ruled revocation of "no inbound route can cause execution". Stated plainly rather than
  blurred.
- **The manager envelope is enforced, not declared.** Identity *fields* on an event are not a
  boundary — a sender can assert any field. So: a manager's proposal is an **authenticated
  envelope** (signed by the manager's peer key, §16 transport identity), the director **validates
  the signature, rejects any sender-asserted "trusted" field, appends its own trusted identity
  record**, and only then admits it against the capability/budget envelope. The web UI can never
  mint a manager identity or widen a project scope, because it does not hold a manager's key.

### 1.5 Answering an ask — an id is necessary, not sufficient

Carrying `[ask:<id>]` stops ambiguous prose association; it does **not** stop loss or premature
closure. So: the durable ledger is the **sole owner** of ask state, transitions are versioned
compare-and-set with idempotency keys, and **the renderer has no "close" operation** — it submits
an answer, keeps the ask until durable acknowledgement, and **reconstructs unresolved asks from the
ledger on every reconnect.** Duplicate, stale, timeout and multi-tab races are specified, not
assumed.

---

## 2. The terminal deliverable — a thin launcher, not a TUI (yet)

### 2.1 What it is

```
fabric ls [jobs|sessions|nodes]     # non-interactive, machine-readable, for the eye and for scripts
fabric attach <global-session-id>   # resolve id -> node, revalidate it still exists, exec ssh -t tmux attach
```

`fabric attach` is **stateless**: it resolves an opaque global session id to its node *immediately
before* attaching, host-key-pins, uses **validated argv arrays never shell-built strings**, and
then `exec`s the ssh client so the CLI process *becomes* the attach — nothing to leak, orphan, or
own. It sets **ssh keepalives** (`ServerAliveInterval`/`ServerAliveCountMax`) so a partitioned link
tears the client down rather than hanging, and **never uses `tmux attach -d`** (which would evict a
human already attached). Kill it and you have killed one ssh client; the remote tmux session
survives **because tmux sessions are detach-surviving by construction and the launcher wrapped
nothing** — but that survival is an **acceptance test, not an assumption**: crash the launcher,
close the terminal, sleep the laptop, and partition the link — the remote session survives each,
verified independently. **A remote *reboot* is the one case where it does not, and that is
correct, not a bug:** a tmux server dies with its host. A rebooted node's sessions are gone, and
the honest behaviour is that `fabric attach` **revalidates existence and reports the session as
gone** rather than pretending to reattach — recreating it is the fabric's restart-from-spec path
(a manager re-requests the session), not something `attach` fakes.

### 2.2 The split, and why the fabric does not build it

The operator's ask — director on one side, a project's manager on the other — is delivered by the
**native terminal doing the splitting** and running two `fabric attach` commands:

```
# in the terminal the operator already has open (iTerm/tmux/wezterm split, or two windows)
fabric attach director
fabric attach mgr/orchard
```

- **No tmux owned by the fabric CLI.** The **non-nested path is native terminal-emulator panes or
  windows** (iTerm/wezterm/Terminal splits), each running one `fabric attach` — recommended,
  because it has no multiplexer interactions at all. If the operator instead runs `fabric attach` inside
  his *own* local tmux, that **is** a nested configuration — remote tmux client inside local tmux —
  with the real prefix-collision, resize, copy-mode and detach-key interactions that implies. That
  is an **accepted** nesting because *they* chose it for their own terminal, which is categorically
  different from §5.2's objection: the cockpit inventing and owning a home layout. The fabric
  introduces no multiplexer; it hands back two attach commands.
- **Host-independence is in `attach`, not in a UI**: the global id resolves to a node via the
  authoritative session→node map, pins the host key, revalidates existence, and constructs the
  per-platform command (Windows needs its own ssh/tmux/path model, and Windows is jobs-only so it
  has **no sessions to attach** — `attach` says so rather than guessing).

### 2.3 The forbidden views, and why two are cut

The draft offered three right-pane views: manager session, a server's logs, a shell in the project
dir. After the review:

- **Manager session** — kept. It is an attach to a pre-existing fabric session.
- **A server's logs** — **read them in the web UI or via `fabric logs` over the GET endpoint.** A
  CLI that starts a remote `tail` is an execution mechanism, and interpolating a host/path into a
  remote command is an injection path.
- **A shell in the project dir** — **cut unless that shell is itself a pre-existing, named fabric
  session** provisioned through the authorised director workflow. `ssh -t host 'cd X && bash'` is a
  remote command plus an off-box interactive shell — it is *not* `ssh -t tmux attach`, and it
  crosses the keystroke boundary. If the operator wants a project shell, it is a session the manager
  creates, and then it is just another `fabric attach`.

### 2.4 When the full TUI gets built

**Not until measured use shows the web UI plus thin launcher cannot do the job.** The gate,
concretely: if the operator routinely strings `fabric ls` + multiple `fabric attach` together and wants
them as one live-refreshing surface, *that* is the demonstrated need a TUI serves — and building it
then supersedes GROUND-UP §4's "not a TUI" explicitly, as a ruling, rather than by claiming a TUI
isn't a TUI. Until then a TUI is speculative, duplicates the web UI, and reintroduces exactly the
multiplexer smell that was retired.

---

## 3. Reconciliation with the cockpit

- **Web UI = home, read + answer (via the local mutation channel).** This is GROUND-UP §4's
  decision, unchanged.
- **`fabric attach` = the host-independent hands-on primitive** the retired `cockpit-mirror` was
  gesturing at — but stateless and unowned, so it is not a new home layout.
- **cc-cockpit's conductor-as-home tmux probe** was "a probe, not a destination". Its answer: the
  home is the web client; the terminal is `fabric attach`, invoked deliberately; no fabric-owned
  tmux home exists.

## 3.5 Threat model, capabilities, and the acceptance gates (finding 12)

A control plane without these is not evaluable, so they are the deliverable's spine, not an
appendix.

**Capability matrix** — every actor, every operation, the one channel that permits it:

| actor | read nodes/jobs/sessions/logs | watch a stream | answer an ask | post / cancel a job |
|---|---|---|---|---|
| phone/browser over tailnet | yes (short-lived read session) | yes | **no** | **no** |
| native shell on the director host | yes | yes | yes (local agent → UDS) | yes (local agent → UDS) |
| a manager | — | — | — | **only** a signed envelope, director-validated |
| `fabric attach` (a human's ssh) | — | — | — | — (it types into a session; it is not an API) |

**Threats it must resist, each with the property that resists it:** confused-deputy mutation (the
read listener has no mutation handler and no forwarder to the UDS — by construction); ask loss or
double-close (ledger-owned CAS + reconstruct-on-reconnect + no renderer close); manager
impersonation (signature validation + director-appended identity); off-box keystrokes (attach is
`ssh -t`, never `send-keys`); credential exfiltration to JS (node bearers server-side only);
command injection (argv arrays, opaque ids resolved late, host-key pinning).

**Acceptance gates — measurable, and a build does not ship without them:**

1. A tailnet browser can read everything and **cannot** post, cancel, or answer — proven by there
   being no code path from the read listener to a mutation, not by a UI hiding a button — and a
   page served over the tailnet cannot invoke the native-host mutation handler, because it is
   injected by the app process and absent from the document.
2. An ask survives a browser crash mid-answer, a double-submit, and two tabs answering at once,
   with exactly one durable transition.
3. `fabric attach` killed / terminal closed / laptop slept / link partitioned — the remote
   session survives every one, verified independently. A remote **reboot** is the exception and
   the gate asserts the *correct* behaviour: the session is gone (a tmux server dies with its
   host), and `attach` reports it gone rather than silently failing.
4. A forged manager envelope (wrong signature, or a sender-asserted trusted field) is rejected and
   audited.
5. **The TUI-demand gate** (§2.4): a TUI is authorised only after logged use shows the web UI +
   `fabric ls`/`attach` cannot serve a real recurring need — and then it supersedes "not a TUI"
   explicitly.

Every mutation is audited with actor identity, and the audit is the same append-only bus the rest
of the fabric already trusts.

## 4. What this asks of the operator

1. **Accept the scope cut:** the web UI carries the lists/hierarchy/logs/health; the terminal
   deliverable is `fabric ls` + `fabric attach`, and the *native terminal* makes the split. A full
   k9s TUI waits for demonstrated need and, if built, explicitly supersedes "not a TUI".
2. **Rule on mutation reach:** read is tailnet-wide; **mutation (post/cancel/answer-ask) is
   local-only** unless they explicitly revoke "no inbound route can cause execution". A phone can
   watch and read; making it *act* is a separate, named decision.
3. **Note the feedback into the manager-tier build:** the hierarchy needs explicit
   `project_id`/`manager_id`/`parent_agent_id`/`generation` identity on manager events — the UI
   cannot infer ownership from `toolUseId`.
