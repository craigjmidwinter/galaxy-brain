# CLI reference

Every command, generated from its own `--help` by `docs/gen-cli.py`, which
`run-tests.sh` re-runs with `--check` so this file cannot drift from the code.
Edit the tool's `--help`, not this file; a hand edit here fails the suite.

`--selftest` exists on all of them, is hidden from help, and runs against a
fake tmux and a temp state dir — no live fleet, no network, no tty.

Every command also answers to a `cockpit-` name (`cockpit-status`,
`cockpitd`, `cockpit`): those are symlinks onto the files below, not separate
programs, and they are not documented separately for that reason.

## `stem`

```
usage: stem [-h] [--scope SCOPE] [--once] [--json] [{asks,fleet,jobs,runners}]

read-only fleet viewer

positional arguments:
  {asks,fleet,jobs,runners}

options:
  -h, --help            show this help message and exit
  --scope SCOPE         narrow to a project or runner
  --once                print and exit
  --json                machine-readable rows
```

## `stem-accounts`

```
usage: stem-accounts [-h]
                     {show,plan,stamp,get,names,run,sync-trust,usage,view,clear,limit,prepare,check}
                     ...

account allocation (2:1 by tier)

positional arguments:
  {show,plan,stamp,get,names,run,sync-trust,usage,view,clear,limit,prepare,check}
    show                each session's account and the count (default)
    plan                the next move and the holds, dry run
    stamp               record TARGET's claude as running on NAME
    get                 the account TARGET's live claude was recorded on
    names               the account names accounts.json configures
    run                 one pass: plan, carry out at most one move, log it to
                        the bus (for a timer)
    sync-trust          copy folder trust + first-run flags from the default
                        login into folder accounts not running a claude
                        (counts only)
    usage               each account's 5h/7d usage, from stamped panes
    view                each account's and lane's limit state, read-only (for
                        Overview): names, codes, percentages and epochs only
    clear               lift a held move, or an account's limit
    limit               record an account's limit seen on screen, until its
                        reset (a human's record; the counterpart of clear
                        --account)
    prepare             make a config folder for a second login: mkdir 0700 +
                        link the shared entries (review condition C1)
    check               is a config folder fit to launch from (C4)

options:
  -h, --help            show this help message and exit
```

## `stem-answer`

```
usage: stem-answer [-h] [--doing DOING] [--next NEXT] [--blocked BLOCKED]
                   [--priority-claim PRIORITY_CLAIM] [--dissent DISSENT]
                   [--no-dissent] [--confidence {high,low}] [--override ID]
                   [--accept ID] [--reason REASON] [--list] [--pushbacks]
                   [--since YYYY-MM-DD]
                   [project]

stem-answer — a Manager's answer to a Director, recorded rather than typed.

positional arguments:
  project               the project being answered for

options:
  -h, --help            show this help message and exit
  --doing DOING         one line, what you are doing now
  --next NEXT           one line, what is next
  --blocked BLOCKED     one line, or omit
  --priority-claim PRIORITY_CLAIM
                        this project's claim on CROSS-PROJECT attention — the
                        Director's arbitration, not the same as dissent
  --dissent DISSENT     one line of disagreement, with evidence
  --no-dissent          the TYPED NULL — you considered it and have none
  --confidence {high,low}
  --override ID         Director: overrule a stated dissent
  --accept ID           Director: concede a stated dissent. FREE — no reason
                        required, because charging for agreement would make
                        silence the cheapest path again
  --reason REASON       why. Required with --override, optional with --accept
  --list
  --pushbacks
  --since YYYY-MM-DD
```

## `stem-answer-sign`

```
stem-answer-sign: the operator's LOCAL KEY HOLDER for answering an ask. Never a browser.

    stem-answer-sign <ask id> <choice index | approve|deny|grant | answer text...>
    stem-answer-sign <ask id> --dismiss   the reserved "Dismiss / not needed": a signed no
    stem-answer-sign --check          what is configured, with reason words only
    stem-answer-sign --selftest

Operator Console slice C (answer asks in the browser), design option (a). The browser must never
hold the ed25519 seed. This tool does, on the operator's own machine, and nothing else does:

  * the seed is `$CC_COCKPIT_STATE/answer-seed.pem` (a PKCS#8 Ed25519 key; `openssl genpkey -algorithm
    ED25519 -out answer-seed.pem`), regular, owned by you, mode 0600 (NO group or other bit at all:
    this is a private key), at most 4 KiB, never a symlink. It is opened with O_NOFOLLOW|O_NONBLOCK,
    validated with fstat on the open descriptor, and handed to `openssl` as /dev/fd/N. The seed is
    never read into this process, never in argv, the environment, a log, the bus, a file we write, or
    any output. `openssl` signs, so the signature is constant-time (the pure-Python signer in
    examples/client/answer_ask.py is an illustration and is not);
  * the signed object is built by `_stem_answersig.answer_object`, the SAME module stemd verifies
    with, from the open ask as `GET /api/requests` serves it right now, so it binds the ask as it
    stands (a changed ask answers 409 `version_changed`); `for` and `resolver` come from the
    trusted `operator.json`;
  * the key must be one the operator listed in `answer-keys.json`; a key that is not is refused by
    stemd (422 `bad_attest`) and the ask stays open;
  * the respond token is read from `$CC_COCKPIT_STATE/answer-token` (0600, same reader), sent only
    as `Authorization: Bearer`, and is never printed. stemd keeps only its hash.

Exit: 0 answered (200), 1 refused (status and code printed, no secret), 2 usage or not configured.
POSIX only (it relies on /dev/fd); Windows reports a named SKIP and refuses.
```

## `stem-artifact`

```
usage: stem-artifact [-h] {publish,list,show} ...

a project's published artifacts

positional arguments:
  {publish,list,show}
    publish            record a file as an artifact
    list               the manifest as a table
    show               one artifact's metadata and path

options:
  -h, --help           show this help message and exit
```

## `stem-ask`

