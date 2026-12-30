# Sending into a session on another machine

`stem-send --host HOST SESSION TEXT` asks **another machine's** stemd to type TEXT into one of its sessions. **Off by default,
and opt-in per pair of machines, conductor to runner**: nothing is typed until the operator turns it on at both ends of one pair,
with two files (see [Turning it on](#turning-it-on-one-pair-at-a-time)). Runner to runner and runner to conductor are not measured
(see the end of this page). One file turns it off again: see [Turning it off](#turning-it-off). The design and the alternatives it was chosen over
are in `katra/tasks/2026-11-29-h1-remote-half-sending-into-a-session-on-another-host.md`; the event kinds are in
[schema/events.md](../schema/events.md).

History: the security review of 2026-12-01 failed the first version and set eight conditions. The default-on ruling of 2026-12-08
defined a default (the pinned conductor may type into any non-protected session on its runners, with no opt-in file), conditional
on a re-review at the commit that implements it, an independent two-machine run, and the operator lifting the hold in their own
words. That default is built and **not switched on**: this build ships with it off (`REMOTE_SEND_DEFAULT_ON = False`, below) until
the operator lifts the hold.

## How it works, in one paragraph

Nothing is pushed to the other machine and no port is opened for it. The conductor's stemd keeps the text in an owner-only file in its
galaxy-brain state (`remote-send-texts/<rid>.json`), signs a `send-requested` line carrying the request id, host, session, time and the
text's **sha256** (never the text), and appends it to its own bus. A **runner** (a machine with a `conductor.json`) tails the conductor's
bus as it always has, and takes in the lines on it that are one of the four remote-send kinds, addressed (`to_host`) to this runner, and
signed by the conductor it pinned. For a request it then fetches the text from the conductor's `GET /api/remote-send-text/<rid>`, which
answers only that runner over its per-node credential and only while the request is fresh, checks it against the signed sha256, and keeps
it owner-only the same way. The **target's** stemd reads its own bus and, for a request addressed to it, checks everything again (the
signature, the allow list, the protected sessions, the text and its sha), then runs it through the same `enqueue` a local `stem-send`
uses: the same queue, the same guard (it will not type into a dialog or over a draft), the same typing. It answers with
`send-request-accepted` or `send-request-refused` (a reason code), both **addressed to the requester**, and, when the queue reaches its
verdict, one `send-request-outcome`. `--wait` blocks on the sender's bus for those and exits 0 only when the outcome says the text is in
the pane. **No bus line, at either end, carries the text.**

**Where the text sits, for how long, and the backup.** A request's text is plaintext in `$GB_STATE/remote-send-texts/<rid>.json`
(default `~/.fabric/remote-send-texts/`; owner-only, 0600 in a 0700 directory) on the conductor, and the same way on the runner
that took the request in. The conductor's stemd scrubs and removes its copy as soon as the target's answer for that request
reaches its bus, or when it declares the request lost; a target's stemd removes its copy once it has claimed the request; a copy
nobody claims is swept 420 seconds after it was written (`TEXT_SWEEP_S`: the request's 300-second life, the 60 seconds of clock
skew a target allows, and a margin), well before the 600 seconds galaxy-brain would still serve it. "Scrubs" means overwritten
with zeros, flushed, then unlinked: best effort only. On a copy-on-write filesystem (btrfs, ZFS, APFS), under snapshots, or on an
SSD the old blocks can keep the text, so this is not secure erasure. **Every backup, snapshot export or NAS copy of a machine
that sends or takes in remote sends must exclude `$GB_STATE/remote-send-texts/`** (on a default install
`~/.fabric/remote-send-texts/`; where `~/.cockpit` is a symlink to `~/.fabric`, that is the same directory). Setting up that
exclusion is the backup owner's job; this is the path to exclude.

## Turning it on, one pair at a time

Both files are needed; either one alone types nothing.

1. **On the runner (the target machine), galaxy-brain:** create `remote-send-intake` in its galaxy-brain state dir
   (`$GB_STATE/remote-send-intake`; a regular file, not a symlink). Without it the runner's intake takes nothing in from the
   conductor's bus.
2. **On the runner, brainstem:** a `send-hosts` file in its brainstem state (`~/.cockpit/send-hosts`) naming the conductor and the
   sessions it may type into (format and file rules under [Narrower or different peers](#turning-it-off), item 3). Without it the
   target's stemd allows no one: the reason it prints is "opt-in build (REMOTE_SEND_DEFAULT_ON is False): nothing is allowed
   without send-hosts".

`stem-status --remote-send` (brainstem) and `gb preflight` (galaxy-brain) say whether it is on on this machine, why, and from whom.
Deleting either file turns that pair off again.

## Tunnel only, until the responder is authenticated

Remote send is supported **only over an ssh tunnel**: the runner's `conductor.json` points at the loopback end of an `ssh -L`
forward to the conductor's galaxy-brain port, never at the conductor's LAN address over plain HTTP. The reason is the one gap still
open by design: galaxy-brain does not yet authenticate the HTTP **responder** at the conductor's address (that is sha B, the
responder-authentication change). On a plain LAN HTTP link (`bearer=lan-http` on the conductor's runners line, a LAN `host` in the
runner's `conductor.json`), the runner's per-node bearer is handed to whoever answers at that address, and that machine can then
fetch the texts of requests addressed to that runner while they are fresh. Signatures stop it typing anything, but they do not keep
the bearer or the texts private. Over the tunnel nobody else can answer.

`gb preflight` on the runner says so: with remote send on, the `remote-send` check **passes only when the conductor link is a
loopback address** and **fails** on any other (a LAN address or name, `http` or `https`; galaxy-brain pins no TLS certificate),
naming the link and the fix. Off on a LAN link is still only a note.

## Who is allowed, once a pair is on

- **Fleet-admitted and authenticated on that link**: the conductor this runner pinned by fingerprint in galaxy-brain's `conductor.json`,
  reached with this runner's own per-node credential (`peer-creds/<fingerprint>`). A link that uses the legacy shared token never counts:
  nothing is taken in or typed over it.
- **Signed**: every request carries the conductor's SSH signature (galaxy-brain's Ed25519 identity, `ssh-keygen -Y`, namespace
  `gb-remote-send@v1`) over the request id, host, session, time, the text's sha256 and `signer` (the signing machine's fingerprint),
  checked by the runner's intake and again by the target: the key and `signer` must both be the pinned fingerprint. A machine that merely
  answers at the conductor's address, or does not name its fingerprint, gets nothing typed and receives no text.
- **Only the sessions `send-hosts` names.** Protected sessions are refused even when listed ([Floors](#floors-no-configuration-can-lower)).
- **Nothing outside the fleet, ever.** A fresh single-machine install accepts nothing; the conductor itself accepts nothing.
- **Conductor to runner only, in this version.** A line that arrives stamped as coming from a third machine is refused.
- **One constant decides the default**: `REMOTE_SEND_DEFAULT_ON` in brainstem's `bin/_stem_remote_send.py` and in galaxy-brain's
  `galaxybrain/remotesig.py` (the two must agree; tests check it). It is `False` in this build. The default-on ruling of 2026-12-08
  defines `True`: with no `send-hosts` the target would allow its pinned conductor into every non-protected session, and the intake
  would not need `remote-send-intake`. It is switched only after the operator lifts the hold; until then, do not change it. The off
  switches below win either way.

## Turning it off

Strongest first; each beats everything below it:

1. **This machine:** create `remote-send-off` in its brainstem or galaxy-brain state dir (`~/.cockpit/remote-send-off` or
   `$GB_STATE/remote-send-off`; anything at that name counts). It refuses every remote send, sent or received, at once, no restart.
2. **The whole fleet:** create `remote-send-off` on the **conductor**, in either of its state dirs. Its stemd then signs and records
   nothing, its federation mirror carries none of the four kinds, its text route answers nothing, and its bus answers say "off",
   which every runner records (`remote-send-fleet-off`) so its stemd refuses even a request already in flight.
   - **Off is believed from anyone; on only from the conductor.** A runner clears that mark only on the conductor's signed answer to
     a fresh nonce the runner itself sent (`X-GB-Remote-Send-Nonce` / `X-GB-Remote-Send-Proof`, the conductor's identity key,
     namespace `gb-remote-send-state@v1`). A machine that merely answers at the conductor's address can switch a runner off and
     never on. With no mark, "on" is re-proven every 20 seconds.
   - **Proof signing is bounded on the conductor.** Each proof is one `ssh-keygen -Y sign`. Per runner, at most one new proof per
     1.5 s (the same nonce asked again gets the proof already made), and at most **4 signings at once across all runners**; a pull
     over either limit gets the plain claim and no proof, and the runner asks again on its next pull (every 2 s). With many
     runners and a slow `ssh-keygen`, that cap can leave some pulls unproven for a while: past 20 s with no proof a runner sets
     its mark and refuses until a proof gets through.
   - **Right after gbd starts**, a runner whose first answer says "on" without a usable proof holds its intake for ONE retry pull
     (once per start, for a fresh request the retry could take in), so one failed signing does not kill a batch. An answer that
     says "off", an expired request, or one signed at or before the kill epoch is never held.
   - **A stopped request stays stopped.** A signed request that reaches a runner while it is switched off (its opt-out, the kill, or
     no proof) is claimed as refused in the runner's `remote-send-intake-seen` and answered `switched-off`; no later re-read of
     the conductor's bus revives it. The conductor records the last second its kill was on (`remote-send-kill-epoch`) and states it
     in every proof: a request signed at or before it is refused (`stopped-by-kill`) even by a runner that never heard the kill.
     Send again after lifting a kill.
   - **A full disk on the runner halts its whole intake from the conductor.** If the runner cannot write that claim, it answers
     nothing and stops reading the conductor's bus at that line (gbd logs it every tick): every later line waits with it,
     `job-queued` and `job-cancel-requested` included, until the claim can be written. Free the disk to resume.
   - A conductor older than this change proves nothing, so a runner on this change stays off until its conductor is upgraded:
     upgrade the conductor first.
3. **Narrower or different peers:** a `send-hosts` file in the target's brainstem state is the allow list (in this build, the only one;
   on a default-on build it **replaces** the default for that machine). Each
   line is a sending machine's name and the exact sessions it may type into, or `*` for any:

```
# machine   sessions it may type into
conductor   build,docs
```

It counts only if it is a regular file owned by the daemon's user that group and other cannot write (`chmod 600`); otherwise it allows
**no one**, and the reason is printed on the daemon's stderr. Edits are picked up within about five seconds. It may name only
fleet-admitted, authenticated machines: a line from anything else still has to arrive signed by the pinned conductor, which in this
version means it does not arrive.

## Floors no configuration can lower

- **The text:** cleaned before typing (no ESC, no CR/LF, which become a space, as do U+2028/U+2029, no other C0, DEL or C1 character,
  and no invisible Unicode format character: the zero-width space, the BOM, bidi embeddings, overrides and isolates; the two joiners ZWNJ U+200C and ZWJ U+200D are text and are kept, so a joined emoji or a Persian word arrives whole), and
  refused when it then starts with `!` (a shell command in Claude Code), `/` (a slash command) or `#` (a memory write). The sender refuses those before
  recording anything.
- **A request id is claimed only for a signed request.** An unsigned or badly signed line is answered with its reason code and left
  unclaimed, so a local writer cannot burn a real request's id; the claim file keeps the newest 20000 ids.
- **Protected sessions are never a target, listed or not:** a session whose pane carries a role (`@cc_role`; the Conductor's does), the
  session named `conductor`, every session on the operator's personal list (`personal-sessions.json`, a trust file like `send-hosts`: one
  that group or other can write, or another user owns, reads as unreadable), and every name in
  `remote-send-never` (owner-only, one per line: name your other control sessions there, or give their panes a role). `$STEM_PERSONAL_SESSIONS`,
  read once when stemd starts, names another file for the personal list. A list named that way that is not there is unreadable, not empty, and
  so is a dangling symlink; with the variable unset, no file means nobody extra. Names are compared whole, letter case aside, and a slip
  in the file (docs/DOOR.md lists them) makes the whole list unreadable. An unreadable
  list refuses everything. A remote line is never typed into a dead pane.
- **Privacy:** answers carry reason codes, never the target's words or its screen; the text never travels on a bus; audit lines carry
  no text at either end.

## What is refused, and why

Every refusal is a `send-request-refused` line with the request id and the reason, so the sender sees the target's reason, not a timeout. **Nothing is typed in any of them.**

| Refused | Reason |
|---|---|
| the sender is not allowed (`host-not-allowed`): not in `send-hosts` (in this build, no `send-hosts` allows no one), or not the pinned conductor over a per-node link; or the session is not allowed for it (`session-not-allowed`) | only what the operator listed may type; on a default-on build, the pinned conductor only, and `send-hosts` may narrow or replace it |
| not signed by the pinned conductor (`unsigned`, `bad-signature`, `not-the-conductor`), no conductor pinned (`no-pinned-conductor`), or no `ssh-keygen` to check with (`no-ssh-keygen`) | only the conductor this machine pinned may type, and a machine that merely answers at its address cannot sign as it |
| the session may never be a target (`protected-session`), or the personal or never list cannot be read, or the personal list `$STEM_PERSONAL_SESSIONS` names is missing (`protected-list-unreadable`) | the Conductor and the operator's control sessions are not remote targets |
| after cleaning (no ESC, CR/LF/TAB/U+2028/U+2029 become a space, no other control byte, no Unicode format character) the text is empty (`no-text`) or its first character that is not white space or a format character (a kept joiner included) is `!`, `/` or `#` (`leading-command-char`) | in Claude Code those run a shell command, a slash command or a memory write. The sender's stemd refuses a leading one before recording anything |
| the text never arrived (`text-unavailable`) or is not the one signed (`text-mismatch`) | the text is fetched off the bus; a request whose text cannot be had is answered, not guessed at |
| this machine's `remote-send-off`, or the conductor's kill switch as this runner recorded it (`switched-off`) | the opt-out and the kill switch beat everything else |
| signed at or before the conductor's last kill (`stopped-by-kill`) | a kill stops everything signed before it ended, for good; send it again |
| (at the conductor) its own `remote-send-off` | its stemd signs and records nothing and its mirror carries nothing |
| (at the runner) a line that is not one of the four kinds, addressed to another machine, arriving already stamped, unsigned, or over a link without a per-node credential | the intake copies nothing else off the conductor's bus; the line stays where it was and nothing is answered |
| the line has no `origin` (it was written on this machine) | typing on this machine is plain `stem-send`; a remote request must have been carried here. A request from this host to itself is refused the same way |
| the request is older than 300 seconds, undated, or dated in the future | a request that sat for hours is not typed |
| the request id was seen before | a replayed or redelivered request types at most once, across restarts (the id is recorded before the door is called) |
| a malformed id or session name, no text, or more than 16000 bytes of text | the limit is in **bytes**: a text of 8001 two-byte characters is over it. The sender's stemd refuses it before recording anything |
| the target's own guard: no such session, a dialog on screen, a draft in the composer, no agent in the pane | the same answers a local send gets. Only a **code** goes back (`no-such-session`, `door-refused`, or the outcome's verdict): never the target's own words, which can quote its screen |

## Exit codes of `stem-send --host`

Without `--wait` it exits 3: the request is recorded, nothing is typed from here, and it says so. With `--wait` (default wait 660 seconds, past the sender's 10-minute `send-lost` clock; `--wait-secs` to change):
**0** the target's outcome says `sent`; **2** the target refused, or the outcome is another verdict, with its reason on stderr; **3** nothing has answered, so the request may still land (the
target down, the intake off, or a restart between accepting and the verdict: the outcome is held in memory). **On a runner `--wait` is refused up front** (exit 1, nothing recorded): the
runner-to-conductor direction with an answer coming back through the intake has not been measured, so the refusal stays until it has. `--force`, `--clear-first`, `--no-daemon` and
`--fyi` do not apply and are refused. Only lines carrying the **target's** origin answer for the request.

## What is measured, and what is not

- **Measured, on one machine** (`brainstem/tools/h1_remote_bench.sh`, a file relay standing in for the mirror and the text fetch): every
  run byte-exact at the target, and each refusal above typing nothing, including a leading `!` or `/`, a session the allow file does not
  list, the Conductor, and both opt-out files. Run by the author on a development machine; the brainstem gate runs it.
- **Measured on two real machines** (an independent run, not the author's): not yet measured on two real machines.
- **What the origin tests show** (`galaxy-brain/tests/test_remote_send_intake.py`): the conductor's mirror takes `origin` from the
  connection and skips a body that carries its own; a runner refuses every line that arrives already stamped, every request not signed
  by its pinned conductor, and everything over a link without a per-node credential; a machine at the conductor's address that does not
  name the pinned fingerprint gets no text taken from it.
- **Not measured:** runner to runner, and runner to conductor with an answer coming back (both opt-in, and both need signed origins and
  their own review before they could be a default); more than two machines; Windows targets.
