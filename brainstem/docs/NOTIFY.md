# Notifications — the transports, and why one of them is deliberately missing

AGENTS.md states the rule this file serves, and it is the one that justifies the
project existing:

> **One notification, only for blocked-on-human, only with a specific extracted
> ask.**

This file is about *delivery*: which transports exist, how to configure them,
and why inbound Discord is not one of them.

## The failure this was built for

`_stem.notify_argv` had exactly two branches, `terminal-notifier` and
`osascript`. Both are macOS-only.

Measured 2026-09-25 on two of the fleet's machines:

| machine | `terminal-notifier` | `osascript` | argv returned |
|---|---|---|---|
| the Windows machine | absent | absent | `['osascript', '-e', 'display notification …']` |
| a Linux machine | absent | absent | `['osascript', '-e', 'display notification …']` |

`notify()` then ran it and swallowed the `OSError`, by design — a wedged
notifier must not take the detector down. So the rule above had been **silently
dead on both machines**: the Conductor minted asks correctly, they reached the
bus, `stem-ask --list` showed them, and nothing ever reached the operator. The bus
carries live `ask-opened` / `ask-resolved` records, so this was not theoretical.

Nothing was broken to fix it. `notify_argv` is correct on the Mac it was written
for and is unchanged, including the AppleScript escaping and both selftests in
`stem-sweep`. What changed is that it is no longer the *only* branch.

## Configuring a transport

`$CC_COCKPIT_STATE/notify.json` — which is **`~/.cockpit/notify.json`** unless
you set that variable.

*An earlier version of this line claimed "this fleet sets
`CC_COCKPIT_STATE=~/.fabric`". That is false on the Windows machine, measured
2026-09-26: the variable is unset in both the User and Machine environments,
`~/.cockpit` and `~/.fabric` are distinct directories, and Brainstem's state —
`events.jsonl`, `lan-token`, `panes`, `sends` — is in `~/.cockpit`. `~/.fabric`
is Galaxy Brain's. One machine's conductor handoff set `CC_COCKPIT_STATE=~/.fabric`, which is where
the wrong generalisation came from. It
mattered: had it been true, this file would have put a credential into Galaxy
Brain's state home, and the boundary complaint would have been literal rather
than stylistic.*

```json
{
  "discord_webhook": "https://discord.com/api/webhooks/…",
  "desktop": true
}
```

* **`discord_webhook`** — a Discord channel webhook. Create it in Discord under
  *Channel → Edit Channel → Integrations → Webhooks*. One HTTPS POST per
  notification, `urllib` from the stdlib, no bot and no gateway process.
* **`desktop`** — keep the `notify_argv` branch. Defaults to `true`, so a Mac
  behaves exactly as before. Set it `false` where a webhook already covers you
  and you do not want telling twice about one ask.

**The webhook URL is a credential.** Anyone holding it can post to that channel.
Keep the file `0600`, beside the token. Nothing in this project prints it:
`stem-notify --status` reports *configured*, never the value — the same rule
`gb identity` follows for the token's path.

Absent, unreadable and malformed config all mean the same thing: no transport.
A typo costs the notification, and `--status` is where you find that out.

## SMS — asks only, capped

The third transport texts a phone through a voip.ms DID. In `notify.json` it is
one switch and nothing more:

```json
{ "desktop": false, "sms": true }
```

Everything that decides where a text goes, and how often, lives in one directory
beside the credentials, `<home>/.config/fleet/`. `<home>` comes from the password
database, not from `$HOME` and not from `$CC_COCKPIT_STATE`. The directory must
be yours, not a symlink, and not group- or world-writable (`chmod 700`).

Only `true` or an object switches SMS on. `"sms": "false"` does not.

* **`voipms.env`**, a `KEY=VALUE` file, `0600`, owned by you and not a symlink.
  These checks are repeated on the open file descriptor. It holds:
  * `VOIPMS_API_USER`, `VOIPMS_API_PASS` and `VOIPMS_DID`: the same keys the
    fleet-phone client reads;
  * `VOIPMS_NOTIFY_TO`: the number to text;
  * optionally `VOIPMS_NOTIFY_PER_HOUR` and `VOIPMS_NOTIFY_PER_DAY` (defaults 3
    and 10);
  * optionally `VOIPMS_NOTIFY_LINK`: an `https://` URL, no whitespace, at most 60
    characters: the Overview root, a static URL, where the full question is. It is
    parsed: the scheme must be exactly `https`, it must name a host, and it must
    carry no user name or password (no `@`). It must be printable ASCII with none
    of the GSM-7 extension characters `^ { } \ [ ~ ] |`, which SMS counts double. It goes right
    after the ask id in every text. Any other value is ignored, and `--status`
    says so. `--status` reports only whether it is set, like the other keys.
