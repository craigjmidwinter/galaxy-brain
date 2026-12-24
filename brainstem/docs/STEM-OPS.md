# stem-ops: the panel-ops broker (built, OFF)

`stem-opsd` holds the panel-op tokens, and `stem-ops submit` is the only way in.
An agent hands the door an envelope. The broker checks who may do what, stamps
the caller label, and forwards the envelope to the panel's guard with **that
caller's own** token. No agent can read any token.

**The spec is** `SPEC-2026-10-21-stem-ops-broker.md` (kept outside this repository),
**sha256 `6b28135e6e0857acffa35eacc3ef4a967d4e77c0aa28d5554083f4748db9cced`**. That
version carries:

- section 11 (the one-way spool, and fail-closed start);
- section 12 (the reviewer's rulings on build aac0073, S1-S6, and the drain filter);
- the section 12 amendments: one token per (panel, CALLER, family), and the
  reconcile identity.

The earlier review copies were `9f2960fb…` (section 12) and `ad23cec3…` (the
per-caller amendment). The review is
`REVIEW-2026-10-21-stem-ops-broker-aac0073.txt`.

**The contract is** panel-ops from overview commit **b2482ee**
(SDK **0.1.6**, tag `panel-ops-sdk-0.1.6`), vendored in
`vendor/panel-ops-b2482ee/` (see below). The contract prose, `contract/PANEL-OPS.md`, is not vendored;
its "Broker conventions" section, upstream, holds the panel owner's rulings on this build.

**Everything here is OFF.** There is no user, unit, key line or token yet.
`stem-ops submit` exits 3 because there is no socket, and `stem-ops
check-install` exits 7 (`not-installed`). The selftests use temporary
directories and a fake panel bound to 127.0.0.1.

## What is built

| File | What it is |
| --- | --- |
| `bin/stem-opsd` | The broker daemon (a unix socket server). Its `--selftest` covers spec tests 1-11, S2-S6, P1-P3, per-caller tokens and the reconcile budget. |
| `bin/stem-ops` | `submit CALLER`, `ingest`, `reconcile`, `rotate PANEL CALLER FAMILY`, `check-install`. Its `--selftest` covers the door grammar, the client, the two-process spool race, door key lines, rotate, the ingester and the pager. |
| `bin/_stem_ops.py` | Shared logic. |
| `bin/_stem_opscheck.py` | A Python port of the contract checks: `opsCheck` with `paramsSchemas`, `validate`, `patternProblem`, the secret scan and `hasBadChar`, plus a **JS-to-Python regex translator** for the portable subset. |
| `vendor/panel-ops-b2482ee/` | The vendored contract. `VENDORED.txt` gives its provenance. |
| `docs/stem-ops/*.template` | The broker unit, the reconcile timer, the operator-side ingest timer, and the sshd `Match` block with the key-line form. Text only. |

## The vendored contract

Commit ids in this section (b2482ee, 0eef4ac and the earlier copies) belong to the panel's own
repository, not to this one.

`vendor/panel-ops-b2482ee/` holds 90 files at their upstream paths. In 18 test vectors one example client name is
replaced by `demo-frontend` (`VENDORED.txt`); every other file is byte-identical to the
same path in the panel owner's review package for b2482ee (its tarball and `SHA256SUMS` are recorded in
`VENDORED.txt`). The copy holds:

- the 8 schemas the broker validates with (`ops-*`, `panel-agent-*`, `priority`); since SDK 0.1.5
  their `$id` and `$ref` are URNs, `urn:panel-ops:contract:1:<name>`, naming `<name>.schema.json`
  (`_stem_opscheck.schema_file`, the port of `server/jsonschema.js` `schemaFile`);
- the reference JS the port mirrors: `server/panel-ops.js` and its imports `jsonschema.js`,
  `secretscan.js` and `secret-help.js`;
- `test/fixtures/ops/`: `index.json` and 77 vectors.

Not vendored since b2482ee: `contract/PANEL-OPS.md` and `sdk/`. The earlier copies (0eef4ac, 4b7f25d,
7355341, ab2c9d5, a403649, a8fcaa8) were replaced entirely.

