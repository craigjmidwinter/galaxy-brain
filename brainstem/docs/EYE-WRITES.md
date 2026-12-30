# The eye's signed writes

The eye door (`stemd --eye-door`, a loopback listener on 127.0.0.1:7441; [API.md](API.md#the-read-only-eye-door)) serves the eye's read routes and, through
`bin/_stem_eyewrite.py`, three writes and the request that opens a chat to be read. **A write is authenticated by its signature alone**: the door has no
device bearer, so every write carries a signature by a key enrolled for that device: a WebAuthn assertion, or, for a send,
a read request and an answer that is input only, the device's silent key (below).

| route | what it does | signed object |
|---|---|---|
| `POST /api/requests/<id>/respond` | answers an open ask (SC-11) | the answer object |
| `POST /api/eye/unlock` | opens a 10-minute send window (security review C13) | the unlock object |
| `POST /api/send` | queues a send through stemd's queue (SC-06) | the send object |
| `POST /api/eye/read` | opens one session's chat to its device for 10 minutes ([below](#reading-a-chat)) | the read object |

Port 7431's own routes are unchanged: its respond route still takes only the Ed25519 attest, and an assertion
posted there is refused `422 bad_attest` before any device check is consulted. These routes are exported
as `WRITE_ROUTES` for the door's route table; the door, not this module, serves them: `_door_signed_write` hands exactly these paths (no query) to `eye_write_post`, after its own loopback, `Host` and browser rules.

**The write routes are closed until the operator says which sessions need presence.** `$STEM_EYE_PROTECTED_SESSIONS`
(comma-separated session names, read when stemd starts) is required. Set it EMPTY for none, the usual choice: unset, or
set to a value that names nobody (`,`) or holds any invalid name, every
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
one, `label` is not a device name, `assurance` is anything but `click` (or `device`, below), or it carries `class` (an Ed25519
field). One such key per device. The last signCount is NOT in this file: stemd keeps it in
`<state>/eye-signcount.json` (0600, kids and counts only).

**Enrolment and removal are by hand**: `stem-keys add-device LABEL PUB CREDENTIAL_ID` and
`stem-keys remove LABEL` ([CLI.md](CLI.md)). Each writes one waking line, `answer-key-changed` (change `added`)
or `answer-key-removed`, with the kid and label only ([schema/events.md](../schema/events.md)). An enrolment
whose line cannot be written is undone and refused. stemd removes a device's keys by itself when the device
is revoked, rotated or loses eye-act.

A write is accepted only when its key is enrolled, active and `assurance: click` (for a send, a read request or an answer that is input, also `device`), its `label` equals the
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
`422 bad_attest`, on every one of these routes, whatever caused it: a bad or forced field, an empty text, an unknown or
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
`503 protected-list-unset`. After the check, `503 not-saved` is stemd's disk (below).

## Sends without a prompt: the silent device key

**Pairing is the trust step; a send after it asks for nothing.** A paired device may hold a second key that signs
sends with no prompt:

```json
{"alg": "es256", "status": "active", "pub": "<b64url, 65-byte uncompressed P-256 point>", "label": "<device>",
 "assurance": "device"}
```

It carries no `credential_id` and no `rp_id`, and is enrolled on the stemd host with `stem-keys add-device LABEL PUB
--assurance device`, one per device beside its WebAuthn key. The send's `attest` is `{"alg": "device-es256", "kid",
"signature"}`, exactly those fields: `signature` is a strict DER ECDSA P-256 signature with SHA-256 over the 32 challenge bytes.
`/api/health` lists what a send may be signed with as `eye_send_algs`, and an answer as `eye_answer_algs` (absent on a stemd
that takes no silent answers).

> Once this machine is paired, any program running as you on it can send text to your sessions with no prompt. Treat such a send as an ordinary message, never as your approval of grants, keys, access, spending or deploys. To be asked every time, set this device to presence on the stemd host.

**It signs sends, read requests and answers that are input only (below), nothing else.** Hello answers and unlocks never see it: it is read into a map of its own, so no
envelope makes it pass there.

**The operator can ask for more, on the stemd host only.** `stem-keys policy LABEL presence` makes one device need a
presence assertion on every send and every chat it opens, at once, window sends included; `policy LABEL device` is the default. A policy that
cannot be read counts as `presence`. A session named in `$STEM_EYE_PROTECTED_SESSIONS` or on the personal-sessions
list always needs presence; both are empty by default, and an unreadable personal list asks for it everywhere. In
each case a send whose silent signature verified is `403 presence-required` (reason `send-auth` for the device's own
policy, no reason for a listed session), so the eye can ask for the prompt and send again with a new nonce: the refused
one is spent, the refusal counts towards the caps, and its waking `eye-act-refused` line is written at once, never held. Before the signature verified the answer is the usual uniform
`422 bad_attest`. The sessions protected in
code (below) do not refuse a silent send; its line still says `protected`.

**Caps:** 20 verified sends and read requests a minute and 300 an hour per key, then `429 rate-limited` with `retry_after` and one waking
`answer-rate-exceeded` line a minute. A capped send's nonce is spent too, so the eye signs again. The counts are in memory: a restart clears them.

**To stop it:** `stem-keys remove LABEL KID` for this key alone, `stem-keys remove LABEL` for all the device's keys, or
revoke the device. It is refused from the next request.

## Reading a chat

A session that draws full-screen leaves no history in tmux, so the eye scrolls back in the conversation itself:
`GET /api/chat/<session>`, on the eye door only (port 7431 has no such route). `/api/health` on the door says `chat: true`
while it is served, which is while the signed writes are.

**It works only where stemd runs on Linux**: stemd checks in `/proc` that the session's processes are yours. On macOS and Windows every
session answers a signed request with `404 no-chat`, and `/api/health` does not show it: it can still say `chat: true`.

> A paired device can also read your sessions' current conversations (text only). As with sends, any program running as you
> on that machine can do the same.

**1. Sign.** `POST /api/eye/read` with `{device, session, nonce, ts, attest}`, where `attest` is the silent key's (`device-es256`,
above) over `{domain: "brainstem.eye-read.v1", v: 1, verb: "read", device, session, host, nonce, ts}`. Nonce, `ts`, the time kept
over a restart and the caps are a send's, and a read request counts with the sends. The answer is `{ok, session, pass, until}`.
A device whose policy is `presence` must send a presence assertion over the same object instead: its silent key gets `403 presence-required`
(reason `send-auth`) after the signature verified, its nonce spent and a waking `eye-act-refused` line written, as for a send. A presence
assertion opens a chat under either policy, within its own key's cap, and never one of a listed session.

It opens that one session to that device for 10 minutes. A device has at most 16 open; opening one more ends its oldest.

**2. Read.** `GET /api/chat/<session>?before=CURSOR` with the pass in the header `X-Eye-Read`. Without `before` it is the newest page:

```json
{"session": "lane-a", "chat": "3f9a0c12", "start": false, "before": "3f9a0c12.81920",
 "turns": [{"id": 90112, "who": "agent", "ts": "2026-01-02T03:04:06.000Z",
            "parts": [{"kind": "text", "text": "...", "cut": false}, {"kind": "tool", "name": "Read", "line": "notes.md"}]}]}
```

Turns are oldest first. `who` is `you`, `agent` or `note` (the conversation was shortened). `before` is the next older page's
cursor, null at the start. A page can hold few turns, or none, and still have an older one.

**Never served:** tool results; a tool's input beyond one line (a file's name, or the call's own description; never a command, a
file's text, an edit or a prompt); thinking; system text, reminders and attachments, also where they sit inside typed words; images; subagents' conversations; paths,
ids, models and usage; and any record or block type stemd does not know (`bin/_stem_chat.py` is an allow list). Text that looks
like a key or a password is masked, which is a help and not a promise: what was written in the chat itself is served.

**Which conversation:** the session's current one, since its last `/clear`, and only when the session is on this machine and its
own agent process and its window name the same one. Otherwise there is no chat: never the newest file of its folder.

| answer | when |
|---|---|
| `401 read-not-open` | no pass, a wrong one, one for another session, or one that ended. The same for every session, there or not |
| `404 no-chat` | to a signed request, or a pass: no conversation known exactly, or a session on the operator's lists (all of them when a list cannot be read) |
| `409 chat-changed` | the cursor is another conversation's (a `/clear`): start again without one |
| `429 rate-limited` | past 60 pages a minute; `503 busy` past 2 at once. Both with `retry_after` |

A window ends at once when its key is revoked or removed, its device loses eye-act or gets another send policy, or its session is put on a list. It is in
memory only, so a restart of stemd ends it. A page is at most 40 turns, 8000 characters a text and 120 KB, from at most 2 MB of the file.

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
minute. A send or an unlock is still verified past it, so the real key's good signature still passes. **A Hello answer is
not:** past the limit every one is `429`, good or bad, before its ask is looked up, and below it every one that did not
verify is `422 bad_attest` and counts, whether its ask is open, missing or changed. So neither the answer nor the limit
tells whether an ask exists. Hello answers open again a minute after the failures stop; silent ones are not affected.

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
resolver itself, `eye:<device>`, never the operator's own name. Everything else is the respond route's own checks, unchanged. A resubmit is the
idempotent `200 replay`, with no second effect, only when it carries the very assertion already recorded; the
same answer under any other assertion has not been verified and is `422 bad_attest`.

An ask mirrored from another machine (it carries `origin`) is `409 asked-elsewhere` once the assertion has verified:
an answer here would close it on this machine only, and its asker would never hear of it.

### An answer by the silent key: input, never a grant

The body is closed: `{kind, version, ask_sha256, gated, choice | decision, device, nonce, ts, attest}`, with `attest`
`{alg: "device-es256", kid, signature}`, signed over

```
{domain: "brainstem.eye-device-answer.v1", v: 1, typ: "ask-answer", device, host, kid, id, ask_sha256, gated,
 nonce, ts, choice | verb}
```

`gated` is the ask's class or `""`, `choice` the option's index (the hash fixes the options and their order), `verb`
the decision. stemd checks the signature over what the body claims **before it looks at the ask**: an unsigned caller
gets `422 bad_attest` whatever the ask is, and a signed one gets the reason: `409 version_changed` (the text, the
options or the class are not what was signed), `409 answered`, `409 asked-elsewhere`, `404 no-such-request`,
`422 kind-not-for-eye`. Nonce, ts, the wait after a restart and the caps are a send's, plus 10 answers in 10
minutes per device, those the ask then refused included. A device whose policy is `presence` gets
`403 presence-required` and answers with Hello.

**Every answer from the eye, silent or Hello, is recorded as input:** `resolver: "eye:<device>"`, `via: "eye-device"`, `eye_device`, `assurance`
(`device` or `click`), `grant: "no"` and the ask's `gated` class, on the `ask-resolved` and `request-responded` lines, and
the answer text there starts `[eye:<device>, input only, grant: no, gated: <class>] `. `stem-ask --verify` never passes on a
silent answer, nor on any eye answer to a gated ask.

**A gated ask** (`stem-ask --gated CLASS`) decides something only the operator's typed words grant: `access`, `creds`,
`spend`, `public`, `agent`, `contact`, `legal` or `hold`. The eye may answer it as a preference, except one filed under or
asked by a session on the operator's protected or personal list: `403 answer-in-session`. The mark is a help, not the
enforcement: whoever acts on an answer keeps its own rule, so an ask that forgot the mark grants nothing either.

A **board decision** is not answered through the eye: its click is read as the operator's ruling, and its record has
nowhere to say "input only".

The recorded answer keeps the assertion, so `stem-ask --verify` and `verify_resolved` re-verify it later
against the key in answer-keys.json, and mark it: the result line ends `via eye device <label>, assurance
click`, and `--json` carries `"via": {"eye_device": <label>, "assurance": "click", "grant": "no"}`. A device answer never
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

**An eye send does not wait for the turn to end.** It goes ahead of other queued mail (behind earlier eye sends,
oldest first) and, when a Claude Code turn is running, is typed into it at once, exactly as signed, and Claude Code
queues it for that turn. It needs no `@stem_midturn` opt-in, waits neither the 10 minutes nor the gap between notes
that agents' mid-turn mail does, and an attached tmux client does not hold it. After a stemd restart it does not wait out
the 6 second grace on a pane's first write either, when its session is older than that. It still waits, as any send does, when
text is in the composer, the pane cannot be read or is stalled, the session is on the personal list (or the list
cannot be read), the harness is Codex, the text is over 2000 characters, or a psmux session is attached. A dialog, or a
pane with no Claude in it, keeps it queued too: it is never typed there, and it goes when the pane takes it. A send held
that way is given up when it is 10 minutes old: one waking `send-refused` line with its `mid` and the reason, and it is never typed, even if the pane is
free by then, because it would land in another context. Meanwhile it holds nobody else's mail for that pane. The same 10
minutes hold while text sits in the composer (the line says only that, never the text); there the mail behind waits too, and
once that text is gone the limit is off. How each eye send ended is in the door's `GET /api/queue`, as `settled`.
Its `eye-act` line says by which rule it goes, `delivery` `immediate` or `queued` (at idle); its `sent` line, with the same `mid`, says
what happened, with `midturn: true` when it was typed into a running turn.
The queue knows an eye send by a mark only the door can set inside stemd, never by `source` or `actor`,
which any local caller can write.

> Any program running as you on the eye's machine can type into a RUNNING turn of your sessions this way, by default with no prompt: the text reaches
> the agent while it works, marked `[eye:<device>] `.

**After a stemd restart, one still held is an ordinary send.** The mark is not in the journal, because a file could claim it. So the send goes back in
the queue under its old id (a `requeued` line), and from then on it waits as agents' mail does, a dialog refuses it (`send-refused`), and the 10-minute
limit is off. **Instead it has 15 minutes from when the door accepted it**, whatever holds it: older than that at the restart it does not go back at all,
and one that went back is given up when it reaches that age. One whose time is over a minute ahead of the clock counts as too old. Such a send, and any other that
cannot go back (stemd was down over 15 minutes, or stopped while typing it), gets one waking `send-lost` line with its `mid` and its text, and is
not typed. `settled` starts empty and
never shows such a send, so the eye finds its id in the queue while it waits and in neither list after that: it says "unsure", never "delivered".
The bus line with the `mid` says how it ended.

Freshness (C12): `ts` within 60 s in the past and 30 s in the future (a client clock may run ahead); a nonce is
accepted once. The nonce store is in memory and bounded (4096 live nonces; past that nothing more is accepted
until some expire), so a restart of stemd forgets it. Two rules stand in for it:

- **The newest `ts` each key has spent is saved before the act**, in `<state>/eye-last-ts.json` (0600, kids and times
  only), synced to disk, also when a refusal spends the nonce. After a restart nothing of that key at or under it is
  accepted, and a new send goes at once. If it cannot be saved, the send or unlock is refused, `503 not-saved`, and nothing is done.
- **Where that is not known** (no such file, one that is not yours or not 0600, a bad value, a key not in it), nothing with a
  `ts` up to 30 s after the start is accepted: `503 starting`, with `retry_after` in seconds. Sign again after that.

If this machine's clock is set back, a key stays refused until the clock passes its saved time. **Going back to a build without this
file, then forward again: delete `eye-last-ts.json` first**, because the older build does not keep it up to date.

The window (C13) is server-side. An unlock is a presence assertion that also names `window_key`, a fresh Ed25519
public key the eye holds in memory. The window ends a hard 10 minutes from the Hello: at
`min(now, ts + 30 s) + 600 s`. Until then a send to a session that is **not protected** may instead carry
`{alg: "window-ed25519", sig}`, the window key's signature over the same 32-byte challenge, with no prompt. A
window signature to a **protected** session is refused. Every presence assertion here
must carry UV (the user was verified), not only UP (a touch): without it, `uv-not-set`. Windows are in memory: a restart
closes them.

**Protected** sessions, for a window send and for the `protected` mark on the line, compared case-insensitively:

- the coordinating session and the security review's session, by name, in code (`ALWAYS_PROTECTED`);
  no configuration can unprotect them;
- every session whose name ends with `-steward`;
- every session holding, or owning, a pane that carries an `@cc_role` (read fresh, as remote send's guard
  reads it; a pane table that cannot be read protects);
- the names in `$STEM_EYE_PROTECTED_SESSIONS`;
- the operator's personal-sessions list: the file `$STEM_PERSONAL_SESSIONS` names, else `personal-sessions.json` in the
  state home. An absent list protects nothing more when the variable is unset. A present but unreadable or
  untrusted one, and a list the variable names that is not there, protect every session. So do a dangling symlink and a slip in the
  file (docs/DOOR.md lists them).
  stemd reads the variable once, when it starts, and writes one waking `eye-protected-list` line per change, carrying
  a count and never a name.

## Lines

| kind | when |
|---|---|
| `eye-act` | after each accepted act: device, verb, the mid or request id, protected, attached; on a send also `via` (`presence`, `window` or `device`) the `kid` that signed it and `delivery` (`immediate` or `queued`). Never text |
| `eye-act-refused` | a refused act, with its closed code and reason and `count`, the refusals for that device since its last line; at most one line per device a minute and ten a minute in all (C16). Repeats are held and counted, never dropped: the next line for the device, or the flush after its minute, carries them. Whenever a line is due, every due device is written oldest first-held first (ties by arrival, never by name), on a refusal and in the flush alike, so the budget goes to the refusals held longest. Past ten lines a minute, ONE line with code `overflow` (verb `other`, device empty) says how many refusals are held and on how many devices (security re-read S-b) |
| `eye-read` | a chat opened to a device (`change` `opened`, with `until`) and its end (`ended`, with the `pages` read): device, kid, session. And one `many` an hour for a device that opens more than 30. Never text |
| `answer-rate-exceeded` | a key past 12 verified signatures a minute (a silent key: 20 sends a minute or 300 an hour; a device: 10 silent answers in 10 minutes), or more than 30 failed verifications a minute in all |
| `eye-protected-list` | the personal list changed or became unreadable, a named list that is missing included (a count, never a name) |
| `answer-key-changed` / `answer-key-removed` | a device key enrolled, or its send policy changed / removed |

Every one wakes (`EYE_ACT_QUIET_ALLOWED` is False) but `eye-read`: the audit lines `opened` and `ended` are quiet, and `many` wakes. Payloads are in
[schema/events.md](../schema/events.md).