```
usage: stem-ask [-h]
                [--list | --show ID | --verify ID | --ack ID | --resolve ID | --audit TEXT]
                [--all] [--json] [--why WHY] [--src-offset SRC_OFFSET]
                [--for NAME] [--option TEXT] [--image URL]
                [--option-image URL|-] [--free-text] [--project ID]
                [--no-card WHY] [--no-image WHY] [--gated CLASS]
                [session] [text ...]

the durable ask inbox

positional arguments:
  session               the project the ask came from
  text                  the actual question, quoted

options:
  -h, --help            show this help message and exit
  --list                show the inbox
  --show ID             print one ask, in any state (read-only)
  --verify ID           exit 0 if the operator's signed board answer to ID
                        verifies (N5), 3 if it verifies as a dismissal (not
                        needed: a no), 1 otherwise
  --ack ID              mark seen, not yet answered
  --resolve ID          close it
  --audit TEXT          report whether this turn needed an ask it does not
                        cite
  --all                 include resolved asks
  --json                machine-readable
  --why WHY             what changed, one line: required with --resolve
  --src-offset SRC_OFFSET
                        byte offset of the bus line this ask came from
  --for NAME            an operator-facing ask, NAME being operator.json's
                        name: it must be a card (--option, or --free-text). A
                        card answer is input, as strong as the bus; gated
                        items still go through their gate's own rule, never a
                        bus line alone
  --option TEXT         with --for: one choice (2-6); makes a decision card
  --image URL           with --for: the card's header image
  --option-image URL|-  with --option: that option's image, in order ('-' for
                        none)
  --free-text           with --for: an open question (no options), still a
                        card
  --project ID          file the ask under this PROJECT (a supervising session
                        minting for a project); the positional session is
                        recorded as who minted it
  --no-card WHY         with --for: mint without a card (outage); flagged as
                        ask-no-card
  --no-image WHY        with --option: why to mint, flagged as ask-no-image, a
                        decision that points at linked pictures it does not
                        show
  --gated CLASS         this ask decides something only the operator's typed
                        words grant: access, creds, spend, public, agent,
                        contact, legal, hold. Whoever shows it says so, and an
                        answer from the eye is a preference
```

## `stem-board`

```
usage: stem-board [-h] [--kind {alert,answer,todo}] [--priority N]
                  [--option LABEL] [--project ID] [--owner SESSION]
                  [--reason TEXT] [--max-age AGE] [--check] [--list]
                  [--answers] [--json]
                  [verb] [rest ...]

the pinned attention board

positional arguments:
  verb                  pin | decide | dismiss
  rest                  the text to pin, the question to decide, or the id to
                        dismiss

options:
  -h, --help            show this help message and exit
  --kind {alert,answer,todo}
                        what sort of pin (default: alert)
  --priority N          sort key, higher is more urgent (default 0); the
                        readers show it as ! / !! and never as the number
  --option LABEL        one clickable answer, with `decide` (2-6 of them)
  --project ID          with `decide`: mint an ask-backed DECISION CARD filed
                        under this project (prints [ask:ID]); the Conductor's
                        ruling 2026-11-10
  --owner SESSION       with an alert or todo (required): the lane that fixes
                        it; `operator` only with --reason
  --reason TEXT         with --owner operator: why only the operator's hands
                        can do it
  --max-age AGE         how long an alert or todo may stand: 90m, 48h, 7d
                        (default 48h for an alert, 7d for a todo)
  --check               exit 1 if a standing alert or todo has no owner or is
                        past its age
  --list                show the board
  --answers             decisions the operator has clicked, most recent first
  --json                machine-readable
```

## `stem-board-feed`

```
usage: stem-board-feed [-h] (--dry-run | --status | --mint-token) [--rotate]

the Conductor board's feed

options:
  -h, --help    show this help message and exit
  --dry-run     build and print; send nothing
  --status      config, token mode, last result
  --mint-token  create the token, print its sha256
  --rotate      with --mint-token: replace
```

## `stem-board-tui`

```
usage: stem-board-tui [-h] [--once] [--cols COLS] [--rows ROWS] [--json]

the pinned board, beside the chat

options:
  -h, --help   show this help message and exit
  --once       render one frame as plain text and exit (no curses)
  --cols COLS  width for --once
  --rows ROWS  height for --once
  --json       asks, decisions and pins, machine-readable
```

## `stem-claim`

```
usage: stem-claim [-h] [--mine] [--list] [--json] [token]

stem-claim — what a katra claim token means right now. Persists nothing.

positional arguments:
  token

options:
  -h, --help  show this help message and exit
  --mine      the claim token of the pane you are in
  --list
  --json
```

## `stem-codex-hook`

```
usage: stem-codex-hook [-h] [--notify]
                       [--state {working,done,idle,clear,needs_me}]
                       [--install] [--command COMMAND] [--dry-run]
                       [--selftest]
                       [payload]

positional arguments:
  payload

options:
  -h, --help            show this help message and exit
  --notify              read legacy notify JSON from the final argument
  --state {working,done,idle,clear,needs_me}
                        explicit state for a live acceptance probe
  --install             merge lifecycle hooks and an unoccupied notify setting
  --command COMMAND     installed absolute command used by --install
  --dry-run             print the event instead of appending it
  --selftest
```

## `stem-door`

```
stem-door — the restricted ssh verb door: a node's panes, read and typed into, over one ssh key that is never a shell.

  stem-door serve CALLER CLASS FROM                 the forced command (reads $SSH_ORIGINAL_COMMAND)
  stem-door --print-key-line CALLER CLASS PUBKEYFILE FROM   the authorized_keys line that installs it

Installed by one authorized_keys line per caller key:

  restrict,from="CIDR[,CIDR...]",command="/usr/bin/python3 -I <abs dir>/stem-door serve CALLER CLASS CIDR[,CIDR...]" <pubkey>

FROM is the caller's source addresses: 1..16 comma-separated IPv4/IPv6 addresses or networks, no
host names, no catch-alls (an IPv4 prefix under /8 or an IPv6 prefix under /16 is refused).
PUBKEYFILE holds exactly one public key. The forced command carries the same normalized FROM, and
`serve` checks the client address (SSH_CONNECTION) against it too: a line without it (the old
`serve CALLER CLASS`) is refused, exit 3, for every call; re-print it with --print-key-line.

CLASS is `read` or `exec`; CALLER matches ^[a-z0-9][a-z0-9-]{0,31}$. The ssh command string the
caller sends is the verb and its arguments, split on single spaces and percent-decoded; stdin is
the payload. No shell is ever invoked; every child is an argv list.

Verbs (a closed table):
  sessions              JSON list of {"name", "attached", "windows"}           read or exec
  pane SESSION [N]      last N rows (default 40, at most 200) of the active pane  read or exec
  panes                 one worker-panes v0 JSON object per pane, then {"complete": true}
  type SESSION          stdin (<= 16384 bytes, UTF-8) typed through local stem-send   exec only
                        (one line: no control, format, private-use or unassigned characters)

Config, under $CC_COCKPIT_STATE, each a regular file owned by this user with no group or other
bits (else the door is off and every call exits 3):
  door-callers.json   {"programs": {"tmux": ABS, "stem-send": ABS},
                       "personal_sessions": ABS,
                       CALLER: {"verbs": [...], "sessions": [fnmatch globs]}, ...}
  door-protected      optional; one session name per line: never typed into
`type` needs "personal_sessions": the JSON list of the operator's own sessions (sshd starts the door, so it
never sees stemd's $STEM_PERSONAL_SESSIONS); an empty list is fine. Without the key, or with a list that is missing or
cannot be trusted, `type` exits 3 for every session; a listed session is never typed into.

Rate limits per caller (door-rate.json): read verbs 30/min and 1800/h, exec verbs 10/min and 100/h,
refused calls (exit 2, 3 or 7) 60/min and 600/h. `type` waits at most 10 s for all of stdin.
Children (tmux, ps, stem-send as `python3 -I`) get a minimal environment (docs/DOOR.md).
Every call appends one line (over the refusal limit: one a minute) to door.log: time, caller, class, verb, session, exit code, and for
`type` the sha256 and byte length of the text. Never the text, never pane content.

Exit codes: 0 done · 1 failed (tmux, or stem-send exited other than 0/2) · 2 bad request (no
command, bad argument, payload too big or not text) · 3 refused (door off, unknown caller, verb
or session not allowed, protected or personal session, no usable personal list) · 5 stem-send refused: the pane shows a dialog ·
7 rate limit.

docs/DOOR.md is the full contract.
```

