# Proposal — transport v3: mTLS rendezvous on the public host

> **SUPERSEDED 2026-08-17 by CONTRACT §16.1 (LAN-primary).** This document argued a public-host
> mTLS rendezvous through several adversarial rounds and reached an honest verdict: on security
> and operational burden it is **worse** than a loopback posture, acceptable only because R-a+R-b+R-c
> left little else. The operator's response was to **collapse the problem instead of accepting the
> residual** — make the fabric's network the trusted LAN, use their own existing WireGuard for
> roaming, and stand up a Proxmox VM on the LAN as the first remote host. So there is **no public
> port and no rendezvous**. This document is kept as the record of *why* the public-host path was
> rejected, and as the design sketch for the **later in-band mTLS layer** (added on top of the LAN
> transport for confidentiality-in-depth, never as a public listener). The current transport truth
> is CONTRACT §16.1 and the first proof in `docs/QUICKSTART.md`.


> **REVIEWED, and the honest verdict the operator asked for is up front: on security and operational
> burden this is GENUINELY WORSE than the loopback-only SSH posture it replaces.** Its only real
> advantages are (1) it satisfies R-c (no SSH tunnel) and (2) it gives direct, application-visible
> peer identity without tunnel plumbing. It is worse in two concrete ways the round named: it
> replaces a loopback-only application posture behind an already-mature `sshd` with **a new
> internet-facing TLS/HTTP/application stack**, and it adds **CA custody, issuance, renewal,
> revocation, server authentication, Windows enrollment, public-service hardening, and DoS
> handling** that the loopback posture never needed. **Under R-a + R-b + R-c together it may be the
> only remaining acceptable topology — but constraint-compliance is not safety, and this document
> no longer pretends otherwise.** The public-port residual is the operator's to rule on with that verdict
> in hand.
>
> The round also found several of the first draft's claims **materially false** — CA validation is
> not a fingerprint allowlist, authentication is not authorization, and "the bus carries no
> secrets" is unsupported. Those are corrected below, not smoothed over.


Design only. **Third** transport ruling. The operator rejected the tailnet (round 1) and the SSH-tunnel
carrier (round 2, *"SSH does not seem like a better option"*). Three standing constraints now bind
the design, and this proposal must satisfy all three:

- **R-a** — no standing VPN membership on the laptop.
- **R-b** — no proprietary components in the transport stack.
- **R-c** — no SSH-tunnel carrier.

The operator's proposed shape, to **verify not assume**: the **k8s apiserver pattern** — a rendezvous
endpoint on the always-on host (host-a), HTTPS with **mandatory mTLS** *for this deployment*
(k8s itself supports other auth modes; we require mTLS), everyone dials **outbound** to it. This moves the already-accepted layered-mTLS ruling from "later" to **v1**, and
resolves the round-2 "mTLS over what path?" objection by siting the endpoint where a public route
already exists.

## 0. Measured foundations (2026-08-17, read-only)

| fact | measured | consequence |
|---|---|---|
| stdlib `ssl` does mandatory client-cert mTLS | `SSLContext(PROTOCOL_TLS_SERVER)` + `verify_mode = CERT_REQUIRED` + `load_verify_locations` | R-b satisfied: **no proprietary dependency**, no non-stdlib package. An unauthenticated client's TLS handshake fails — the TCP socket opens, but no application byte is ever exchanged |
| openssl present for cert generation | Mac 3.6.3, host-a 1.1.1w | our own CA is `openssl` CLI; **Windows openssl is the one gap** (§6) |
| host-a is the public always-on host | public IP, `sshd` already exposed | the rendezvous lives here; it is where a public route already exists |
| the k8s precedent is real | apiserver = a network-exposed control plane commonly gated by client-cert auth (among modes; often *not* public — private endpoints/bastions/IP allow-lists are common); kubelets **pull** desired state | the *shape* the operator names — network-reachable, cert-gated, pull-based — is a recognized one; "public" is our added cost, not k8s's default |

## 1. The design