* **`sms-sent.jsonl`**: the rate ledger, `0600`, with a `.lock` beside it.

**Why the number is not in `notify.json`** (review item MUST-1 on 1b811b9). When the
number, the caps and the ledger followed the state home but the credentials did
not, any scratch state home with an `sms` block texted any number through the
real account, uncapped by the real ledger. A test fixture or a dry run was
enough. Now a stray state home can at most switch on a text to the real number,
under the real caps. Old `to` / `per_hour` / `per_day` / `env_file` keys in
`notify.json` are ignored, and `--status` says so. This guards against accidents.
It is not a defence against a hostile process running as you, which could read
the file directly.

On a platform without a password database (Windows) there is no SMS: it fails
closed. Send texts from a POSIX machine whose address voip.ms allows (Route, below).

**Only `stem-notify --ask` can send a text.** Desktop and Discord live in
`_stem.notify`, which `stemd` and `stem-sweep` also call for the Conductor's own
stall. The SMS branch is in `stem-notify` and nowhere else, so no other caller
can reach a phone by any route. A text is reserved for a minted, blocked-on-human
ask.

**The caps:**

* one *delivered* text per ask, ever;
* `per_hour` attempts in any rolling hour;
* `per_day` attempts in any rolling 24 hours.

The caps bound texts to the operator, so an attempt **confirmed** to have delivered
nothing does not count against them: its own outcome row says `ok: false, sent: 0,
fail: refused`. `refused` means voip.ms answered with one of the KNOWN error words
in `VOIPMS_REFUSALS`, an HTTP 4xx other than 429 rejected the request, or the
method was refused before any request. Anything else is `fail: transport`, and the
text may have gone out, so it counts: a timeout, a reset, an HTTP 5xx or 429, a
body with no status, or a status word not on the list. So do an older multi-part
row's partial send, an attempt with no outcome row (a crash or a hang), and any older outcome row without
`fail`. A failure does not close the ask's own slot, so the ask can be retried.
(The Conductor, 2026-11-25: two asks that failed outright filled the 3/hour cap,
and the retry was refused.)

Refused calls send no text, but each one carries the API password to voip.ms. So
they have their own cap, `SMS_REFUSED_FACTOR` (3) times `per_hour` and `per_day`.
A wrong password costs at most that many calls. Transport failures are not counted
here; they already count against the main caps.

The ledger holds ask ids, times, part counts (always 1 since 2026-12-03; older rows may
say more), `tries` and, on a failed attempt, two fixed tokens and
nothing else: `fail` (`refused` or `transport`) and `why` (`timeout`, `http-NNN`,
`status-<word>` for a word in `VOIPMS_REFUSALS` or `VOIPMS_TRANSPORT_WORDS` (`sms_failed`,
which counts) and `status-other` for any other word,
`no-status`, `method-refused`, `error-<ExceptionName>`, or `error-other` when the name does
not fit its pattern). So a failure can be diagnosed from the ledger alone:

* Check and append happen under an exclusive `flock`, so concurrent asks cannot
  all see the same empty window.
* Each attempt is written *before* the call, so a crash still counts.
* A row stamped in the future (the clock stepped back) counts as recent.
* An unreadable ledger, a non-UTF-8 byte or a corrupt line *refuses* sending
  rather than under-counting. So does a `NaN` or infinite timestamp. Deleting the
  file resets the caps, which takes a deliberate act in the credentials
  directory.

When SMS is the only transport and nothing is delivered, `stem-notify` exits 2
*without* the `--once` ack. That covers a failed text and a text skipped by a cap.
An ask that nothing delivered stays un-acked, so a later run can still announce
it. The one skip that does ack is an earlier delivered text for the same ask,
because the operator already has it.

**Where the secrets are, and where they are not:**