## `stem-door-call`

```
stem-door-call — the client for the ssh verb door (stem-door), and the pane poller on top of it.

  stem-door-call HOST VERB [ARG...]     one door call; stdin is the text for `type`
  stem-door-call --poll HOST [HOST...]  `panes` on each host, as one worker-panes v0 stream
  stem-door-call                        --poll every host in doors.json (what stem-sweep runs,
                                        when $STEM_WORKER_PANES names an installed copy)

Targets: <CC_COCKPIT_STATE>/doors.json, a regular file of this user with mode 0600:
  {HOST: {"ssh_host": H, "user": U, "port": 22, "key": ABS, "known_hosts": ABS}, ...}
HOST is [a-z0-9][a-z0-9-]{0,39}; "port" is optional.

ssh runs with no config file, the one key, no agent, strict host key checking, and the request as
one argument: the verb, then each argument percent-encoded. No shell is ever invoked here.

Before a `type` the client reads all of stdin and refuses (exit 2, no ssh at all) a text the door
would refuse for its characters: not UTF-8, over 16384 bytes, or carrying a control, format,
private-use, unassigned or line-separator character (docs/DOOR.md). Then it reads the session's pane and sends nothing if it shows a dialog
(exit 5); if the pane cannot be read, nothing is sent either. The door's own gate is still the guard.

An ssh exit status of 255 writes <CC_COCKPIT_STATE>/door-backoff/HOST; while that file is younger
than 900 s every call for the host exits 8 without running ssh. Nothing is retried.

Exit codes: the door's (0 done, 1 failed, 2 bad request, 3 refused, 5 dialog, 7 rate limit; see
docs/DOOR.md), and 8 backoff, 255 ssh failed. 2 and 3 also cover the client's own refusals (a bad
argument; doors.json missing, not 0600 or malformed). --poll exits 0 whenever it could read
doors.json: a host's failure is in the stream.

--poll needs only this file, so a copy of it runs on its own; `type` also needs the brainstem
checkout beside it (the pane classifier).
```

## `stem-events`

```
usage: stem-events [-h] [--ack] [--to OFFSET] [--pretty] [--count] [--all]
                   [--why] [--digest] [--wait] [--timeout S] [--min-gap S]

print unconsumed bus events

options:
  -h, --help   show this help message and exit
  --ack        advance the cursor past what was printed
  --to OFFSET  with --ack: advance to exactly OFFSET, the byte a previous read
               printed, never past it
  --pretty     one readable line per event
  --count      print the count only
  --all        do not filter: print every unread line
  --why        print the filtered lines too, each tagged with its rule
  --digest     the residual grouped: decisions first, the rest counted
  --wait       block until the cursor is behind and an unread line would wake
               the Conductor, then print `stem-event: drain` and exit 0 (1 on
               timeout). Reads only, never acks
  --timeout S  with --wait: give up after S seconds (exit 1)
  --min-gap S  with --wait: at least S seconds between two drain lines, across
               calls (default 60)
```

## `stem-focus`

```
usage: stem-focus [-h] [session]

set (or print) the conductor mirror focus

positional arguments:
  session     session to mirror (omit to print current)

options:
  -h, --help  show this help message and exit
```

## `stem-grant`

```
usage: stem-grant [-h] [--bus BUS | --file FILE]
                  {fold,list,validate,record,revoke,check} ...

stem-grant — the RFC-S3 grant fold over this machine's bus, and the bus transport for grant events.

positional arguments:
  {fold,list,validate,record,revoke,check}
    fold                the folded view as JSON (what fleet-grant check reads)
    list                live and blocked grants
    validate            refusal reason per refused line
    record              append one grant-recorded event to this machine's bus
    revoke              append one grant-revoked event to this machine's bus
    check               does a live grant cover ACTOR, CAPABILITY, TARGET

options:
  -h, --help            show this help message and exit
  --bus BUS             read this bus file instead of this machine's (read
                        verbs only)
  --file FILE           read the fleet-grant registry file; fails closed (read
                        verbs only)

  stem-grant fold [--json] [--at ISO]       the folded view fleet-grant check reads (always JSON)
  stem-grant list [--all] [--json] [--why]  live and blocked grants (--all adds revoked and expired;
                                            --why counts the refused lines by reason)
  stem-grant validate                       the refusal reason of each refused line; exit 1 if any is not voided
  stem-grant record --principal P --capability C --target T [--target T2 ...] --scope TEXT
                    --words "THE OPERATOR'S TYPED WORDS" --source REF --verified-by WHO --at WHEN
                    [--conditions TEXT] [--enforced-at WHERE] [--requires TEXT ...]
                    [--expires-at ISO] [--record PATH] [--recorded-by WHO]
  stem-grant revoke GRANT_ID --by WHO --reason TEXT
  stem-grant check ACTOR CAPABILITY [TARGET] [--at ISO] [--json]
                   [--emit-clearance] [--ttl SECS] [--digest SHA256]
                                            does a live grant cover this? SIGNED|ATTESTED <id>
                                            [ADVISORY], or NONE; TARGET defaults to '*'

Reads this machine's bus ($CC_COCKPIT_STATE/events.jsonl), judging only lines
that carry a "grant- or "ruling- marker; a marker line that does not parse is
counted as refused, never fatal. `--bus PATH` reads another bus file the same
way. `--file PATH` reads the fleet-grant registry file instead, where an unknown kind
or a non-JSON line makes the whole registry unreadable (exit 2). Both are
read-only: `record` and `revoke` append to this machine's bus and nowhere else.

REF is card:<6hex>, transcript:<id>:<line>@YYYY-MM-DDTHH:MM:SSZ or
attested:<abs path>. The event schema is fleet-grant's (schema 2,
source "fleet-grant"), and the validator is the spec's: a line it refuses is
never written, and on the bus it is counted by reason and id, never by its
words, and never grants. One grant per capability. Record only words the operator
typed; a click is never a grant for access, credentials or spend.

Also refused, by name: a line carrying `origin` (mirrored from a peer:
grants are this machine's own), a line over 4000 bytes or a field over its cap
(oversized), and secret-shaped text in words, scope, conditions, targets,
record or requires (secretish). A refused revoke is a WARNING in list and
validate, since the grant it names may still be live. Each record or revoke
is ONE write(2) on an O_APPEND descriptor.

`verified` is computed by the fold: "signed" only when a card's answer on
this bus verifies with Overview's answer signature and its typed text is the
grant's words, and no earlier grant already cites that card; otherwise
"attested". A RECORD IS NOT A GRANT: nothing here
mints a key or opens a path, and a grant with no enforced_at is advisory.
Matching is `check`; a record is still not a grant, and an ADVISORY verdict
has no enforcement point.

`check` counts only a live grant (not revoked, not expired, not BLOCKED)
whose principal, capability and a target match. Several match: signed over
attested, then non-advisory, then the newest. `--emit-clearance` (exit 0
only; this machine's own bus only, so refused with --bus or --file; not
with --at) appends ONE grant-clearance line that expires in --ttl seconds
(default 900, 60..3600) and prints `clearance <id> expires <iso>`. TARGET
must then be a concrete name ([A-Za-z0-9._/@-], at most 128). An ATTESTED
grant clears only project-wake; anything else needs SIGNED, else
`clearance refused: <capability> needs a signed grant`, exit 1, nothing
written.

eye-act (write access for an eye device) asks for more: --digest, the sha256
the device printed, goes on the line; the grant must name exactly this one
TARGET and be enforced, with an enforced_at that is a time between its recording
and now (`record --enforced-at now`); and the question on its card, which the
operator's signature covers, must be exactly:
  Grant eye-act to device TARGET with token digest SHA256?
--digest is refused for any other capability. A clearance is an
interlock between cooperating tools: anyone who can append to the bus can
write one.

Exit: 0 ok (check: signed or attested), 1 validate found refused lines not
voided (check: none, or a clearance refused), 2 refused or unreadable.
```

