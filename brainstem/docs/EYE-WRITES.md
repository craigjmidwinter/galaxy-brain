# The eye's signed writes

The eye door (`stemd --eye-door`, a loopback listener on 127.0.0.1:7441; [API.md](API.md#the-read-only-eye-door)) serves the eye's read routes and, through
`bin/_stem_eyewrite.py`, three writes. **A write is authenticated by its signature alone**: the door has no
device bearer, so every write carries a WebAuthn assertion made by a key enrolled for that device.

| route | what it does | signed object |
|---|---|---|
| `POST /api/requests/<id>/respond` | answers an open ask (SC-11) | the answer object |
| `POST /api/eye/unlock` | opens a 10-minute send window (security review C13) | the unlock object |
| `POST /api/send` | queues a send through stemd's queue (SC-06) | the send object |

Port 7431's own routes are unchanged: its respond route still takes only the Ed25519 attest, and an assertion
posted there is refused `422 bad_attest` before any device check is consulted. These three routes are exported
as `WRITE_ROUTES` for the door's route table; the door, not this module, serves them: `_door_signed_write` hands exactly these three paths (no query) to `eye_write_post`, after its own loopback, `Host` and browser rules.

**The write routes are closed until the operator names protected sessions.** `$STEM_EYE_PROTECTED_SESSIONS`
(comma-separated session names, read when stemd starts) is required: unset, or naming no valid session, every
write is refused (the writer itself answers `503 protected-list-unset`), `door_may_start()` is false, and stemd says so on stderr when it starts.
The door serves no write route while `door_may_start()` is false: every `POST` is then its `method` refusal, and its health says `writes: false`, `door: "eye-read-only"` (`writes: true`, `door: "eye"` while the routes are live).

## The key

A device key is one entry in `answer-keys.json`, kept apart from the Ed25519 keys (port 7431's pin and the
daily pin check never see it):

```json
{"alg": "es256", "status": "active", "pub": "<b64url, 65-byte uncompressed P-256 point>",
 "credential_id": "<b64url>", "rp_id": "eye.brainstem.invalid", "label": "<device>", "assurance": "click"}
```

Its kid is the first 16 hex of sha256 over the 65 key bytes. An entry is dropped (and reported as a problem)
when the point is off the curve, the kid does not match, `credential_id` is missing, `rp_id` is not the fixed
one, `label` is not a device name, `assurance` is anything but `click`, or it carries `class` (an Ed25519
field). One key per device. The last signCount is NOT in this file: stemd keeps it in
`<state>/eye-signcount.json` (0600, kids and counts only).

**Enrolment and removal are by hand**: `stem-keys add-device LABEL PUB CREDENTIAL_ID` and
`stem-keys remove LABEL` ([CLI.md](CLI.md)). Each writes one waking line, `answer-key-changed` (change `added`)
or `answer-key-removed`, with the kid and label only ([schema/events.md](../schema/events.md)). An enrolment
whose line cannot be written is undone and refused. stemd removes a device's keys by itself when the device
is revoked, rotated or loses eye-act.

A write is accepted only when its key is enrolled, active and `assurance: click`, its `label` equals the
body's `device`, and that device holds eye-act in the eye device store.

**Only eye-act passes.** Every key whose label could name a device (the es256 eye keys, and an ed25519
answer key with such a label) is refused unless the store says that device holds eye-act now: at the
door, in `answer-keys.json`'s reading (the key reads as revoked, with the device's state named in its
problems), and in `stem-ask --verify` of a recorded eye answer (reason `device <state>`). The store
answering "unknown" refuses like "revoked": that is what it says with no store file, with a corrupt
store, and for a device not in it, so a missing store never lets a revoked key pass. "unavailable" (no
store reader), "unsafe" (a store that may not be trusted, or cannot be read), "live-read", "expired",
"ambiguous" and any state Brainstem does not know refuse too. Unlabelled keys never consult the store.

**Where the device store reader comes from.** The store is Galaxy Brain's (written only by its
`peer-token accept-device` and `revoke` commands); stemd only reads it. Where the `galaxybrain` package is
importable (a monorepo or Galaxy Brain install) stemd reads it through `galaxybrain.eyedevices`. Where it is
not (a standalone Brainstem install) stemd reads it through `bin/_stem_vendor_eyedevices.py`, a copy of that
module that is byte-identical but for a local `state_home()` resolving the store's directory the same way
(`GB_STATE`, else `FABRIC_STATE`, else `~/.fabric`). The first reader that imports is used for the life of
the process, and stemd logs which, by name. With neither, every device-labelled key is refused. The copy
keeps the module's write functions only to stay byte-identical; no Brainstem code calls them, and
`stem-keys --selftest` checks that, the copy's body hash, and (in the monorepo) that it still matches the
upstream file (`tools/vendor_eyedevices.py --check` regenerates and compares).