**The rendezvous is the transport's ONLY listener.** Not "the fleet's only socket" — host-a
already runs `sshd` — the precise claim is that *the fabric transport* adds exactly one listening
socket and every runner **process binds none**. Long-polling is still runner-initiated outbound, so
the execution invariant holds.

- **The rendezvous** is an HTTPS endpoint on host-a's public IP, `ssl.CERT_REQUIRED`, verifying
  client certs against **our own CA** (openssl-minted). It is the **authoritative cross-machine bus
  / job queue**. An unauthenticated client's TLS handshake fails before any application byte (the
  TCP socket opens; nothing at the application layer is reached).
- **Every other host dials OUTBOUND to it** — the laptop (director), the Windows desktop, and
  host-a's own runner (which dials `localhost`). No tunnels (R-c), no VPN (R-a), no proprietary
  anything (R-b).
- **Runners can now have NO inbound surface at all.** In the tunnel model a runner still served
  GET routes over the tunnel; here a runner is a **pure outbound client** — it dials the rendezvous,
  reads jobs addressed to it, works, and posts results back. **The runner opens no listening socket
  whatsoever.** This is *stronger* than GET-only: a runner with no inbound port cannot be reached or
  scanned — there is no listening surface to attack. Its one remaining attack surface is what it
  parses from the rendezvous's *responses* (a malicious or compromised rendezvous could return hostile
  payloads), which is why a runner independently validates and admits everything it pulls (§1.2);
  that is a narrower surface than a listening socket, not zero.

### 1.1 Identity — THREE mechanisms, not one (the first draft conflated them)

The round was right that "CA validation = admitted-peers allowlist" is false. `CERT_REQUIRED` +
`load_verify_locations` proves only that the client presented a currently-valid cert chaining to
our CA. It does **not** consult an allowlist, and removing a peer from an application registry does
**not** make the handshake fail. So three distinct mechanisms:

1. **TLS-layer:** the handshake proves the cert chains to the operator's CA. An unauthenticated client's
   handshake fails here — the TCP socket opens, but no application byte is ever exchanged.
2. **Application registry (this is `admitted-peers`):** a map from a **stable peer ID** (carried in
   a constrained SAN, so cert *renewal* does not change identity — a fingerprint would, which is
   why a raw fingerprint is a poor permanent id) → accepted SPKI/cert fingerprints + **role**. The
   rendezvous checks this **after** the handshake, before any API access.
3. **Revocation:** either an explicitly-loaded, tested **CRL** so rejection happens *at* the
   handshake, **or** — stated honestly — a revoked peer completes TLS and is rejected by the
   registry check before it can act. Whichever is chosen is stated plainly, not implied to be
   automatic.

**Server identity is a separate requirement the draft evaded.** Client certs identify clients to
host-a; they do **not** identify host-a to clients. So either host-a gets a stable DNS
name and a server cert with that SAN (`check_hostname=True`), or clients **pin the server's SPKI
out of band**. The CA/pin is provisioned by an **authenticated out-of-band** step — never
downloaded on first contact, which would be TOFU and first-contact-interceptable.

This does resolve round-2's tunnel identity hole — the handshake authenticates the actual peer —
but "for free" was wrong: it costs the PKI in §5.

### 1.2 GET-only execution invariant — preserved, and stated at its real width

The rendezvous accepts **writes** (the director appends job events; runners append result events),
so it is not GET-only. But the invariant was never "no writes anywhere" — it was **"no inbound
route can cause execution on a runner."** That holds *more* strongly here:

- **Nothing writes TO a runner.** A runner only ever *reads* jobs from the rendezvous and *writes*
  its own results to the rendezvous. It has no inbound surface, so there is no route to it at all.
- A write to the rendezvous **appends a job event to a queue**; it does not execute anything. A
  runner still **pulls** that event and independently validates + admits it (the signed-record and
  envelope discipline from §16 still applies on top of mTLS). Execution happens only when a runner
  chooses to claim a job it pulled.
- Cancellation still flows by pull: a `job-cancel-requested` event on the rendezvous, seen by the
  runner on its next poll.

So the enforceable sentence is unchanged: **"No inbound route causes execution on a runner;
execution occurs only after a runner pulls, validates, and claims an admitted job."**