## `stem-home`

```
usage: stem-home [-h] [--build | --repoint | --toggle | --status]

the Conductor's home layout: chat left, live project right

options:
  -h, --help  show this help message and exit
  --build     build/refresh the layout, don't move any client
  --repoint   re-aim the main pane at the current focus
  --toggle    collapse/expand the left chat pane
  --status    report what the layout looks like
```

## `stem-hook`

```
usage: stem-hook [-h] [--install] [--python PYTHON] [--check] [--emit]
                 [--settings SETTINGS] [--tmux TMUX]
                 [{working,done,notify,clear,delegate}] [msg]

Claude Code lifecycle hook in Python (cc-flag.sh for hosts that cannot run
bash); the hook payload is read on stdin

positional arguments:
  {working,done,notify,clear,delegate}
                        the lifecycle state
  msg                   an explicit message

options:
  -h, --help            show this help message and exit
  --install             merge this hook into a Claude Code settings file
  --python PYTHON       interpreter written into the installed command
  --check               are these hooks in the settings file? (exit 0 yes, 1
                        no, 2 the file does not parse). Only entries written
                        by --install count: do not run it on a node wired by
                        install.sh (cc-flag.sh), where every hook reads as
                        missing
  --emit                with --check: put hooks-absent / hooks-present on the
                        bus
  --settings SETTINGS   settings file for --install or --check (--check takes
                        it more than once)
  --tmux TMUX           tmux or psmux binary (default: $COCKPIT_TMUX, then
                        tmux)
```

## `stem-import`

```
usage: stem-import [-h] [--apply] [--json] [--owner-map OWNER_MAP]
                   [--triage TRIAGE] [--roots ROOTS [ROOTS ...]]
                   [--routed ROUTED] [--deny DENY]

import in-flight work (katra doing tasks, routed.md open rows) into the work
ledger; a dry run unless --apply. Also: `stem-import cutover --date D` and
`stem-import withdraw --date D`.

options:
  -h, --help            show this help message and exit
  --apply               append the plan through the stem-task constructors and
                        one receipt; refused (exit 3) on any conflict
  --json                the report as JSON
  --owner-map OWNER_MAP
                        `raw name = session` (or `= !person`) lines for routed
                        owners and katra layers
  --triage TRIAGE       `<task id> = import|archive` lines, written by the
                        owners
  --roots ROOTS [ROOTS ...]
                        where to discover repos (default ~/workspace
                        ~/projects)
  --routed ROUTED       the routed.md to read (default $STEM_ROUTED, else
                        ~/.fabric/routed.md)
  --deny DENY           a frozen remote to denylist (repeatable)
```

## `stem-install`

```
usage: stem-install [-h] [--fabric FABRIC] [--check] [--drift]
                    [--manager [REPO]] [--dry-run]

install the distribution

options:
  -h, --help        show this help message and exit
  --fabric FABRIC
  --check           preflight only
  --drift           charter drift report
  --manager [REPO]  deliver the manager charter into ONE project repo
                    (default: the current directory). Never a sweep
  --dry-run
```

## `stem-keys`

```
stem-keys: enrol an eye device's key, or remove answer keys by label, by hand.

    stem-keys add-device LABEL PUB CREDENTIAL_ID   enrol one device's WebAuthn ES256 key
    stem-keys remove LABEL      remove every entry whose "label" is LABEL
    stem-keys add-device LABEL PUB --assurance device   enrol its silent key (no prompt)
    stem-keys remove LABEL KID  remove that one key and keep the device's other
    stem-keys policy LABEL [device|presence]   print, or set, how the device's sends are signed
    stem-keys --selftest

add-device writes one entry {alg: es256, status: active, pub, credential_id, rp_id, label: LABEL,
assurance: click} to answer-keys.json. PUB is the base64url (no padding) of the device's
65-byte uncompressed P-256 public key and CREDENTIAL_ID the base64url of its WebAuthn
credential id; rp_id is the eye's fixed relying party id. It refuses a key not on the curve,
a kid already listed, and a LABEL that already has a key (one key per device: remove it first).
The kid is the first 16 hex of sha256 over the 65 key bytes. Each enrolment writes one waking
`answer-key-changed` line ({change: added, label, kids, alg, assurance, via: "stem-keys"}): the
kid and the label only, never the key. Only the eye door's signed writes verify against such a
key, and only while LABEL is an eye device holding eye-act. Exit: 0 enrolled, 2 usage or
refused (nothing written).

`--assurance device` enrols a key the device signs with and NO prompt: {alg: es256, status, pub,
label, assurance: device}, one per device, beside its WebAuthn key. It signs sends, requests
to read a chat, and answers that are input only: never an unlock, nor an answer that grants
anything. Any program running as you on that machine can use it, so what it signed is an ordinary
message, never your approval. `policy LABEL presence` makes that
device ask for presence for each of these, at once; `policy LABEL device` (the default) lets its
silent key sign. Only this command, on this host, changes it. A change writes one waking
`answer-key-changed` line ({change: send-auth, label, send_auth, via}).

answer-keys.json ($CC_COCKPIT_STATE) lists the keys that may answer an ask. Brainstem owns that
file: `gb peer-token revoke` never writes it. When an eye device is revoked, rotated, or loses
eye-act, stemd removes the entries labelled with the device's name by itself and writes a waking
`answer-key-removed` line. This is the manual path for the same removal: when stemd is not
running, or for a label that is not a device's.

The file is re-read, checked (a regular file, owner-only, at most its size limit, valid JSON) and
rewritten atomically, owner-only, with only the matching entries gone; every other entry and
field is kept (the file is written back as indented JSON). Nothing is written when no entry
matches. Each removal
writes one waking `answer-key-removed` line ({label, kids, via: "stem-keys"}) to the bus: key ids
and the label only, never a key.

A LABEL is 3 to 32 of a-z, 0-9 and "-".

Exit: 0 removed, 1 no entry carries that label (or there is no file), 2 usage, or the file is
unsafe or malformed (nothing written).
```