**The pin.** `VENDOR_SUMS_SHA256` in `bin/_stem_opscheck.py` is `cab82efc…`.
It pins the vendored `SHA256SUMS`, and that file pins every file. The broker
refuses to start on any mismatch.

**No tolerances remain.** SDK 0.1.3 closed contract findings 2-4 in the
vendored rules, and the port follows them:

- **F2:** `opsCheck(kind, doc, {paramsSchemas})` exempts only strings under a
  BOUNDED `x-encoding: base64` node of the capability's resolved params schema,
  and checks each against that node (alphabet, padding, `maxLength`). The
  broker passes the inline schema from the served manifest, which from SDK
  0.1.4 always carries it.

**A served params FILE NAME is refused by name (0.1.4).** The 0.1.4 manifest
schema narrows `params` to an inline object under the same id
`ops-manifest/1`, so a 0.1.3 guard that serves a file name no longer
conforms. Rather than let that read as a generic schema error or an unknown
capability, the broker logs `manifest P/F: capability C refused,
params_file_name: …` (quoting the name only if it has the
`<name>.schema.json` shape), and a call to that capability exits **3** with
reason `params_file_name`, nothing sent. The fix is on the panel: upgrade
its guard to 0.1.4.
- **F3:** `patternProblem`'s allow-list scanner is ported exactly.
- **F4:** the multiline allowance compares path segments, not the printed path.

## Regex parity (P1-P3 of the 0.1.3 review)

A schema `pattern` is a JS regex compiled without flags and tested unanchored
(`new RegExp(p).test(v)`). Python's `re` reads some constructs inside the
portable subset differently, so `translate_js_pattern` translates the pattern
token by token. It never substitutes text, and the same translation applies
inside a character class.

| | JS | Python as written | Translation |
| --- | --- | --- | --- |
| P1 `$` | end of input only | also before a final `\n` | `\Z` |
| P2 `\d` `\w` `\s` `\D` `\W` `\S` | ASCII digits/word; JS whitespace, which includes U+FEFF, U+00A0, U+1680, U+2000-200A, U+2028/2029, U+202F, U+205F and U+3000, and excludes U+0085 | Unicode-aware | explicit JS sets. A negated set inside a class becomes an alternation |
| P2 `\b` `\B` | boundaries over ASCII `\w` | Unicode `\w` | explicit ASCII lookaround boundaries. In a class, `\b` is backspace |
| P3 `.` | excludes `\n`, `\r`, U+2028 and U+2029 | excludes `\n` only | `[^\n\r  ]` |

JS also refuses some constructs that Python would accept: a quantified `^`,
`$`, `\b` or `\B`, and a quantifier on a quantifier (Python 3.11+ reads `a*+`
as possessive). The translator refuses them too, so `patternProblem` agrees.

`stem-opsd --selftest` pins **36 match vectors** (P1 4, P2 25, P3 7) and **16
`patternProblem` verdicts** against answers recorded from Node 20, so the suite
needs no Node. Read without the translation, Python gets 25 of the 36 wrong (P1
3, P2 18, P3 4). Disabling any one part of the translation fails the selftest.

**Parity runs (by hand, against the vendored JS under Node 20):**

| Run | Vectors and documents | Patterns (portable, x8 strings) | `paramsSchemas` requests | Strings | Differences |
| --- | --- | --- | --- | --- | --- |
| 1 | 4075 (75 vectors + 4000 mutations) | 3000 (656) | 600 | 3057 | 9 |
| 2 | 4075 | 20000 (4524) | 600 | 3057 | 8 |
| 3 | 4075 | 5000 (1113) | 600 | 3057 | 11 |

Every remaining difference is a single string containing a code point that
Node's ICU assigns but Python 3.12's Unicode 15.0 does not (`Cn`). The port is
the stricter side for all of them. There were no differences in finding paths,
in pattern verdicts or in match results.

## Paths (production defaults, spec section 1)