## What a refusal says

**Nothing leaks before a signature verifies.** Every refusal made before the assertion verified is
`422 bad_attest`, on all three routes, whatever caused it: a bad or forced field, an empty text, an unknown or
revoked key, another device's key, a device without eye-act, a stale timestamp, a nonce already seen, no open
window, a protected target without presence, and on the respond route an ask that is missing, already
answered, changed, or of a kind the eye may not answer. The cause, as a closed code and reason, is on the
waking `eye-act-refused` line, never in HTTP.

A send signed by the window key that fails (no open window, a key no longer valid, a bad signature, or a
protected target) is the same `422 bad_attest` whether the target is protected or not, or `429 rate-limited`
once the shared failure bucket is full, so the answer is no oracle for the protected set (security re-read
S-a). Each such failure counts in the shared failure bucket. Nor is the time it takes an oracle: the window, the key and the signature are checked in full for a protected target exactly as for any other, and only then does the target turn the result into a refusal (a good window signature to a protected target is refused and counted as a failure).

After the assertion verified, the route's own answer stands: `403 presence-failed` with its reason (below),
`403 replay` when two identical requests race, `429 rate-limited`, `400 bad-field` (reason `unclean-text`) for
a send whose text is not exactly typeable (below), the respond route's own codes, and the
queue's (`no-such-session`, `ids-collide`, `text-too-long`, `empty`, `refused`). A request that is malformed
as HTTP or JSON says nothing about any state and keeps its own status: `400 bad-json`, `400 bad-field` for a
body nested past the parser's depth or holding a lone surrogate, `408 body-timeout` for a body that did not
arrive in full within 10 s of the headers (one total deadline, not per read: a trickled body cannot hold the
connection; security re-read M-a), `413 too-large`, `415 bad-content-type`. So do `503 starting` and
`503 protected-list-unset`.

## The relying party: fixed constants

| constant | value |
|---|---|
| `EYE_WEBAUTHN_RP_ID` | `eye.brainstem.invalid` |
| `EYE_WEBAUTHN_ORIGIN` | `brainstem-eye:native` |

Both live in `bin/_stem_eyewrite.py` and nowhere else; they are not configuration. The rpId is a reserved
`.invalid` name (RFC 6761) that no web origin can legitimately claim. The origin is not a web origin at all: the
native eye writes it into its own clientDataJSON. A browser-made assertion carries an `https:` origin and is
refused, so a web page cannot obtain a usable assertion even for a key whose rpId it could somehow name.

Stated limit: any native process on the eye's machine can ask the platform authenticator for an assertion with
clientData of its own making, so the origin check is a sanity check there, not a boundary. The eye's UI must
show the target and the text before it asks for the Hello.

## The assertion

```json
{"alg": "webauthn-es256", "kid": "<16 hex>", "credentialId": "<b64url, optional>",
 "authenticatorData": "<b64url>", "clientDataJSON": "<b64url>", "signature": "<b64url DER>"}
```

Checked in this order, every refusal a closed reason:

1. the key, as above;
2. `credentialId`, when present, equals the enrolled one (`wrong-credential`);
3. authenticatorData is exactly 37 bytes (`authenticator-data`): rpIdHash equals sha256(`eye.brainstem.invalid`)
   (`wrong-rp`), UP is set (`up-not-set`), UV is set (`uv-not-set`), AT and ED are not set;