### 1.3 Authorization — authentication is NOT authorization (a whole missing layer)

Every cert the CA issues authenticates; without more, every cert could do *everything* — a
compromised runner cert could enqueue jobs, forge another runner's results, cancel work, or read
unrelated results. "Signed-record discipline still applies" was not a design. So the rendezvous
enforces a **role matrix**, keyed by the peer ID from §1.1:

- **director** — submit and cancel jobs; read all results.
- **runner** — read only jobs **assigned to its own identity**; write only claims/results **for
  those jobs**. Cannot enqueue, cannot read another runner's results.
- **observer** — read-only.

**Claim/lease is a state machine with a fencing token, not a list of concepts** (the round's
finding). A claim is an atomic compare-and-set (`unclaimed → claimed-by <runner,attempt>`), granting
a **server-time lease with expiry** and a **monotonically increasing fencing token**; renewal bumps
the lease, not the token. **A result or claim carrying a stale fencing token is rejected** — so if
runner A's lease expires and the job is reassigned to B, A finishing late cannot overwrite B's
result. States: `unclaimed → claimed → running → done|failed|cancelled`, cancellation accepted in
`claimed`/`running`, a poison job quarantined after N failed attempts rather than re-poisoning the
queue. Job **envelopes** carry an authorized signer, target runner, immutable payload hash, job id,
expiry, and a replay nonce — the deterministic-admission envelope from `ARCHITECTURE-RATIFIED`,
now also the authorization unit here. And **claim/lease semantics are required, not optional**:
atomic claim (compare-and-set), a lease with expiry, runner instance ids, crash recovery,
idempotency keys, duplicate-result handling, poison-job quarantine, retry and cancellation state
transitions. An append-only log alone does **not** solve distributed work allocation — the round
was right that this was missing entirely.

## 2. The residual the operator must rule on: this IS a new public port

Stated plainly, no softening: **the rendezvous is a new public listening port on host-a.** The
SSH-tunnel design added no public port; this one does. The residual risks, named honestly:

- **Scannable.** A public HTTPS port is found by anyone scanning the provider's range.
- **Floodable.** It can be hit with connection floods (DoS): every unauthenticated one fails at the
  TLS handshake, but the TCP connect and crypto happen before rejection, so the handshake still
  costs CPU.
- **One TLS bug from compromise.** A vulnerability in the TLS stack (OpenSSL/Python `ssl`) is a
  path in that a loopback-only daemon never has.

**The k8s apiserver precedent, argued honestly:** the apiserver is a network-exposed control plane
gated by client-cert (among other) auth — often deliberately *not* public (private endpoints,
bastions, IP allow-lists are common), and it supports more auth modes than mTLS. So the precedent is
narrower than "the industry runs exactly this on the open internet": what it establishes is that a
network-reachable, client-cert-gated control plane is a *recognized, defensible shape* when the
handshake gates access and the blast radius is bounded — not that a public port is free. Our blast radius is
**NOT simply smaller** — the round rejected that. The rendezvous is the authoritative job supply
chain: a compromise can suppress, reorder, replay, fabricate or selectively serve records; steal
results and metadata; corrupt cursors; deny cancellations; attack the colocated host-a runner;
and with incomplete envelope validation cause execution indirectly by delivering forged jobs. What
bounds it: end-to-end job signatures, replay protection, immutable job ids, expiry/epochs,
runner-side target verification, and **isolating the local runner from the rendezvous process**.
The rendezvous can enqueue a job (which a runner still validates
and admits) and serve a bus whose *values* are `needs:` names — **but that is NOT "no secrets":
job arguments, paths, env names, results, errors, logs, host metadata and timing can be sensitive,
TLS protects only transit, and the rendezvous sees plaintext and persists the log. So the schema
rejects prohibited fields, logs are redacted, result reads are role-restricted, and end-to-end
encryption to the target runner is an explicit decision.** (`needs:` is names,
§0.5). It cannot cause execution directly (§1.2).

**Mitigations that reduce exposure but are NOT auth (do not pretend otherwise):**