## `stem-lane`

```
usage: stem-lane [-h] {report,inventory} ...

report on lanes; closes nothing

positional arguments:
  {report,inventory}
    report            which lanes are reap candidates
    inventory         lanes joined with placements (read-only)

options:
  -h, --help          show this help message and exit
```

## `stem-memory`

```
usage: stem-memory [-h] [--scope {project,agent,node,fabric}]
                   [--subject SUBJECT] [--stale-after SECONDS]
                   [--source-ref SOURCE_REF] [--agent AGENT] [--why WHY]
                   [--root] [--from KEY] [--to KEY] [--dry-run] [-n LIMIT]
                   [--json]
                   [verb] [rest ...]

searchable memory — scoped, local, never shadowed

positional arguments:
  verb                  write | search | list | retract | rekey | view
  rest                  the text, query, or id

options:
  -h, --help            show this help message and exit
  --scope {project,agent,node,fabric}
                        write: where it lives (required). search/list: only
                        these scopes (repeatable)
  --subject SUBJECT     write: what this is about — the key disagreement is
                        detected on
  --stale-after SECONDS
                        write: your own freshness budget; without it a
                        memory's freshness is `unknown`, never guessed
  --source-ref SOURCE_REF
                        write: commit, path or bus offset to re-check it by
  --agent AGENT         search: name an agent scope (only your own is in view)
  --why WHY             retract: one line
  --root                write --scope project: the repository-wide key, not
                        your declared layer's (both are in your view)
  --from KEY            rekey: the old key
  --to KEY              rekey: the new key (must be in your view)
  --dry-run             rekey: say what would move
  -n LIMIT, --limit LIMIT
                        max matches per scope (default 20)
  --json                machine-readable

Agent scope is a retrieval filter, NOT confidentiality: every agent on a host
runs as the same user and can read the store. Exit 0 matches, 2 nothing found
and every scope searched, 4 nothing found and some scope could not be
searched.
```

## `stem-metrics`

```
usage: stem-metrics [-h] [--availability] [--ranking] [--since YYYY-MM-DD]
                    [--json]

stem-metrics — the tier-behaviour instruments, and what they cannot see.

options:
  -h, --help          show this help message and exit
  --availability      metric 1 only — manager reachability, from the bus
  --ranking           metric 4 only — Director ranking inside stem
  --since YYYY-MM-DD  window start (default 2026-08-17)
  --json              machine-readable
```

## `stem-mirror`

```
usage: stem-mirror [-h] [--once]

read-only mirror of the focused session's agent pane

options:
  -h, --help  show this help message and exit
  --once      render a single frame to stdout and exit
```

## `stem-note`

```
usage: stem-note [-h] [--project PROJECT] [--take TAKE]
                 [--recommendation RECOMMENDATION] [--steward STEWARD]

post a steward note to the board

options:
  -h, --help            show this help message and exit
  --project PROJECT
  --take TAKE
  --recommendation RECOMMENDATION
  --steward STEWARD
```

## `stem-notify`

```
usage: stem-notify [-h] [--ask ID] [--once] [--status]

stem-notify — reach the operator about one open ask, on a transport that exists.

options:
  -h, --help  show this help message and exit
  --ask ID    the open ask to announce
  --once      never announce the same ask twice (appends ask-acked)
  --status    which transports are configured (prints no secrets)
```

## `stem-open`

```
usage: stem-open [-h] [--role NAME] [--agent KIND] [--model NAME]
                 [--account NAME]
                 [dir]

create-or-resume a project session without attaching

positional arguments:
  dir             project directory

options:
  -h, --help      show this help message and exit
  --role NAME     the tier this session is opened AS, recorded verbatim at
                  creation. Absent rather than guessed when omitted
  --agent KIND    which agent this session runs: claude (default) or codex.
                  Recorded on the pane at creation, the way --role is, so the
                  fleet can see the session before the first hook fires
  --model NAME    model the new session's agent starts on (default: opus);
                  pass '' for the account default. CLAUDE ONLY -- see --agent
  --account NAME  launch on this accounts.json account: its config folder, or
                  the default login; the token variable is always unset.
                  Refuses an unknown name or an unfit folder, never falls
                  back. CLAUDE ONLY
```

## `stem-ops`

```
usage: stem-ops [-h] {submit,ingest,reconcile,rotate,check-install} ...

the door to the stem-ops broker and its operator verbs (OFF until installed;
see docs/STEM-OPS.md)

positional arguments:
  {submit,ingest,reconcile,rotate,check-install}
    submit              the forced command: SSH_ORIGINAL_COMMAND 'submit
                        <capability>' names stdin; -> broker -> stdout (exits
                        0/2/3/4/5)
    ingest              copy new broker spool lines onto the bus (bounded, one
                        pass)
    reconcile           compare the broker audit with each panel's audit (runs
                        as stemops)
    rotate              mint a (panel, caller, family) token into the
                        credstore; prints its sha256 only (runs as root)
    check-install       the D6 guard over the real paths; exit 7 = not-
                        installed (OFF)

options:
  -h, --help            show this help message and exit
```

## `stem-opsd`

```
usage: stem-opsd [-h]

the stem-ops broker: holds panel-op tokens, forwards ops-request/1 for
registered callers (OFF until installed; see docs/STEM-OPS.md)

options:
  -h, --help  show this help message and exit
```

## `stem-peek`

```
usage: stem-peek [-h] [-n LINES] [--footer] [--no-probe] [--no-daemon]
                 [session]

capture a session's agent pane

positional arguments:
  session               tmux session name

options:
  -h, --help            show this help message and exit
  -n LINES, --lines LINES
                        lines to capture (default 60)
  --footer              print the footer classification instead of the pane
  --no-probe            --footer: skip the freeze probe on a `working` pane
  --no-daemon           capture the pane directly instead of asking stemd
```

## `stem-pin`

