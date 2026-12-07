# Proposal — onboarding: the one-liner

> **RULED 2026-08-17 — conductor-ruled per the operator's stated preferences**, under his explicit
> delegation (*"I can't reasonably review all of what you've generated… need high level
> questions/concerns brought to me"*). **Accepted — proceed**, with download-verify-execute rather than a pipe. A recorded, reversible default: say the word and it
> is reversed. See `ROADMAP.md`.

Design only. Named in `ROADMAP.md`. The operator, near-verbatim:

> make sure our README has as simple instructions as possible, ideally a **one-liner incantation
> we can run on any host no matter what**, to start it up and/or join an existing fabric.

**Process.** Drafted, reviewed by Codex with a refutation mandate, returned REQUEST_CHANGES with
sixteen findings, rewritten. **One of them rejects the shape the operator asked for, on a technical
ground rather than a preference** (§2), and two retract claims the draft made.

---

## 1. The goal survives; the mechanism does not

The operator's actual requirement — *one documented command per platform that takes a bare host to a
known state and tells you what is missing* — is right, achievable, and worth building. The
`curl | sh` **shape** does not survive review.

---

## 2. Why `curl | sh` is rejected: it cannot verify what it runs

A pipe-to-interpreter **executes bytes as they arrive**, before a complete SHA-256 of the payload
can exist. So a piped script **cannot verify itself** — by the time the digest could be computed,
half of it has already run. `irm | iex` has the identical flaw. The draft proposed carrying a
digest in the handed-out command; that idea is sound and **incompatible with the pipe.**

**The shape that keeps the ergonomics and gains the verification** is still one command:

```sh
set -eu
t="$(mktemp)"                              # securely created; a predictable name is a race
trap 'rm -f "$t"' EXIT                     # removed on every exit path, failure included
curl -fsSL "<url>" -o "$t"                 # -f so a 404 page cannot become a script
echo "<sha256>  $t" | shasum -a 256 -c -   # non-zero on mismatch; set -e stops here
sh "$t" --join <conductor>                 # reached only if the digest matched
```

```powershell
$t = Join-Path $env:TEMP ("fabric-up-{0}.ps1" -f [guid]::NewGuid())  # .ps1, or it will not run
try {
  Invoke-RestMethod "<url>" -OutFile $t
  if ((Get-FileHash $t -Algorithm SHA256).Hash -ne "<SHA256>") {
    throw "fabric-up: digest mismatch - refusing to execute"         # MUST fail, not fall through
  }
  & $t -Join <conductor>
} finally {
  Remove-Item $t -Force -ErrorAction SilentlyContinue
}
```

**Both are written out in full deliberately.** An earlier draft of this very section used an
undefined `$t` and a PowerShell branch with no `else`, so a digest **mismatch exited successfully**
— a snippet demonstrating verification that silently skipped it. That is the one place where
failing closed is the entire point, and it is exactly what gets copied verbatim.

Not as pretty as `curl | sh`, and honest. **Never `curl | sudo sh`** (§7).

---

## 3. Two claims from the draft, retracted

- **"A downloaded script cannot half-run" — false.** A script is not a transaction. It can install
  a firewall rule and then fail before registering a service, through a command error, a lost
  connection, a reboot, a full disk, a privilege failure or an interruption. What running a file
  *does* fix is the specific interactive-paste control-flow bug observed on Windows, where
  `$ErrorActionPreference = 'Stop'` terminated one statement and the paste carried on. That is a
  real fix and a much narrower claim. **Partial mutation must be handled by the installer being
  resumable and idempotent** — completion markers written only after a verified step, atomic file
  replacement, native exit codes checked, and the durable state reported on failure.
- **"The fabric trusts the joining host with nothing until admitted" — materially misleading.**
  Admission *delays* access; it does not repair a compromised bootstrap. A malicious installer can
  steal the private key it just generated, alter the service, capture the conductor token when it
  is later entered, and simply **wait to be admitted**. Fingerprint verification proves *which key
  was presented*, never that the host or its software is trustworthy. **Software authenticity is
  therefore a prerequisite to admission, not a consequence of it** — the announce bundle must
  carry the release identifier and artifact digest, and admission assumes the candidate host was
  independently trusted.

---

## 4. What the one-liner must never do

Admission is C-6: The operator verifies an out-of-band bundle and appends a fingerprint himself. **If a
script could join a host, then anyone who runs the script joins.** So the wrapper prepares a
*candidate*; it never creates a *member*.

The token likewise never appears in argv — `ps` and shell history — which is why
`fabric conductor set --token-stdin` has no `--token` flag.

**And the token must not be transmitted at all until the transport ruling lands** (`CONTRACT`
§16.1). Bootstrap has no way today to authenticate the conductor endpoint: a CGNAT address is not
an identity, and a candidate that sends its token to whatever answers is a candidate that can be
phished. **Join material must bind the conductor's address to the conductor's key fingerprint.**

---

## 5. The join protocol — three transitions, not "two acts"

The draft said "two acts". There are three security-relevant transitions, and the ordering matters:

1. **Candidate prepares.** Installs, creates an identity, emits a canonical announce bundle.
2. **Owner admits.** the operator verifies the bundle out of band and appends the fingerprint.
3. **Candidate is configured.** It authenticates the conductor endpoint, supplies the token via
   `--token-stdin`, connects, and **verifies the conductor recognises the same identity.**

**`--join` must never report that joining is complete** when it has only written local
configuration. It has prepared a candidate; that is what it should say.

## 5.1 The announce bundle is data, not a command

The draft proposed printing a literal `fabric admit <fingerprint> <name>` for the operator to paste.
**That is a social-engineering surface**: the line would be assembled from candidate-controlled
data, and hostnames can carry misleading or shell-significant characters. Instead: a **strict,
versioned, machine-parseable bundle** with canonical fingerprint encoding and bounded fields;
**The operator chooses or confirms the member name himself**; and any displayed command is labelled a
draft to be compared out of band, with every field validated and quoted. The bundle never carries
a token, a private key, a repository credential, or a reusable enrollment secret.

---

## 6. Re-running on a host that is already something

Undefined in the draft, and unsafe: a rerun could rotate an identity, replace a token or
`conductor.json`, or print a fresh admission request for an already-admitted fingerprint. The
required state matrix:

| host state | behaviour |
|---|---|
| clean | install; create exactly one identity |
| partially installed | **resume**; never replace an existing identity or config |
| installed, unadmitted, same role/conductor requested | no-op + preflight |
| already an admitted member | **status and preflight only**, by default |
| contradictory `--new` / `--join` / different conductor | **refuse**; require an explicit reconfiguration command |
| repair, upgrade, identity rotation, role migration | **separate explicit operations**, never implicit in a rerun |

Where remote admission state cannot be queried securely, report *"locally configured, remote
admission unknown"* rather than guessing.

**`--new` on a non-clean host is not "writes nothing".** Because *absence* of `conductor.json`
means conductor by convention, a **failed `--join` can leave a machine looking like a conductor** —
a real hazard created by that convention. So: inspect state before mutating, write `conductor.json`
atomically, never delete one during `--new`, and distinguish in the report between "conductor by
current convention" and "bootstrap completed in new-fabric mode".

---

## 7. Privilege separation

Do not run the whole thing elevated, and never `curl | sudo sh`. Four phases:

1. **unprivileged** authenticated download;
2. **verify** digest/signature;
3. **narrowly elevated** — binaries, service definition, firewall rule only;
4. **as the intended service account** — identity, token, configuration.

Otherwise a bootstrap that holds repository credentials also holds administrative rights, or
identity is created under the wrong account with secrets exposed to privileged subprocesses.

---

## 8. Distribution — and the thing nobody has ruled on

**The repository is private**, so there is no URL a new host can fetch without a credential, and
`git clone` needs one anyway.

The draft said `curl | sh` therefore "buys almost nothing". **Directionally right, overstated.** A
downloaded artifact can avoid requiring Git, reduce transferred bytes, and give a stable versioned
install interface. It does not avoid private-repo authentication, improve trust, or make anything
atomic. **The valuable part is the wrapper and its lifecycle contract, not `curl`.**

Three decisions are being conflated and should be separated: **onboarding UX**, **artifact
distribution**, and **repository visibility**.

| option | cost |
|---|---|
| **(a) publish the repo** | trivial fetch — but publication is **irreversible**, and scrubbing the working tree is insufficient while infrastructure identifiers live in **git history** (host-a's public IP appears in 15 files), releases and issues |
| **(b) a small public bootstrap that fetches the private repo** | **mostly a credential-exposure trap**: the bootstrap must obtain an SSH key, PAT or `gh` authorization, possibly while privileged, and it creates two independently mutable supply-chain components. Only viable with a narrowly scoped, short-lived, read-only credential used **unprivileged**, fetching an **immutable release artifact**, verified before any elevation |
| **(c) keep private; authenticated clone remains the distribution** | works today, no new infrastructure, no new trust story — and not the incantation the operator described |

**Recommend (c) now.** Build the wrapper; keep the authenticated clone as distribution; revisit
artifacts only when avoiding Git is an actual requirement rather than an aesthetic one.

---

## 9. Upgrade, uninstall, revocation

- **Pin a release in the handed-out command.** An unversioned bootstrap means "install whatever is
  current", which makes reruns non-reproducible and permits accidental downgrade or an
  incompatible runner/conductor pair. `--upgrade` is explicit, with compatibility checks, staged
  replacement, pre/post preflight, rollback, and config preservation.
- **Uninstall and revocation are different operations and both are needed.** `fabric uninstall`
  stops and removes service, firewall rule and binaries while **preserving identity and config by
  default**; `--purge-identity` is explicit. Removing software locally does **not** remove the
  fingerprint from `admitted-peers` — so uninstall must always print the separate human revocation
  action, and the conductor needs a revoke workflow.

---

## 10. "Any host no matter what" is not yet a credible claim

Unix and native Windows differ in launch syntax, privilege handling, hashing tools, service
managers and failure semantics. And **`install.ps1` has never been executed anywhere** — its
existence is not platform support.

What can honestly be promised: **one documented workflow, with a platform-specific launch
command.** Acceptance requires clean-host and rerun tests on macOS, Linux and Windows, covering
interruption after each mutating step, no-TTY operation, insufficient privilege, pre-existing
member state, failed upgrade, and uninstall/reinstall — with `install.ps1` actually executed
before it is advertised.

---

## 11. Sequence

**After the transport ruling** (`CONTRACT` §16.1). What a joining host binds, what it trusts, and
whether a tailnet is involved at all are decided there; §4's requirement that join material bind
an address to a key fingerprint depends on it. Building the wrapper first means building it twice.

---

## 12. What this asks of the operator

1. **Accept that `curl | sh` is replaced by download-verify-execute** (§2). Same one command, one
   more step, and it is the only version that can check what it runs.
2. **Publish or not** (§8) — noting publication is irreversible and history matters, and that (c)
   is the recommendation until avoiding Git is a real requirement.
3. **Confirm the wrapper never admits** (§4) and that `--join` reports *prepared*, never *joined*.
4. **Confirm sequencing after the transport ruling** (§11).