- **A firewall allow-list** of the peers' egress IPs — but the laptop roams, so its egress IP is
  not stable; this helps for host-a-local and a fixed office, not a roaming laptop.
- **Port-knocking** — a small obscurity layer that drops the port off casual scans. It is *not*
  authentication and must never be described as such; mTLS is the auth, knocking only thins the
  scan noise.
- **fail2ban / rate limiting** on handshake failures + the OS accept backlog cap — **dampens**, not
  categorically bounds, the handshake CPU cost (a distributed flood still gets through until banned).

**This residual is the operator's call, explicitly.** The design cannot make a public port not-public; it
can only bound the blast radius and gate the handshake. Whether that residual is acceptable is their
ruling, and this document does not pretend to make it for them.

### 2.1 Public-service hardening — required, not optional (the round's finding 4)

A public listener needs the discipline a loopback daemon never did. These are **build
requirements**, not nice-to-haves:

- **Runs unprivileged, sandboxed.** The rendezvous process runs as its own non-login system user,
  **never root**, with no shell. Under systemd it gets `NoNewPrivileges=yes`, `ProtectSystem=strict`,
  `ProtectHome=yes`, `PrivateTmp=yes`, a syscall allow-list (`SystemCallFilter=@system-service`), and
  — the actual confinement — `StateDirectory=fabric-rendezvous` (⇒ `/var/lib/fabric-rendezvous`) with
  `ReadWritePaths=/var/lib/fabric-rendezvous` as the **only** writable real path, plus
  `ProtectKernelTunables=yes`, `ProtectKernelModules=yes`, `ProtectControlGroups=yes`,
  `RestrictAddressFamilies=AF_INET AF_INET6`, `PrivateDevices=yes`. Under these, the normal
  filesystem is read-only except that one state dir and the private, process-local `/tmp`
  (`PrivateTmp=yes`, which gives a private `/tmp` **and** `/var/tmp`, both vanishing on exit);
  kernel/device/API-filesystem surfaces are restricted
  by the directives above rather than assumed absent. This does not make an RCE harmless — it
  confines writes to the state dir and its private tmp and strips privilege escalation, sharply
  bounding the blast radius rather than eliminating it.
- **Bounded before the body is buffered.** Hard caps enforced at accept/parse time: max concurrent
  connections, per-IP connection cap, max header + body bytes, read/idle/total-request timeouts,
  and a bounded worker pool so a slow-loris or a giant body cannot exhaust memory or threads. Parsing
  keeps only bounded per-connection state; a request over any limit is rejected before its full body
  is read into memory, not after.
- **Per-peer quotas.** After the role check (§1.3), each peer id has a request-rate and
  append-rate ceiling, so one compromised runner cert cannot flood the queue or the disk.
- **Disk reserve + backpressure.** The append log has a reserved-free-space floor; below it the
  rendezvous refuses new appends (503) rather than filling the disk and taking down the colocated
  runner. Log rotation/compaction is bounded and monitored.
- **Handshake-flood dampening.** fail2ban on repeated TLS failures + the OS accept backlog cap; the
  handshake itself is the auth, but its CPU cost is **dampened, not categorically bounded** — a
  distributed flood still costs handshake CPU until its sources are banned.

None of these is authentication (mTLS is). For an **authenticated** peer, the per-peer quotas and
body/connection limits do bound what a hostile-or-noisy peer can cost. For an **unauthenticated
flooder**, the handshake CPU is only **dampened, not categorically bounded** (§2) — a distributed
flood still costs handshake CPU until its sources are banned. The distinction is the honest one, not
a uniform "bounded".

## 3. What changes for the conductor's bus — and it gets SIMPLER

This is the part that most changes from the tunnel design, and mostly for the better.

**The queue lives authoritatively on host-a, not on the laptop.** Previously the director's bus
was authoritative on the roaming laptop and federation mirrored runner buses to it. Now:

- **The rendezvous bus on host-a is the authoritative cross-machine log.** The director's local
  bus keeps local/cockpit events; cross-machine job and result events live on the rendezvous.