```
usage: stem-pin [-h] [--repo REPO] [--pins-dir PINS_DIR] [--bin-dir BIN_DIR]
                [--records-dir RECORDS_DIR]
                {plan,install,revert,status} ...

install a brainstem pin with a smoke check and an automatic revert

positional arguments:
  {plan,install,revert,status}
    plan                dry run: show what install would do
    install             build, link, restart, smoke; revert on a failed smoke
    revert              move the links back from a backup set, restart, smoke
    status              where the links point, and the last stem-pin lines

options:
  -h, --help            show this help message and exit
  --repo REPO           the repo new pins are worktrees of: brainstem's own,
                        or a full galaxy-brain clone, where the tools are in
                        brainstem/bin (default ~/workspace/brainstem)
  --pins-dir PINS_DIR   default ~/.local/share/brainstem-pins
  --bin-dir BIN_DIR     default ~/.local/bin
  --records-dir RECORDS_DIR
                        where INSTALLED-<pin>.md records go (default
                        $STEM_PIN_RECORDS, else the pins dir)

--selftests-verified-at RECORD (plan, install): a runner's JSON evidence
record (run_id, runner, host, finished_at, selftests {tool: {rc}}, blobs {name
under bin/: blob sha}, tree, brainstem_tree), as a path or a run id under
$STEM_PIN_RUNS_DIR (that dir must be this user's, not a symlink, 0700 or 0750,
and the record's run_id must be the id asked for). When the record is this
user's regular file, not group- or other-writable (the runner writes it 0600 or
0640), at most 24 h old, content-matched to the built pin (its tree, or blobs
for EVERY file under bin/, nothing missing and nothing extra), and rc 0 for
every changed tool, install skips the local selftests and runs only the smoke;
otherwise it says why and runs them as usual, or refuses with --require-
selftests-record. --exact (plan, install): pin a commit itself, given as its
full 40-digit id, with no cherry-pick: the way from a standalone pin to a
galaxy-brain commit.
```

## `stem-place`

```
usage: stem-place [-h] [--project PROJECT]
                  [--kind {loop,interactive,job,personal}] [--logical LOGICAL]
                  [--unplace] [--list] [--list-seed] [--json] [--why]
                  [--exempt] [--unexempt] [--list-exempt]
                  [host] [session]

say which project owns a session, and what kind it is (fleet RFC S3)

positional arguments:
  host
  session

options:
  -h, --help            show this help message and exit
  --project PROJECT     the owning project
  --kind {loop,interactive,job,personal}
                        loop | interactive | job | personal (default
                        interactive)
  --logical LOGICAL     the session's logical name (default PROJECT/SESSION)
  --unplace             a deliberate stop: remove the placement
  --list                the placements as the adapter folds them
  --list-seed           the sessions this host's stemd would seed, as what,
                        and why (reads only)
  --json                with --list/--list-seed: machine-readable
  --why                 with --list: the refused counts
  --exempt              a session on a host this machine does not serve: its
                        session-unowned never wakes the drain here
  --unexempt            take a session off the exempt list
  --list-exempt         the exempt list (viewers are always exempt)
```

## `stem-project`

```
usage: stem-project [-h] [--reason REASON] [--dry-run] [--json] [--infra]
                    [--origin {cli,wire}] [--action-ts ACTION_TS]
                    [--action-id ACTION_ID]
                    {list,snooze,wake,export} [project]

snooze or wake a whole project

positional arguments:
  {list,snooze,wake,export}
  project

options:
  -h, --help            show this help message and exit
  --reason REASON
  --dry-run
  --json
  --infra               allow an infrastructure project
  --origin {cli,wire}
  --action-ts ACTION_TS
  --action-id ACTION_ID
```

## `stem-recall`

```
usage: stem-recall [-h] [--index] [--rebuild] [--newer-than YYYY-MM-DD]
                   [--verify] [--stats] [--since YYYY-MM-DD]
                   [--until YYYY-MM-DD] [--session SESSION]
                   [--project PROJECT] [--role ROLE] [--case] [--substring]
                   [-n LIMIT] [--json]
                   [query]

search every transcript in the fleet, subagents included

positional arguments:
  query                 literal text to find

options:
  -h, --help            show this help message and exit
  --index               build or update the index
  --rebuild             with --index: re-read every transcript from zero
  --newer-than YYYY-MM-DD
                        with --index: only transcripts touched on or after
                        this day. The full corpus costs ~1.9GB of index and
                        this machine is short of disk; a bounded index is a
                        legitimate answer PROVIDED it says what it covers,
                        which --stats does
  --verify              prove the query's recall against `rg` on the real
                        corpus
  --stats               what is indexed
  --since YYYY-MM-DD    on or after this day
  --until YYYY-MM-DD    on or before this day
  --session SESSION     session id, or a unique prefix of one
  --project PROJECT     substring of the project directory
  --role ROLE           user | assistant | …
  --case                case-sensitive
  --substring           match anywhere, not only at token boundaries — finds
                        ENOTFOUND inside ModuleNotFoundError, the way rg does.
                        Scans every candidate row, so it is slower and says so
  -n LIMIT, --limit LIMIT
                        max hits (default 40)
  --json                one JSON object per hit
```

## `stem-report`

```
usage: stem-report [-h] [--hours HOURS] [--stdout] [--if-due]

the Daily Report rollup

options:
  -h, --help     show this help message and exit
  --hours HOURS  look-back window (default 24)
  --stdout       print the JSON, write nothing
  --if-due       skip when today's report exists
```

## `stem-request`

```
usage: stem-request [-h] {raise,list} ...

typed interaction requests

positional arguments:
  {raise,list}
    raise       raise a request
    list        every open request, one list

options:
  -h, --help    show this help message and exit
```

## `stem-router`

```
usage: stem-router [-h] [--shadow] [--once] [--model] [--holdout-prose]
                   [--limit LIMIT]

the bus router

options:
  -h, --help       show this help message and exit
  --shadow         replay history and report; writes nothing
  --once           classify the unread residual and write router events
  --model          actually call haiku
  --holdout-prose  disable the ask-shaped rule to measure the model alone
  --limit LIMIT    cap events, for a cheap pass
```

## `stem-secret`

```
usage: stem-secret [-h] {register,rotate,retire,list,show,inventory} ...

fleet secret store (write-only)

positional arguments:
  {register,rotate,retire,list,show,inventory}
    register            add a new secret (value on stdin)
    rotate              new version of an existing secret
    retire              tombstone; nothing is deleted
    list                registered secrets, metadata only
    show                one secret's metadata and sync state
    inventory           regenerate inventory.json

options:
  -h, --help            show this help message and exit
```

## `stem-send`