* The number and the credentials live in the env file.
* Neither is in this repo, on the bus or in the ledger, and nothing prints them.
* `--status` names a missing credential *key*, never a value.
* voip.ms takes the API password as a query parameter, so a failure reports only
  the HTTP code or voip.ms's own status word (`invalid_credentials`,
  `ip_not_enabled`), never the request URL.

**Only `sendSMS`.** The voip.ms API password can also order numbers and spend
the account balance, so the code checks the method name against a hard-coded
allowlist, `VOIPMS_METHODS = {"sendSMS"}`, before it builds a request. Any other
method is refused without a network call, and a request parameter cannot
override the method name. Keep the env file to the API keys and the notify
settings; the SIP credentials are not needed here.

**What goes out.** One SMS per ask, at most 160 GSM-7 units, the id first:
`[ask:<id>] [<link> ][<project>: ]<question>`. There is no `cockpit:` prefix and no
project name when the ask is the conductor's own. A question that does not fit is
cut at a word boundary (mid-word only when no space is near) and ends `...`; the
full question is on the Overview card. The id is never cut: an ask id over 40
characters, or one that is not plain GSM-7 text, is refused rather than texted
(minted ids are 15 characters of `0-9a-f-`).

* **GSM-7, never UCS-2** (review N1, 2026-12-04). One character outside the GSM-7
  alphabet switches a whole SMS to UCS-2, at 70 characters a segment. So the
  project and question are folded to GSM-7: curly quotes, dashes and the ellipsis
  become their ASCII spelling, accents and ligatures are decomposed (NFKD) with
  the marks dropped, and anything still outside GSM-7 (an emoji) is dropped. The
  limit counts **units**: 1 for a basic-set character, 2 for an extension-table
  one (`^ { } \ [ ~ ] | €`). The `[` and `]` around the id cost 2 each, and are
  counted.
* **Control and format characters are stripped** (review N2). Every whitespace
  character becomes one space; then Unicode categories Cc and Cf are dropped:
  NUL, ESC, DEL, zero-width characters, and the bidi embeddings, overrides and
  isolates (U+202A to U+202E, U+2066 to U+2069). An agent-written question cannot
  reorder what the operator reads after the id.
* A question that is not a string (a number, a list, `null`) is texted as its
  string form, and never makes `send_sms` raise (review N5). The text is built
  before the ledger reservation, so a failure there leaves no `ok: null` row.