- **Federation-as-mirror may largely dissolve for this path.** The mirror existed to answer "how
  does the roaming conductor see remote runner events?" — here everyone reads the *same* rendezvous
  log, so there is one authoritative log and no two-way mirror to reconcile. (`federation.py`, just
  wired, becomes the laptop↔rendezvous sync path rather than an N-way mirror — a simplification to
  confirm in the round, not to assume.)

### 3.1 The sleep/conflict story — better than the tunnel

- **A job posted before the laptop sleeps is already on host-a's rendezvous.** host-a's local
  runner pulls and runs it **whether or not the laptop is awake** — the authoritative queue never
  sleeps, because it lives on the always-on host. This is strictly better than the tunnel model,
  where a dropped tunnel meant the queue (on the laptop) became unreachable.
- **Results accumulate on the rendezvous.** When the laptop wakes, it dials outbound, mTLS, and
  pulls everything past its cursor. No mirror to re-establish, no tunnel to heal.
- **Conflict:** the log is append-only with distinct writers (director appends requests, runners
  append results), so there is no write-write conflict on a record. The sync question is the
  director's read cursor catching up on wake — **and the cursor is the durable, server-assigned
  monotonic record id, NOT a byte offset** (a byte offset breaks under rotation/compaction/partial
  writes, §3.1).