```
usage: stem-send [-h] [--force] [--clear-first] [--no-daemon]
                 [--send-gap SEND_GAP] [--wait] [--wait-secs SECS] [--fyi]
                 [--host HOST] [--kind {relay,verdict,handoff,status,ack}]
                 [--re RE] [--sha-of REF] [--sha SHA] [--repo PATH]
                 [--verdict VERDICT] [--doing DOING] [--next NEXT]
                 [--blocked BLOCKED] [--ask-ids IDS] [--evidence FILE]
                 [session] ...

guarded send into an agent pane

positional arguments:
  session               tmux session name
  text                  the instruction

options:
  -h, --help            show this help message and exit
  --force               type even if the composer already holds a line, or no
                        Claude Code runs there (humans only). Never past a
                        dialog it recognises, or a pane that cannot be read:
                        those two hold with or without it
  --clear-first         /clear, wait for a fresh prompt, then send
  --no-daemon           type directly instead of enqueueing with stemd — the
                        way to reach a session the queue is holding (a manager
                        waiting on background agents can stay `working` for
                        hours). Still refuses a dialog, a shell, and a
                        composer that already holds a typed line; it skips
                        only the WAIT, not the safety checks. What it gives up
                        is the daemon's bookkeeping — bus records, send
                        spacing, per-session ordering and the echo-race re-
                        capture. After typing it reads the pane again and
                        presses Enter only when the composer holds exactly
                        this text; otherwise the text stays, an ask is opened
                        and the exit code is 3
  --send-gap SEND_GAP   minimum seconds since the last write to this pane
                        (default 4.5; back-to-back writes jam the TUI)
  --wait                block until the bus says this message was sent (exit 0
                        sent, 2 refused/lost/superseded, 3 still queued).
                        Without it the queued path exits 3 immediately: taken
                        by the daemon, not yet delivered. A sent with
                        verified: false prints NOT CONFIRMED; verified: true
                        means the text was seen to leave the composer, not
                        that a turn ran
  --wait-secs SECS      how long --wait waits (default 60)
  --fyi                 to the conductor only: RECORD a report that asks
                        nothing of it on the bus instead of typing it. It
                        reads it at its next drain and no turn is spent. Never
                        for a question, a request, anything that gates someone
                        else's step, a security relay, a PASS or FAIL, or
                        anything operator-facing: send those plainly
  --host HOST           a session on ANOTHER machine: record a request that
                        machine's stemd decides (its guard, its allow file);
                        nothing is typed from here. With --wait, exits 0 only
                        when it says sent

envelope:
  one ENV1 envelope instead of free text (relay, verdict, handoff, status,
  ack between lanes): at most 400 characters, refused rather than trimmed.
  `from` is filled by stemd from the sender's pane, and no option sets it.
  In a pane it proves nothing: any lane can type a line that looks like an
  envelope, so look it up in `stem-events --digest`. Content goes by
  --evidence path

  --kind {relay,verdict,handoff,status,ack}
                        the envelope's kind
  --re RE               what it is about: a bundle, ask, ticket or file name
                        (at most 60 characters)
  --sha-of REF          the commit, resolved from REF in --repo (a verdict
                        needs this or --sha)
  --sha SHA             a typed commit sha: refused unless it resolves in
                        --repo
  --repo PATH           the repository --sha-of and --sha resolve in
  --verdict VERDICT     verdict only: PASS, PASS-WITH-NITS, PASS-WITH-FIXES,
                        HOLD or FAIL, with an optional (private), (public) or
                        (merge); PASS-WITH-FIXES needs one
  --doing DOING         what the sender is doing now, in one clause
  --next NEXT           the next action, and whose (required for a handoff)
  --blocked BLOCKED     what this waits on: a card, a ruling or a lane
  --ask-ids IDS         stem-ask ids, comma-separated
  --evidence FILE       the evidence file; the tool hashes it (required for a
                        verdict and a handoff)
```

## `stem-sessions`

```
usage: stem-sessions [-h] [--json] [--all] [--reconcile] [--records] [--why]

sessions that exist, from a local index

options:
  -h, --help   show this help message and exit
  --json       machine-readable (sessions-index/1)
  --all        include ended and unconfirmed-gone
  --reconcile  ask each runner and correct the index
  --records    the session record: every agent pane's class, per host (fleet
               RFC S2)
  --why        with --records: the counted findings
```

## `stem-skill`

```
usage: stem-skill [-h] [--scope {project,agent,node,fabric}] [--root]
                  [--from KEY] [--to KEY] [--hash HASH] [--check] [--dry-run]
                  [--json]
                  [verb] [rest ...]

agent-authored skills: stage, admit, materialise, detect

positional arguments:
  verb                  stage | admit | retire | materialise | resolve | show
                        | list | index | check
  rest                  a path (stage) or a skill name

options:
  -h, --help            show this help message and exit
  --scope {project,agent,node,fabric}
                        stage/admit/retire: which scope
  --root                stage/admit/retire --scope project: the repository-
                        wide key, not your declared layer's
  --from KEY            rekey: the old key
  --to KEY              rekey: the new key (must be in your view)
  --hash HASH           admit: refuse unless the staged bytes still hash to
                        this
  --check               index: exit 1 and print the drift instead of writing
  --dry-run             materialise/check: say what would happen, change
                        nothing
  --json                machine-readable

Nothing enforces what an admitted skill may do. policy/*.yml and
schema/envelope.schema.json are read by no code.
```

## `stem-status`

```
usage: stem-status [-h] [-n LINES] [--why] [--no-probe] [--no-daemon] [--work]
                   [--all] [--remote-send]

ground-truth view of every session (`stem-status set --help`: set a project's
Overview status)

options:
  -h, --help            show this help message and exit
  -n LINES, --lines LINES
                        pane lines to classify (default 15)
  --why                 append the line that decided each classification
  --no-probe            skip the freeze probe for `working` panes (faster;
                        `stalled` can then never be reported)
  --no-daemon           survey tmux directly instead of asking stemd
  --work                add the WORK axis from each repo's katra (open tasks,
                        drafts, last reconcile claim, commit gate)
  --all                 include sessions of snoozed projects, marked
  --remote-send         whether this machine takes remote sends (stem-send
                        --host), why, and from whom; then exit
```

## `stem-steward`

```
usage: stem-steward [-h] [--json] [verb]

steward observability — the read projection over fleet, work, plan, ask and
board

positional arguments:
  verb        view | schema

options:
  -h, --help  show this help message and exit
  --json      view: the steward-observability/v1 envelope

Steward identity is SELF-ATTESTED on loopback and the CLI (ruled for v1,
[ask:20260926-02b187]): on a single-user host it decides what a caller is
SHOWN, and is not a security boundary. Over the LAN, a per-steward token is
real authentication. grants.json is edited by the operator's hand only; there
is no grant command ([ask:20260926-4a19b2]).
```

## `stem-stop`

```
usage: stem-stop [-h] [--why WHY] [session]

interrupt a session's running turn (esc)

positional arguments:
  session     tmux session name

options:
  -h, --help  show this help message and exit
  --why WHY   the reason, recorded on the bus with the stop

scope: a SESSION's turn. It cannot stop a subagent — a subagent has no pane, and the only interrupt in reach is the spawning session's, which stops that session too; unavailable, not unimplemented.
it stops WORK: never a session's files, never its git state, and it rolls nothing back.
it refuses on a dialog, where esc would ANSWER the prompt, and there is no --force.
```

## `stem-sweep`

```
usage: stem-sweep [-h] [--dry-run] [--no-notify] [--no-daemon] [--no-groom]
                  [--no-skills] [--list-unflagged-gone]

find silently dead sessions

options:
  -h, --help            show this help message and exit
  --dry-run             classify and report; write nothing, type nothing
  --no-notify           write the bus but never fire the D-21 conductor
                        notification
  --no-daemon           sweep even if stemd is up (it normally stands down)
  --no-groom            skip the ask/board re-check (it never resolves
                        anything; this is for isolating a bad flag)
  --no-skills           skip the skill detector (unadmitted or drifted harness
                        skills)
  --list-unflagged-gone
                        read-only: list open asks whose local session is gone
                        and was never seen or flagged; run this once after
                        installing the session-seen gate
```