| Path | Owner, mode | Holds |
| --- | --- | --- |
| `/usr/local/lib/stem-ops/` | root, 0755 / 0644, everything beneath it | `stem-opsd`, **`stem-ops` (the door client)**, `_stem_ops.py`, `_stem_opscheck.py`, `_stem_json.py`, `_stem_flock.py`, `vendor/panel-ops-b2482ee/` |
| `/etc/stem-ops/` | root, 0755 / 0644, walked recursively | `callers.json`, `panels.json`, any panel `ca_file` (e.g. `ca/pac.pem`), `disabled`, `door_authorized_keys`, `reconcile.json` (optional) |
| `/etc/credstore.encrypted/<panel>.<caller>.<family>` | root | one encrypted token per (panel, caller, family) |
| `/var/lib/stem-ops/` | stemops, **0700** | `audit.jsonl` and its rotated `audit.jsonl.<ns>` (0600): the audit and door log (D8) |
| `/var/lib/stem-ops-spool/` | stemops, **0755** | `bus-spool.jsonl`, `.1` and `bus-spool.lock` (0644) (spec 11A) |
| `/run/stem-ops/submit.sock` | stemops:stemops-door, 0660 | the socket; the operator's account cannot connect |

**No trusted path, expected uid or trust root comes from the environment.**
They are built in code: `OpsPaths`, `Expect`, and a `trust_root` that only
selftests pass. The broker reads one environment variable, and only in
`main()`: `$CREDENTIALS_DIRECTORY`, which systemd sets. The door reads one:
`SSH_ORIGINAL_COMMAND`, which is the caller's own words, parsed strictly. A
`SO_PEERCRED` uid other than `stemops-door` gets exit 5 before a byte is read.

## The door (S2, S5)

Every caller, on another machine or on the broker host, has its own key line in the
root-owned `/etc/stem-ops/door_authorized_keys`, in this form:

```
restrict,from="<named addresses>",command="/usr/bin/python3 -I /usr/local/lib/stem-ops/stem-ops submit <caller>" ssh-ed25519 AAAA... ops:<caller>
```