- **The boundary must be ABSOLUTE, or it is split-brain (the round's finding).** host-a is the
  **sole** authority for cross-machine jobs/results; the laptop store is a **cache + transactional
  outbox**, never a second authority. A job is "submitted" **only after a durable remote commit is
  acknowledged**; one written locally but not synced before sleep is **visibly pending, not globally
  accepted**. The server assigns **monotonic record ids from transactional storage** — a byte offset
  alone is not the cursor (rotation/compaction/partial-write invalidate it). `(origin, origin_offset)`
  dedups identities; it does not resolve conflicting claims/cancellations/retries — that is §1.3's
  claim/lease machinery.
- **Integrity is a hash chain, and its guarantee is scoped honestly.** Signatures prove *authorship*
  of a record; they do **not** prove the log is *complete* — a compromised or rolled-back rendezvous
  could drop the tail, or fork the history, and every surviving record would still verify. So each
  record commits to the prior record's hash (`prev_hash`), making the log a hash chain, and the
  director persists, in its **own fsync'd local store**, the highest `(epoch, record_id, head_hash)`
  it has ever accepted. It **refuses** any server head whose epoch is lower, whose record_id
  regresses, or whose chain does not extend the persisted `head_hash` → `federation-reset` (alarm,
  halt). "Non-rollbackable" is meant precisely: **with respect to the rendezvous**, which is the
  threat — the rendezvous cannot make the director accept a head behind or forked from what it
  witnessed. (The director's own local watermark is protected by the laptop's disk, not this
  mechanism; that is a separate, local failure.)
  - **What this catches:** any divergence *below or forking from a head the director has already
    witnessed* — rollback, truncation of witnessed records, and rollback-then-id-reuse (the reused id
    cannot reproduce the persisted `head_hash`).
  - **What it does NOT catch by the chain alone, stated plainly:** an **unwitnessed tail
    truncation** — records appended and acknowledged to *other* peers while the director slept, then
    dropped before the director ever sees them — and a **selective fork served only to other peers**.
    The director cannot detect what it never witnessed. Closing this is why **off-host signed
    checkpoints are MANDATORY, not optional**: each peer periodically publishes its highest
    `(epoch, record_id, head_hash)` to a small append-only checkpoint store the peers cross-read, so
    a truncation or fork that any peer witnessed is caught by the others on their next sync. The
    residual — a truncation of records *no* peer had yet witnessed — is bounded by the checkpoint
    interval and is the same class as the accepted RPO below.
  - **Fencing tokens are `(epoch, counter)`, and the epoch is discoverable-by-construction.** The
    counter is the rendezvous's per-job monotonic claim counter; the epoch is a rendezvous-wide
    generation number. Ordering is lexicographic on `(epoch, counter)`, so a token from an older
    epoch always loses to a newer one. The key rule that makes restore enforceable: **an epoch is
    published to the off-host checkpoint store BEFORE any token bearing it is issued**
    (publish-before-issue). A runner therefore can never hold an epoch that is not already durably
    recorded off-host — so the "global maximum" is not something we hope to discover by polling
    possibly-unreachable runners; it is **readable from the checkpoint store**. On restore the rebuilt
    rendezvous takes an epoch **strictly greater than that recorded maximum** and durably commits it
    (again publish-before-issue) before serving, so no reissued `(epoch, counter)` can collide with
    one a runner still holds, even a runner that was offline throughout. **There is at most one
    rendezvous authority at a time** — a restore is a *rebuild that fences off the old authority*
    (the old host-a is provably decommissioned before the new one serves), never a concurrent
    failover — and epoch allocation is a **linearizable compare-and-swap on the checkpoint store**
    (bump only if the store still shows the value we read), not a read-then-write. So two authorities
    cannot both mint `max+1`: either they are never concurrent (the fencing rule), or the CAS makes
    the second allocation fail.
- The roaming laptop needs **no inbound reachability at all** — the point — but that is available to
  any authoritative-queue design (SSH included), **not** unique to this one.

## 4. Is this genuinely better than the alternatives? (the honest comparison)

| | tailnet (r1) | SSH tunnel (r2) | mTLS rendezvous (r3) |
|---|---|---|---|
| R-a no standing VPN | **fails** | ok | ok |
| R-b no proprietary | **fails** (Tailscale) | ok | ok |
| R-c no SSH tunnel | ok | **fails** | ok |
| new public port / internet-facing stack | no | no | **yes — the core cost** |
| identity survives the carrier | n/a | **no** (the r2 hole) | **yes** (mTLS handshake) |
| runner inbound surface | GET-only | GET-only over tunnel | **none** (process binds no socket) |
| sleep story | n/a | tunnel drops, queue unreachable | queue always up on host-a |
| supervision burden | daemon | supervised tunnel per host | outbound pollers **still need supervision** (launchd/systemd) |

**Assessment: this is the best fit for the operator's three constraints.** Its costs over the alternatives
are several, not one: a new public port **and** the full PKI surface — CA custody, enrollment,
revocation, the app registry, server authentication, and DoS handling (§5) — none of which the
loopback/tunnel posture needed. Of those, the **public port** is the one the operator explicitly reserved
for their own ruling (§2); the PKI/ops costs are real work the design takes on, stated plainly, not
folded into "one cost". It is not a compromise on
R-a/R-b/R-c (it satisfies all three cleanly); it trades a loopback-only posture for a public,
mTLS-gated posture — the same *shape* as a cert-gated control plane, with "public" as our added
cost, not a property k8s makes free. The identity
story is *better* than the tunnel's, the runner-has-no-inbound-surface story is *stronger* than
GET-only, and the sleep story is *simpler*. If the round finds it genuinely worse, the reason will
be the public port, and that reason is the operator's to weigh.

## 5. Costs, named

1. **A new public port on host-a** — §2, the operator's ruling.
2. **Windows cert enrollment — the key must NOT leave Windows.** The draft's "mint elsewhere and
   copy" contradicts "keys never leave their box" and leaks the key into shell history/temp/backups.
   Corrected: **generate the key on Windows** (`certreq`, or a vetted OpenSSL build), export only a
   **CSR**, sign it with the CA on the Mac, import the returned cert. Only a CSR and a signed cert
   cross the wire.
3. **CA lifecycle** — a CA is a thing to protect, rotate, and revoke against. Long-lived
   self-signed CA + per-node certs; CRL or allow-list for revocation. This is real operational
   surface the tunnel model did not have.
4. **TLS version/cipher discipline** — `ssl` defaults are sane but must be pinned (TLS 1.3, cert
   verification on. **Server-auth is explicit, not vague:** DNS mode uses CA validation +
   `check_hostname=True` against host-a's DNS SAN; pin mode verifies the provisioned SPKI before
   any HTTP byte is sent. The client peer-id SAN check (§1.1) is a separate application-layer step.
   Server and client certs carry distinct EKUs (`serverAuth` vs `clientAuth`).

## 5.5 Threat & operations model — the failure cases named (the round's finding 12)

The draft named the happy path and hand-waved the rest. Each row below is a failure the design must
have an answer for; "no answer yet" is stated as such, not omitted.

| threat / event | what happens | the answer |
|---|---|---|
| **CA private key compromise** | attacker mints chain-valid certs | **bounded by the independent app registry (§1.1), not an instant takeover:** a forged cert passes the TLS handshake, but the registry pins accepted SPKI/fingerprints per peer id, so a forged cert for an existing peer id is rejected at the registry check, and a brand-new peer id is rejected as unknown. Full takeover needs CA compromise **plus** a registry write — two independent stores. CA key kept **offline**, air-gapped, password-protected, used only to sign CSRs; never on host-a; registry edited only by an authenticated out-of-band step. Compromise ⇒ new CA, re-enroll every peer, revoke old (a rebuild, treated as such). Optional intermediate CA so the root stays fully offline. |
| **A peer's client key compromise** (stolen laptop/desktop) | attacker acts as that role until noticed | revoke that cert (CRL + registry removal, §1.1); short cert lifetimes bound the window; per-role authz (§1.3) bounds what one stolen runner cert can do; results are role-read-restricted so a runner cert cannot read others' results. |
| **Stolen/seized host** | disk holds a client key + local state; **what is lost depends on which host** | full-disk encryption on all three hosts; on loss, revoke that peer immediately. **Laptop/desktop stolen:** the authoritative queue lives on host-a and is not lost (the local cache is not authoritative, §3.1); pending outbox + local-only cockpit data on that host can be lost at that host's own backup RPO. **host-a stolen/seized:** host-a *is* the authoritative store, so its **post-backup authoritative tail is lost at the RPO (= backup interval)** — identical to the backup/restore row, recovered by the same reconciliation (outbox replay + logged lost results). No host loss is "nothing lost"; each is bounded to a stated RPO. |
| **Rendezvous compromise — process vs host, distinguished** | §2 blast radius: suppress/reorder/replay/fabricate records, read plaintext bus, attack colocated runner | **A confined rendezvous-*process* RCE** (the §2.1 sandbox case) is held to the state dir + its private tmp, cannot escalate, and the colocated runner is a separate user/sandbox — so it does **not** get host root. **A host-level compromise** (root on host-a) is strictly worse and the sandbox does **not** contain it: it reads the on-disk bus **plaintext directly** (role-restricted reads gate a malicious *peer* over the API, not an attacker who owns the disk), **and it owns the colocated host-a runner** — its key, its process, its execution. So for the host-a-local runner, host root **can** run code and forge that runner's signed results: **co-locating a runner on the rendezvous host means that runner falls with the host, and this is a named cost of co-location** (mitigated only by not co-locating, or treating the host-a runner as compromised-with-the-host). What host root **cannot** do is forge **other** runners' signatures — their keys never touch host-a — so end-to-end job **signatures** + replay nonces + immutable job ids still mean a forged job **cannot cause execution on any non-colocated runner** (§1.2), and the hash-chain/checkpoints (§3.1) make tamper/rollback detectable. Net: host root on host-a = DoS + plaintext/metadata read + full compromise of the *colocated* runner; the rest of the fleet is protected by signatures it cannot forge. |
| **Bus/DB rollback, truncation, or fork on host-a** | attacker rewinds/truncates the log, or forks history, to replay/suppress — and per-record signatures alone would NOT catch it (every surviving record still verifies) | the log is a **hash chain** (§3.1): each record commits to `prev_hash`. The director persists an `(epoch, record_id, head_hash)` high-watermark that is **non-rollbackable with respect to the rendezvous** (the rendezvous cannot make it accept a lower/forked head) and refuses any server head that regresses the epoch/id or fails to extend the persisted chain → `federation-reset` (alarm + halt). **Scope, stated honestly (§3.1):** this categorically catches only divergence *below or forking from a head the director has witnessed*; an unwitnessed tail truncation and a fork served only to other peers are **not** caught by the chain alone — the **mandatory** cross-read off-host signed checkpoints close the witnessed-by-*some*-peer cases, and the residual (truncation no peer witnessed) is bounded by the checkpoint interval. The checkpoint store is assumed **append-only and non-equivocating** (itself hash-chained; a single equivocating store is the residual trust root, reduced by publishing to more than one). |
| **Clock skew across hosts** | lease expiry (§1.3) and cert validity misjudged | leases use **server time only** (one clock, the rendezvous's); the fencing token — not wall-clock — is the correctness mechanism, so skew degrades liveness (early/late reassignment) not safety. Hosts run NTP; cert `notBefore` gets a small backdate for enrollment skew. |
| **Cert expiry while the laptop sleeps for days** | it wakes with an expired client cert, handshake fails | renew well before expiry (cert lifetime ≫ expected sleep); on handshake auth-failure the daemon surfaces a clear "cert expired, re-enroll" state instead of a crash loop; enrollment is the documented recovery. |
| **Routine rotation** | certs and the CA need periodic renewal | overlapping validity windows so a new cert is trusted before the old expires; rotation is a documented runbook step, not an outage; the registry accepts both old and new fingerprints during the overlap. |
| **Backup / restore** (and the honest case: **a restore that trails client cursors**) | host-a is rebuilt from a backup taken before its last acknowledged records → the restored head is *behind* what the director already persisted | same signal as a rollback, treated as one, never silently accepted: the restored head fails to reach the persisted `head_hash` → `federation-reset` → **reconciliation, not auto-resume**. Reconciliation is explicit and covers acknowledged work, not just in-flight: the director retains **every job envelope it authored** in a local recovery buffer and drops one **only after a backup provably containing it has been verified restorable** (an envelope is GC'd on confirmed backup inclusion, *not* on a nominal time window — cadence alone does not guarantee recoverability), then replays any that the restored log is missing, under **fresh ids but the same idempotency key** (below). Results the director already pulled are retained locally; results that existed only on host-a between backup and loss are **gone — the stated RPO (= backup interval)**, logged as work to re-run, never masked. On restore the epoch is set **strictly greater than the maximum epoch recorded in the off-host checkpoint store** — which, by publish-before-issue (§3.1), is ≥ any epoch any runner can be holding, reachable or not — and **durably committed (published) before the rendezvous resumes serving**, so no reissued `(epoch, counter)` collides with a live one. |
| **Duplicate side effects from re-running a lost-result job** | a job whose result was lost in the RPO window is re-run and repeats an external effect (a write, a post, a spend) | the RPO covers *data* loss but not *effect* idempotency, so effects are handled separately: every job carries a **durable idempotency key** stable across re-issue; a re-run presents the same key so an idempotent effect de-dups. Where an effect is **not** idempotent, the re-run is surfaced as a **decision, not performed silently** — the director marks the job `needs-rerun-review` rather than auto-dispatching it. Non-idempotent external effects are a known, named residual, not one the transport pretends to make safe. |
| **Incident response** | something is wrong and the operator must act | one documented kill: **stop the rendezvous** (no rendezvous ⇒ no cross-machine dispatch, runners idle safely with no inbound surface). Then revoke suspect certs, inspect the signed log, re-enroll. The runbook lives beside the install docs. |

**Honest gaps this model does not close:** metadata exposure to a compromised rendezvous (mitigated,
not eliminated, short of end-to-end encryption to the target runner — an explicit later decision);
DoS of the public port (bounded by §2.1, not prevented); an **unwitnessed tail truncation** of
records no peer had yet seen (bounded by the mandatory checkpoint interval, §3.1, not eliminated);
and **non-idempotent external side effects** on a lost-result re-run (surfaced for review, not made
automatically safe). Each is named where it lives; none is smoothed over.

## 6. What this asks of the operator

1. **The public-port ruling (§2)** — the one genuinely theirs. mTLS-gated public rendezvous on
   host-a, or not.
2. Confirm the queue-authority shift to host-a (§3) and that the roaming laptop needs no inbound
   reachability.
3. Note the Windows enrollment (§5.2): the key is **generated on Windows**; only a CSR and the
   signed cert cross the wire — the key never leaves the box.