4. clientDataJSON is a JSON object: `type` is `webauthn.get` (`wrong-type`), `challenge` decodes to the expected
   32 bytes (`wrong-challenge`), `origin` is exactly `brainstem-eye:native` (`wrong-origin`), `crossOrigin` is
   absent or false;
5. the signature is strict DER ECDSA P-256 over `authenticatorData || sha256(clientDataJSON)` (`bad-signature`);
6. the signCount (below);
7. the rate: 12 **verified** signatures a minute per key; past it `429 rate-limited` and one waking
   `answer-rate-exceeded` line per key per minute.

A signature that fails verification never counts against its key, so a stream of forgeries naming a key
cannot lock its owner out. Failures share one bucket across every key: past 30 a minute each further failure
is `429 rate-limited` (reason `failures`), with one waking `answer-rate-exceeded` line (scope `failures`) a
minute. Every request is still verified, so the real key's good signature still passes.

**The signCount.** A key that has only ever reported 0 is accepted at 0 every time: platform authenticators that
do not count (Windows Hello among them) report 0 on every assertion. Once a key has reported a nonzero count,
every later count must be strictly above the last one; lower, equal or back to 0 is refused (`sign-count`). The
count is persisted, so it never goes back across a restart. **Replay protection does not rest on it**: an answer
is bound to one ask and that ask is answered once; a send or an unlock carries a nonce and a timestamp.

P-256 verification is pure Python, so no dependency is added; `cryptography` is used when it imports. The
selftest runs the RFC 6979 P-256 vectors on both.

## The challenge: sha256 over JCS

The challenge is **sha256(JCS(object))**: the RFC 8785 canonical JSON of the act object, hashed. Every object
carries its own `domain` string, so a signature over one kind of act can never stand for another. This replaces
the v2 signature domain of plan story D-03 for this path: the WebAuthn challenge is the domain separation, and
D-03 is not needed for the eye's writes.

The answer object is rebuilt by stemd from the open ask, never taken from the body:

```
{domain: "brainstem.eye-answer.v1", v: 1, typ: "ask-answer", kid, device, id, ask_sha256, class,
 outcome: "answered", answered_at, seq, choice | verb}
```

The unlock and send objects:

```
{domain: "brainstem.eye-unlock.v1", v: 1, verb: "unlock", device, host, nonce, ts, window_key}
{domain: "brainstem.eye-send.v1",   v: 1, verb: "send", device, session, host, text_sha256, collapse, nonce, ts}
```

`host` is stemd's own node name, so an unlock or a send signed for one node is refused on another.

## Answers

The eye answers only a `choose` or an `approve` ask: a choice or an approve/deny. A free-text ask, a
live-control grant and a secret are never answered through the eye, and a device answer recorded against one
never verifies.

The body is the respond route's (`kind`, `version`, `answered_at`, `seq`, the answer) plus `device` and an
`attest` that is the assertion. `resolver`, `login` and the other identity fields are refused: stemd stamps the
operator's resolver itself. Everything else is the respond route's own checks, unchanged. A resubmit is the
idempotent `200 replay`, with no second effect, only when it carries the very assertion already recorded; the
same answer under any other assertion has not been verified and is `422 bad_attest`.

The recorded answer keeps the assertion, so `stem-ask --verify` and `verify_resolved` re-verify it later
against the key in answer-keys.json, and mark it: the result line ends `via eye device <label>, assurance
click`, and `--json` carries `"via": {"eye_device": <label>, "assurance": "click"}`. A device answer never
satisfies a gate that needs the operator's typed words: the grant fold counts only Ed25519 answers.

## Sends, unlocks and the window

The send body is closed: `session`, `text`, `collapse?`, `device`, `nonce`, `ts`, `attest`. `source`, `actor`,
`env`, `host`, `allow_dead` and the other identity fields are refused; stemd sets `source: "eye"` and
`actor: "eye:<device>"`. The send then goes through the same queue op as any other send.