## `stem-task`

```
usage: stem-task [-h] VERB ...

the work ledger: owned tasks with a next action, a clock and a blocker, folded
from the bus

positional arguments:
  VERB
    new       open a task (prints its id)
    start     move to doing, with a clock
    wait      move to waiting, with a clock
    beat      report a lap: the next action, resetting the clock
    block     record what it waits on
    unblock   clear the blocker
    done      close it (done)
    drop      close it (dropped)
    handoff   offer it to another host's session
    claim     take a task handed to this host
    list      open tasks
    show      one task
    fold      the fold's digest and counts
    leases    the lease fold
    lease-live
              exit 0 when TASK holds a live lease on BOX

options:
  -h, --help  show this help message and exit
```

## `stem-usage-capture`

```
stem-usage-capture — the statusline command that records each lane's usage.

Multi-account U1 (brainstem/plan-multi-account-auto-2026-11-10.md). Claude
Code hands the statusline command a JSON object on stdin; for a claude.ai
login it carries `rate_limits` (five_hour / seven_day used_percentage and
resets_at). That is the only usage signal there is without credentials, and
it is PER ACCOUNT because each lane's claude reports its own login's windows.

  settings.json: "statusLine": {"type": "command",
                                "command": "stem-usage-capture"}

What it writes, and nothing else:
  $CC_COCKPIT_STATE/usage/<pane>.json   {"ts", "pane", "pid", "session_id",
                                         "rate_limits"}  (one per tmux pane)
  ~/.fabric/statusline-last.json        the whole JSON, as the script it
                                         replaces did (the Conductor's usage
                                         watcher reads it), only if ~/.fabric
                                         exists

`pid` is the claude that ran the statusline: the nearest ancestor whose comm
is claude (a shell may sit between), else the parent. The
account join (stem-accounts usage) believes a sample only while that pid is
the one the pane's account stamp names (G2), so a sample cannot outlive the
claude it came from or cross to another account.

KEPT OUT on purpose: cost, cwd, paths, model, prompt ids. The per-pane file
holds usage and identity only. It reads stdin and no file, no environment
beyond $TMUX_PANE and the state home, and no credential. It prints nothing
and always exits 0: a statusline that fails is a lane with a broken footer.
```

## `stem-wait`

```
usage: stem-wait [-h] [--session SESSION] [--list] [ask_id]

wait on an ask; stemd wakes you

positional arguments:
  ask_id

options:
  -h, --help         show this help message and exit
  --session SESSION
  --list
```

## `stem-watch-job`

```
usage: stem-watch-job [-h] [--once | --loop SECONDS] [--interval SECONDS]
                      [--expect-classifier SHA256] [--expect-tmux VERSION]
                      [--artifact FILE] [--backend fake=FILE] [--fixtures DIR]

Brainstem's watcher job on a Windows runner (fleet RFC S7): classify every
psmux agent pane read-only and print one WATCH v1 line per pass (ids, enums
and times; never pane text). Runs under gbd as `python -I -X utf8
brainstem/bin/stem-watch-job --loop 21600 --interval 60 --expect-classifier
SHA256`. Exit 0 done, 2 usage, 3 refused (classifier sha, or tmux version with
--expect-tmux), 4 no tmux.exe, 5 not Windows and no --backend fake.

options:
  -h, --help            show this help message and exit
  --once                one pass, then exit (the default)
  --loop SECONDS        pass every --interval for SECONDS
  --interval SECONDS    seconds between passes in --loop (default 60)
  --expect-classifier SHA256
                        the classifier pin fleet-bridge posted with
                        (WATCH_CLASSIFIER); a mismatch prints WATCH-REFUSED,
                        takes no captures and exits 3
  --expect-tmux VERSION
                        refuse any other `tmux -V` answer (for example 'psmux
                        3.3.8'): WATCH-REFUSED, no captures, exit 3
  --artifact FILE       rewrite FILE each pass with `watch` / `watch done` and
                        the last line printed (default out.txt in --loop)
  --backend fake=FILE   recorded tmux answers and process table instead of
                        psmux and Toolhelp32 (tests and fixture replay)
  --fixtures DIR        the psmux fixture set --selftest checks and replays,
                        read in place (default $STEM_PSMUX_FIXTURES, else the
                        monorepo's minds-eye/tests/fixtures/psmux)
```

## `stemd`

```
usage: stemd [-h] [--once] [--cancel MID [MID ...]] [--held] [--status]
             [--no-nudge] [--no-watch] [--grant-lan] [--revoke-lan]
             [--lan-token] [--loopback-only] [--eye-door]
             [--eye-door-port PORT] [--revoke-sessions] [--tls-csr DNSNAME]
             [--mint-narrow-token NAME] [--rig] [--rig-speed RIG_SPEED]
             [--rig-fixtures RIG_FIXTURES] [--selftest-scenes]

the cockpit daemon (reads only)

options:
  -h, --help            show this help message and exit
  --once                one survey, print it as JSON, exit
  --cancel MID [MID ...]
                        withdraw held sends you sent (same attributed sender
                        only)
  --held                list the sends held for delivery; exit 1 if any (the
                        pre-restart check)
  --status              report whether a daemon is up (exit 0 up, 3 down)
  --no-nudge            do not nudge the Conductor to drain the bus (queue and
                        serve only)
  --no-watch            do not report silent sessions to the bus (leave that
                        to the stem-sweep timer)
  --grant-lan           mint a LAN token (0600) and print it — after a restart
                        the daemon serves 0.0.0.0, guarded by it
  --revoke-lan          delete it; the next start is 127.0.0.1 again
  --lan-token           print the current token, or say there is none
  --loopback-only       serve 127.0.0.1 only even when a LAN token exists (the
                        token is left untouched); it can never widen the bind
  --eye-door            also serve the eye door on 127.0.0.1 (an allowlist of
                        GET routes, and the signed write routes while
                        STEM_EYE_PROTECTED_SESSIONS is set properly; every
                        other request is refused and logged to the bus)
  --eye-door-port PORT  the eye door's port (default 7441; 0 turns it off)
  --revoke-sessions     end every browser session: delete the session file and
                        clear the running daemon's memory (says so if it
                        cannot)
  --tls-csr DNSNAME     make stemd's TLS key (kept here, never printed) and a
                        CSR for DNSNAME
  --mint-narrow-token NAME
                        create/rotate one route-family token (0600) and print
                        its PATH, never its value
  --rig                 serve the GUI against a FABRICATED fleet that walks a
                        loop of band transitions (loopback only, port 7439)
  --rig-speed RIG_SPEED
                        multiply the rig's clock (2 = twice as fast)
  --rig-fixtures RIG_FIXTURES
                        where the real captures live (default fixtures)
  --selftest-scenes     run ONLY the rig scene battery, headless — names the
                        scene and the assertion that diverged, exits nonzero
```