**S5.** The command is exactly that. The client lives in the D6-checked code
directory and runs under `python3 -I`, never as an `env python3` script on PATH.
`install_problems` (and so `check-install`, and the broker's startup) refuses a
line that:

- runs any other command;
- lacks `restrict` or a non-empty `from=`;
- adds any option other than `restrict`, `from=`, `command=` and the harmless
  `no-*` ones. After `restrict`, `pty` or `permitopen` would switch a
  restriction back on.

A finding names a line number, never key material. The sshd `Match` block adds
`AuthenticationMethods publickey` and `DisableForwarding yes` (N2).

**S2 (door K2).** The caller runs exactly one of these. The client parses
`SSH_ORIGINAL_COMMAND` with the M1 capability pattern:

| Command | stdin |
| --- | --- |
| `submit <capability>` | an `ops-request/1` for that capability |
| `submit agent.message` | a `panel-agent-message/1` |
| `submit lookup` | an `ops-lookup/1` (`lookup` is reserved: a panel capability literally named `lookup` cannot be submitted) |

How the door handles a command:

- Anything else (an extra word, `a..b`, a trailing newline, a shell
  metacharacter) is exit 2 before stdin is read.
- The capability travels in the header line, so the broker knows the cap
  **before** reading the body. It reads at most that capability's cap plus one
  byte; the cap is the largest that capability has on any panel this caller
  may use.
- A body whose capability differs from the header is exit 2
  (`capability_mismatch`) and is never forwarded.
- A header capability the caller may not use is exit 5, decided before the
  body is read.
- `ops.audit` is refused at the door even if a registry somehow listed it.
- The broker's own label `stem-ops` is refused by both the client and the
  registry.

## Exit codes

| Code | `submit` |
| --- | --- |
| 0 | A result was written to stdout, with any status. |
| 2 | Malformed, too large, the read deadline passed, a header/body mismatch, or a bad door command. Nothing was forwarded. |
| 3 | Unavailable. If the connect failed: "nothing sent". If the reply was lost: "retry with the SAME request_id; it may or may not have been sent" (N1). Also `no_credential` (no token for this panel, caller and family), `panel_unreachable`, `manifest_unavailable` and `params_file_name` (the panel serves a 0.1.3 params file name; upgrade its guard), all with nothing sent. |
| 4 | The door's own limits: `door_rate_limited` (D7); **`broker_busy`** (already `MAX_HANDLES` connections, S3); **`caller_busy`** (this caller already holds its `PER_CALLER` connection, S3). |
| 5 | The caller, peer, panel or capability is not allowed. |

`stem-ops check-install` gives 0 when the install is sound, 1 when it has
problems, and 7 when it is not installed (OFF). `stem-ops reconcile` exits 1 if
any panel is UNRECONCILABLE or INCOMPLETE.

## The flow, as built

1. **Door checks, all BEFORE the body is buffered.** These are, in order:
   - the peer uid;
   - a free handle slot (`MAX_HANDLES` = 4, refused at once otherwise);
   - the header (caller and capability);
   - the caller's registry row;
   - the header capability, allowed for this caller;
   - a free per-caller slot (`PER_CALLER` = 1);
   - the door rate limit.

   **Then the read.** It takes at most the capability's cap: the manifest's
   `max_bytes`, else `callers.json`'s `stdin_cap`, else 64 KiB. The cap is
   never over **16 MiB**, the contract bound (S1). The header and body must
   arrive within **`READ_TIMEOUT` = 20 s**. Sixteen MiB crosses an ordinary wired LAN,
   or loopback for callers on the broker host, in under 2 s. Twenty seconds still admits a
   sender at about 0.8 MiB/s, and a stalled connection gives its slot back in a
   third of the old 60 s.
2. **Validate** with the vendored `opsCheck`. Duplicate keys are refused, and
   the K3 exemption applies.
3. **Check** that the body matches the header capability, and authorize the
   (caller, panel, capability).
4. **Label (A3').** The label is also implied by the token, because the panel
   reads the actor from the token row.
5. **Kill switch.** It is read on every request and fails closed.
6. **Manifest.** The broker reads it with this caller's token. An entry that
   fails `usableOps` is dropped, so A5' and excluded words stay out.
7. **Forward** with **this caller's (panel, family) token**. A request goes to
   `POST /api/ops/call` with `ops-capability`, and a message to
   `POST /api/ops/agent/messages`. Only HTTPS is used, or HTTP to loopback,
   with no redirects and a 30 s deadline.
8. **Reply.** The result is passed through when it passes
   `opsCheck('ops-result')`. A gate 404 becomes `refused/unauthorized_scope`.
   A timeout, a redirect or a bad reply becomes `unknown`.

**Memory (S3).** The worst case is `MAX_HANDLES` x (a 16 MiB body plus a parsed
copy), about 4 x 50 MiB on a 3.8 GiB host. Lookups no longer rescan the audit.
An in-memory index (caller, panel, request_id) -> capability is updated on
every append and rebuilt at startup from the kept audit files. The rebuild is
bounded at 128 MiB and 100,000 entries, evicting the oldest. The selftest
proves under an audit hook that a lookup does not read the audit file.

**Lookups.** The broker finds the capability for this caller's own id in the
index, then asks the panel with **this caller's** token. Another caller's id is
`not_seen` without contacting the panel. The panel would answer the same,
since its store is scoped by the token row's actor.

## One token per (panel, CALLER, family) (spec section 12 amendment)

The panel takes the actor label and the request_id scope from the token row. A
shared token would put every caller in one id namespace (`id_reuse` between
strangers) and make the panel's audit show one actor. So:

- The credential is named `<panel>.<caller>.<family>`. The family is the
  capability prefix before the first `.`.
- `stem-ops rotate <panel> <caller> <family>` mints one. It prints only the
  sha256, which goes into the panel's token row for that actor.
- The broker presents only the token of the caller named in the forced
  command's argv.
- A missing (panel, caller, family) token is **exit 3 `no_credential`**, with
  nothing sent. This is the same path as before.

The selftest sends the SAME `request_id` from two callers. They become two
writes by two actors, neither gets `id_reuse`, and each lookup returns only
that caller's own result. With one shared token the test fails.

**Rotation order (N4):** add the new hash to the panel's token row, deploy the
panel, run `stem-ops rotate` (which restarts the broker), then remove the old
hash. That order leaves no window in which neither token works. Every rotation
is a mint (spec section 9, line 3), and each new credential needs its
`LoadCredentialEncrypted=` line in the unit.

## Bus: a one-way spool (spec 11A) and the drain filter

The broker appends section 5 events to `/var/lib/stem-ops-spool/bus-spool.jsonl`,
rotating it to `.1` at 8 MiB.

**S4.** The stat, the rotate and the append happen under `fcntl.flock` on
`bus-spool.lock` in the spool directory. The broker and `stem-ops reconcile`
(separate processes) both take that lock, so concurrent rotations can no longer
drop a `.1` the ingester has not read. The selftest runs two processes that
rotate at the same moment and checks that no line is lost; without the lock
the same test fails.

`stem-ops ingest` (run as the operator) copies spool lines onto the bus. It is bounded,
poison-proof, admits only exact pinned key sets, and its cursor survives
rotation.

**The Conductor's drain** (spec section 12): `_stem.event_noise` classifies
`ops-requested` and `ops-result` from source `stem-ops` as `ops-traffic`, which
does not wake the Conductor. `ops-mismatch` and `panel-agent-reply` still wake
it. `AGENTS.md` and `charters/director.md` list it among the eleven non-waking kinds, and
`schema/events.md` documents all four.

## Audit (spec section 4; N3)

There is one row per invocation, with exactly
`{ts, caller, panel, capability, request_id, dry_run, exit, status, reason, bytes_in, body_sha256, ids, latency_ms}`.
The audit is rotated at 32 MiB to `audit.jsonl.<nanoseconds>`. That name only
grows, so it orders the files and is never reused. A rotated file is deleted
only once its last write is older than **48 h**, so the last 48 h are always
whole. Reconcile and the index rebuild read every kept file.

## Reconcile (spec section 6 and section 12, the reconcile identity)

**Identity.** Reconcile has no door caller. It uses the broker's own label
`stem-ops`, with one credential per panel, `<panel>.stem-ops.ops`, whose
token row lists ONLY `ops.audit`. One row per panel is enough, because
`ops.audit` returns ALL of the panel's rows whatever the token (SDK 0.1.2 and 0.1.3,
`store.audit.range(…, after_seq)`, no actor filter). Because of that, no door
caller may list `ops.audit`. `callers.json` is refused at load if one does, a
SIGHUP keeps the previous registry, and the door refuses it anyway.

**Paging.** Reconcile pages only by `after_seq`:
`GET /api/ops/audit?since=<now-24h>&after_seq=<highest seq>&limit=5000`. The
page size is the contract's `OPS_AUDIT_MAX_ROWS` (5000, from `panel-ops.js`
and the SDK's `AUDIT_MAX_ROWS`). It stops at the first short page. The 24 h
window is also applied locally as a filter on `at`.

**The rate budget.** The guard limits `ops.audit` per hour across all tokens:
`countSince(ops.audit, last hour) >= perHour`, with a default `perHour` of 100
(SDK `index.js` `DEFAULTS`). Reconcile runs once an hour, so pages per run x 1
run per hour must stay under the panel's `perHour`. The default page budget is
**10 pages per panel per run** (50,000 rows; 10 of 100). It can be set in
`/etc/stem-ops/reconcile.json` (`{"schema":"stem-ops-reconcile/1","page_budget":N}`)
up to a ceiling of **50**. **A panel configured with a lower `perHour` for
`ops.audit` needs a budget below it.**

**When reconcile cannot finish a panel:**

| Outcome | What reconcile does |
| --- | --- |
| INCOMPLETE | The budget is spent before the last page. What was read is a prefix by `seq`, so only claims a prefix supports are made: `panel-row-broker-missing` (the row exists), and `status-disagree` where the panel's status as read is definite. **`broker-ok-panel-missing` is suppressed for that panel**, because the row may be in the unread remainder. |
| UNRECONCILABLE, compared with nothing | A `rate_limited` answer: stop that panel, no retry within the run. |
| UNRECONCILABLE, compared with nothing | An unreadable answer, one that fails `opsCheck` (including rows without `seq`), or a `seq` that does not strictly increase across pages. |

Both outcomes go to stderr with exit 1. Neither is a bus event, since the spec
defines only `ops-mismatch`. The other panels are still reconciled.

**What is compared.** For each `request_id`, each side counts its first
definite status. `id_reuse` refusals are skipped. A broker `unknown` disagrees
with nothing. These panel rows are never keyed by `request_id`:

- gate rows (`request_id` null), coalesced per minute with `suppressed`
  (counted in the output);
- `unparsed-…` placeholder ids;
- the `ops.audit` reads themselves.

## The install guard (D6, 11B, S5, S6)

`install_problems(paths, expect, code_files, trust_root)` reports a problem
when:

- anything under the code directory (client, broker, port, vendored contract)
  or under `/etc/stem-ops` (walked recursively) is not root-owned, or is
  group- or other-writable;
- the broker is running from outside the code directory;
- the audit directory is not exactly 0700 stemops, or the spool directory is
  not exactly 0755 stemops;
- an audit file, a spool file or the lock file is writable by anyone but
  stemops;
- an ancestor is not root-owned or is writable by others;
- there is a symlink anywhere in that set;
- (S5) a door key line is not the exact form above;
- (S6) `panels.json` fails to load or names a `ca_file` that is missing.

**S6:** `load_panels` refuses a `ca_file` that is not an absolute, normalised
path under `/etc/stem-ops`, so the recursive walk covers it. An operator-writable
CA would let an agent mint a certificate for the panel host and receive the
bearer token.

`stem-opsd` refuses to start on any problem, on a vendored hash mismatch, on a
missing `stemops-door` user, or on a missing credentials directory.

**Portability.** The selftests pass a `trust_root`: a fresh 0700 `mkdtemp`
that each run makes, above which the ancestor walk stops. Sockets go in a short
`mkdtemp(dir="/tmp")`. Production passes no trust root and walks every
ancestor to `/`. The selftests have been run from a `git archive` extracted
under a deep, group-writable directory, and both pass there.

## The operator's lines, spec section 9: NOT DONE

1. **NOT DONE.** Create the `stemops` and `stemops-door` users, the
   `stemops-door` group and the directories above, and run
   `stem-opsd.service` on the broker host.
2. **NOT DONE.** Each door key line, per caller, with its named `from=`
   addresses (D4).
3. **NOT DONE.** Each token mint. That is one per (panel, caller, family), plus
   one `<panel>.stem-ops.ops` per panel for reconcile, and its placement in the
   panel's token rows and the broker's credentials. One yes line can cover the
   set, naming the callers.
4. **NOT DECIDED, and a prerequisite to 1-3.** The operator account's privileges on the broker
   host. While that account has passwordless sudo, or membership of a group that is root in
   effect (such as `lxd`), the broker gives an audit and a kill switch, not custody (section 10).

## Assumptions and open items

These deviations were ruled ACCEPTED in section 12:

- the SDK routes;
- the token family as the capability prefix;
- `panels.json`;
- a gate 404 as `unauthorized_scope`;
- exit 3 only when nothing was written;
- lookups scoped to the caller;
- `ops-mismatch` events with session `stem-ops`;
- reconcile from `after_seq=0`;
- duplicate JSON keys refused.

Open:

- **Agent replies (M5).** `Spool.agent_reply` writes the pinned, text-free
  event; nothing calls it yet.
- **The door rate limit and the busy slots are in memory.** This is accepted.
- **Unverified on the broker host:** `LoadCredentialEncrypted=` support, and the
  remote callers' `from=` addresses (D4).
- **The SDK's own Node tests were not run here.** The selftest's fake panel is
  brainstem's model of the guard. It keys idempotency and the actor by token
  row and enforces `ops.audit` `perHour`, as the guard does.
- **For the panel owner:** reconcile assumes `ops.audit` keeps returning ALL rows
  regardless of token (true in SDK 0.1.2 and 0.1.3). If that changes, one reconcile token
  per panel stops being enough.
- **For the panel owner:** a door caller's token row must never list `ops.audit`.
  Reconcile's `<panel>.stem-ops.ops` row lists only `ops.audit`.
- **Linking.** After merge, run `./install.sh --links` for the new `bin/`
  tools. An operator-owned copy on PATH is harmless: the forced command names the
  root-owned path, and the broker refuses to run from anywhere else.