**What an eye send types** is the text prefixed `[eye:<device>] `. Text that carries that prefix is a device's
click, never the operator's typed words, and never a typed grant. A `collapse` key becomes
`eye:<device>:<key>`, so an eye send can only replace the same device's own pending send.

**The text is typed exactly as signed, or not at all** (security re-read B1). An idle send is typed with
`send-keys -l`, so a carriage return or line feed in the text would submit everything after it WITHOUT the
prefix (`x\r!cmd` would run a shell line, `x\n/clear` a command), and Ctrl-U or ESC could erase the prefix.
After the signature verified, a text that differs from its cleaned form under the remote-send rule set
(`RSEND.clean`: no C0 control, DEL, C1 control, ESC, CR, LF, tab, Unicode format character other than ZWNJ
and ZWJ, bidi control, U+2028 or U+2029; runs of spaces folded; trimmed) is refused `400 bad-field`, reason
`unclean-text`, and nothing is queued. It is refused rather than cleaned, so what is typed is what was signed. A text ending in a backslash is refused the same way (reason `trailing-backslash`): the composer reads backslash-Enter as a line continuation, so the next text typed there would join the marked line. The check looks past the zero-width joiners the clean rule keeps (ZWNJ U+200C, ZWJ U+200D): a backslash followed only by joiners is still a trailing backslash.

**An eye send is never batched mid-turn** (security re-read S-c). A note delivered into a running turn may
carry later held sends with it; an eye send neither heads such a batch nor joins one, so its marked text is
never typed in one note beside another sender's words. It is delivered alone, and a batch stops at it.

Freshness (C12): `ts` within 60 s in the past and 30 s in the future (a client clock may run ahead); a nonce is
accepted once. The nonce store is in memory and bounded (4096 live nonces; past that nothing more is accepted
until some expire). Because it is in memory, every send and unlock is refused `503 starting` for 120 s after
stemd starts, so a signature made before a restart is stale before one can be accepted again.

The window (C13) is server-side. An unlock is a presence assertion that also names `window_key`, a fresh Ed25519
public key the eye holds in memory. The window ends a hard 10 minutes from the Hello: at
`min(now, ts + 30 s) + 600 s`. Until then a send to a session that is **not protected** may instead carry
`{alg: "window-ed25519", sig}`, the window key's signature over the same 32-byte challenge, with no prompt. A
send to a **protected** session needs its own presence assertion every time. Windows are in memory: a restart
closes them.

**Protected** sessions, compared case-insensitively:

- the coordinating session and the security review's session, by name, in code (`ALWAYS_PROTECTED`);
  no configuration can unprotect them;
- every session whose name ends with `-steward`;
- every session holding, or owning, a pane that carries an `@cc_role` (read fresh, as remote send's guard
  reads it; a pane table that cannot be read protects);
- the names in `$STEM_EYE_PROTECTED_SESSIONS`;
- the operator's personal-sessions list. An absent list protects nothing more; a present but unreadable or
  untrusted one protects every session and writes one waking `eye-protected-list` line per change, carrying
  a count and never a name.

## Lines

| kind | when |
|---|---|
| `eye-act` | after each accepted act: device, verb, the mid or request id, protected, attached, `via` on a send. Never text |
| `eye-act-refused` | a refused act, with its closed code and reason and `count`, the refusals for that device since its last line; at most one line per device a minute and ten a minute in all (C16). Repeats are held and counted, never dropped: the next line for the device, or the flush after its minute, carries them. Whenever a line is due, every due device is written oldest first-held first (ties by arrival, never by name), on a refusal and in the flush alike, so the budget goes to the refusals held longest. Past ten lines a minute, ONE line with code `overflow` (verb `other`, device empty) says how many refusals are held and on how many devices (security re-read S-b) |
| `answer-rate-exceeded` | a key past 12 verified signatures a minute, or more than 30 failed verifications a minute in all |
| `eye-protected-list` | the personal list changed or became unreadable (a count, never a name) |
| `answer-key-changed` / `answer-key-removed` | a device key enrolled / removed |

Every one wakes; none is in any quiet set (`EYE_ACT_QUIET_ALLOWED` is False). Payloads are in
[schema/events.md](../schema/events.md).