*Why one text, 2026-12-03.* Long asks used to go out as numbered parts, `(1/4) …`,
with the id at the end of the last part (the operator, 2026-10-29: *"all the text
messages i get from you are truncated"*). Then voip.ms took longer than the 20 s
timeout to answer one part. Part 3 of 4 timed out, the part carrying the id never
arrived, and each rerun resent from part 1 until the ask was abandoned. One text
with the id first is one API call per attempt, and whatever arrives carries the id.

* **Timeout and retry.** Each `sendSMS` call waits up to 45 s (`VOIPMS_TIMEOUT`;
  voip.ms has been measured taking 21 s). A call that *times out* is tried again
  **once**, the same text, 10 s later. Nothing else is retried: an HTTP code or a
  voip.ms status word is an answer. A client-side timeout does not mean voip.ms
  failed to send (a slow answer can still deliver), so the retry can double-text:
  **at most one duplicate text, by design**, and it is logged. Both tries are one
  attempt in the ledger: the `ok: null` row before the first, and one outcome row
  with `"tries": 2` and `"dup_risk": true` (a first-try answer has `"tries": 1` and
  no `dup_risk`). A timeout on the second try is `fail: transport`, because the
  text may have gone out. No read-back method (`getSMS`) is used to check first;
  the allowlist stays `{sendSMS}`. The ledger lock is held across the pause, so a
  concurrent ask waits.
* **Abandoning.** An ask whose attempts keep failing in a way that may have
  delivered is not texted again after two of them, so a flaky gateway cannot
  repeat one text all day. Since 2026-12-03 that means two `fail: transport`
  outcome rows for the ask (each after up to 2 tries). Older ledger rows from
  multi-part sends still count as before: a failed row with more than one part
  counts when it delivered at least one part. A *confirmed* refusal (`fail:
  refused`, such as a bad password or a blocked address) never counts, so an
  outage that voip.ms answers abandons nothing.
* **Worst case: 4 identical texts for one ask, by design** (review N4). Each
  attempt can retry once after a timeout, and an ask is abandoned only after 2
  unconfirmed attempts. If all 4 of those tries timed out on the client but
  voip.ms delivered each one, the operator gets the same text 4 times. Each such
  outcome row says `dup_risk: true`. (The multi-part sender it replaced could
  also repeat up to 4 parts per attempt.)
* **That ask is ABANDONED, never "announced"** (review ruling, 2026-10-29).
  `stem-notify` prints `sms ABANDONED after 2 unconfirmed sends`, puts
  `sms-abandoned {ask, parts, sent}` on the bus, and still acks the ask under
  `--once` so nothing retries it forever. With SMS as the only transport it
  exits **3**, which is distinct from delivered (0) and failed (2). Whether the
  text arrived is unknown, so the Conductor tells the operator in chat.
* An ask id that is not a string is texted as its string form, and never makes
  `send_sms` raise.

It goes to voip.ms and the carriers unscrubbed, so an ask must never
quote a secret, a token or a private path. That was already the rule for an ask;
SMS makes it leave the building.

**Route.** voip.ms accepts API calls only from whitelisted IPs, so send from a machine
whose egress address is on the account's whitelist. A machine behind another address gets
`ip_not_enabled` and shows it as a failed attempt.

## Sending one

```sh
stem-notify --status                    # which transports are configured (desktop, discord, sms)
stem-notify --ask 20260925-a1b2c3       # tell the operator, quoting the ask
stem-notify --ask <id> --once           # ...and only ever once
```

`stem-notify` takes an **ask id and never free text**. That is the rule moved out
of prose and into a tool that can refuse:

* the message is the minted question, read back from the bus fold, verbatim —
  there is no argument that lets a paraphrase or a hunch through;
* an ask that does not exist, or is already resolved, is a refusal. Announcing a
  closed ask is the crying-wolf disease wearing an id;
* `--once` makes "never twice for the same ask" the tool's job rather than the
  caller's memory, by appending `ask-acked` and treating an acked ask as already
  announced. The suppressing state and the state `stem-ask --list` renders are
  the same fold.

`@everyone` in quoted pane text cannot ping a server: `discord_payload` sends
`allowed_mentions: {"parse": []}` explicitly, because Discord's default is to
honour mentions in content and an agent's own output being able to ping a server
is how a bot gets removed.

## Inbound Discord is deliberately absent

The obvious next feature is answering in the channel: the operator replies, the ask
resolves, or the reply reaches the agent. **The second half is not implemented,
and should not be without an explicit ruling.**

Hard rule 2 is *never approve anything* — "if a session wants permission, that
is blocked-on-human, full stop." A chat reply cannot be distinguished from an
approval. `"yes"` typed into a composer sitting on a permission prompt *is* the
approval, whoever typed it and whatever they meant. Routing arbitrary Discord
text into a pane would hand that decision to a transport.

A second reason, found while writing this. `stemd`'s enqueue op takes
`actor=(args.get("actor") or "").strip()` straight from the request and records
it on the message; nothing establishes that the sender may direct that session.
The `actor` field is self-asserted metadata, not an identity, and `POST
/api/send {session, text}` exposes that path on the LAN surface. Adding an
inbound channel from outside the trust boundary to a route whose actor is
already unvalidated makes a forgeable audit trail worse, not better. Raised by a
`gpt-6-astra` layering review on 2026-09-25, and still true: `bin/stemd`'s `handle()` takes
the enqueue op's `actor` straight from `args`.

**Resolving** an ask from Discord is a narrower thing and is probably legitimate
Brainstem delivery — it closes an item on the operator's inbox, it does not type into a
session. It still needs a gateway process holding a bot token, an authenticated
mapping from a Discord user to the operator, and a decision about what a reply that
is not an answer means. None of that is here.

## What owns this, and what does not

Per the boundary map (`docs/BOUNDARIES.md`): Brainstem owns delivery, subscription matching and
operator attention, so the transport lives here. **Galaxy Brain** must never
decide that a local agent needs the operator. **Mind's Eye** renders Brainstem state
and "does not create notification semantics" — a future Discord panel would show
what was delivered; it would not decide to deliver.
