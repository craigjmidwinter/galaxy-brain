# The ssh verb door (`stem-door`)

`stem-door` lets another node read this node's panes and type into its sessions over ssh, with
one rule above all others: **an ssh key that reaches this node is never a shell.** The caller
sends a verb, not a command line. The door looks the verb up in a closed table, checks it against
files the caller cannot write, and runs every child as an argv list. Nothing it receives is ever
handed to a shell.

The client is `stem-door-call` ([Client](#client-stem-door-call), below). The rest of this page is the
server's contract.

## Enforcement, in order

1. **`authorized_keys`**: the key's line carries `restrict` (no pty, no forwarding of any kind,
   no agent, no X11, no `~/.ssh/rc`), `from=` (the caller's source addresses only) and a forced
   `command=`. Whatever the caller asks to run,
   sshd runs the door instead and puts the request in `SSH_ORIGINAL_COMMAND`.
2. **The forced command names the caller, its class and its `FROM`**, so a key cannot claim to be
   anyone else. `CLASS` is `read` (read verbs only) or `exec` (read verbs and `type`). The door
   checks the client address against `FROM` itself as well as sshd's `from=`, and refuses every
   call on a line whose forced command carries no `FROM` (below).
3. **`door-callers.json`** on this node lists, per caller, the verbs it may use and the sessions
   it may name. It, and `door-protected`, must be owner-only (below), or the door is off.
   It also names the list of the operator's own sessions, which `type` never types into
   ([below](#the-operators-own-sessions)).
4. **Rate limits** per caller, on allowed and on refused calls.
5. **Typing goes only through local `stem-send`**, so its dialog gate is still the guard: a pane
   showing a permission or choice prompt is never typed into (exit 5).

## Install

On the node that will be called (the target), as the account whose tmux server holds the
sessions:

```sh
# 1. the config, owner-only
export CC_COCKPIT_STATE=~/.cockpit            # or wherever this account's state home is
cat > "$CC_COCKPIT_STATE/door-callers.json" <<'EOF'
{
  "programs": {"tmux": "/opt/homebrew/bin/tmux",
               "stem-send": "/Users/you/workspace/galaxy-brain/brainstem/bin/stem-send"},
  "personal_sessions": "/Users/you/.cockpit/personal-sessions.json",
  "conductor": {"verbs": ["sessions", "pane", "panes", "type"], "sessions": ["loop-*", "demo"]},
  "watcher":   {"verbs": ["sessions", "panes"], "sessions": ["*"]}
}
EOF
chmod 600 "$CC_COCKPIT_STATE/door-callers.json"
printf 'conductor\npersonal\n' > "$CC_COCKPIT_STATE/door-protected"   # optional
chmod 600 "$CC_COCKPIT_STATE/door-protected"

# 2. one authorized_keys line per caller key (the caller's dedicated key, never its login key)
#    FROM: the address(es) the caller connects from, as this node's sshd sees them
brainstem/bin/stem-door --print-key-line conductor exec /path/to/conductor-door.pub 203.0.113.7 >> ~/.ssh/authorized_keys
```

`--print-key-line CALLER CLASS PUBKEYFILE FROM` prints exactly:

```
restrict,from="CIDR[,CIDR...]",command="/usr/bin/python3 -I <abs dir>/stem-door serve CALLER CLASS CIDR[,CIDR...]" <type> <base64> stem-door:CALLER
```

For example, `--print-key-line conductor exec conductor-door.pub 203.0.113.7` prints

```
restrict,from="203.0.113.7/32",command="/usr/bin/python3 -I /opt/gb/brainstem/bin/stem-door serve conductor exec 203.0.113.7/32" ssh-ed25519 AAAA... stem-door:conductor
```

- **`FROM` is required**: 1 to 16 comma-separated IPv4 or IPv6 addresses or networks, no spaces.
  Each is read with Python's `ipaddress.ip_network(strict=True)` and printed normalized: a bare
  address becomes `/32` or `/128` (`203.0.113.7` prints `203.0.113.7/32`), and a network with host
  bits set (`10.0.0.1/24`) is refused. Refused (exit 2, no line printed): an empty list or entry,
  more than 16 entries, anything that is not an address or network (sshd's `from=` also takes host
  name patterns, `*`, `?` and `!`; the door does not: a name is only as good as the DNS it is
  looked up in), an IPv6 zone (`%eth0`), and the catch-alls `0.0.0.0/0` and `::/0` along with any
  prefix shorter than `/8` (IPv4) or `/16` (IPv6): a key line must say where its caller connects
  from, not admit most of the address space. A stolen door key then works only from those addresses.

- **The same normalized `FROM` is the forced command's last argument**, and `serve` enforces it
  too (defence in depth: the door cannot read its own `authorized_keys` options, so it carries its
  own copy). It holds only `0-9 a-f : . / ,`, so it needs no shell quoting. `serve`, right after
  checking `CALLER` and `CLASS` and before the config is read or the request parsed, refuses with
  exit 3 and an audit line with a `rule`:
  - `no-from`: the forced command has no `FROM` (`serve CALLER CLASS`, as printed before `from=`
    existed). **Such a line is void**: every call on it is refused, and the message says to
    re-print the line with `--print-key-line`.
  - `bad-from`: the `FROM` fails the rules above, or is not in the normalized form
    `--print-key-line` prints (a hand-edited line).
  - `no-client-address`: no client address. It is the first field of `SSH_CONNECTION` (of
    `SSH_CLIENT` only when `SSH_CONNECTION` is absent), and must be a plain IPv4 or IPv6 address.
  - `not-from`: the client address is in none of the `FROM` networks. An IPv4-mapped IPv6 client
    (`::ffff:203.0.113.7`) is also checked as its IPv4 form.

- `<abs dir>` is the real path of the `stem-door` being run. sshd hands the forced command to the
  account's shell, so the path must need no quoting: `--print-key-line` refuses (exit 2) a path
  with anything but letters, digits and `/ . _ + @ -`.
- `-I` (isolated mode) ignores `PYTHON*` variables, the user site directory and the current
  directory. The door finds its sibling modules from its own path.
- The key's own comment is replaced by `stem-door:CALLER`. `PUBKEYFILE` must hold **exactly one**
  public key: every non-empty line not starting with `#` counts, and more than one is refused
  (exit 2), as is a key that already carries options or is not a public key at all.
- `CALLER` matches `^[a-z0-9][a-z0-9-]{0,31}$`.

The state home is `$CC_COCKPIT_STATE`, else `~/.cockpit`. Under a forced command sshd sets no
such variable, so the door reads `~/.cockpit` unless the account's environment says otherwise.
**Do not let sshd accept `CC_COCKPIT_STATE` from the client** (`AcceptEnv` must not list it, and
`PermitUserEnvironment` stays off): a caller that chose the state home would choose its own
allow-list.

## Config files (under the state home)

| file | written by | content |
|---|---|---|
| `door-callers.json` | the node's operator | `{"programs": {"tmux": ABS, "stem-send": ABS}, "personal_sessions": ABS, CALLER: {"verbs": [...], "sessions": [globs]}}` |
| `door-protected` | the node's operator (optional) | one session name per line; blank lines and `#` lines ignored. Never typed into |
| `door-rate.json` | the door | `{CALLER: {"read": [t...], "exec": [t...], "refused": [t...], "over": [t...]}}`, the counted calls still inside a window |
| `door.log` | the door | the audit log, one JSON line per call |
| `door.lock` | the door | the `flock` both of the above are written under |

**Modes.** `door-callers.json` and `door-protected` must be regular files (not symlinks) owned by
this account with no group or other bits (0600). Anything else turns the door **off**: every call
exits 3 and says which file and why. A missing `door-callers.json` is "off" too; a missing
`door-protected` means nothing is protected. The door creates its own three files 0600.

**`programs`.** Under a forced command `PATH` is minimal (on the macOS laptop it does not hold
Homebrew's tmux), so the door never looks a program up on `PATH`. `programs.tmux` and
`programs.stem-send` are absolute paths to existing executable files, or the door is off. The
door also hands its `tmux` to the `stem-send` child (`COCKPIT_TMUX`).

**Children.** `stem-send` runs as `<the door's python> -I <programs.stem-send>`, so it must be the
Python script itself, not a shell wrapper, and its shebang is not used. It, `tmux` and `ps` get only
`HOME`, `USER`, `LOGNAME`, `LANG`, `LC_*`, `TMUX_TMPDIR` and `CC_COCKPIT_STATE` (each if set),
`PATH=/usr/bin:/bin` and `COCKPIT_TMUX`. Every `PYTHON*`, `LD_*` and other variable is dropped.
The door cannot undo what the account's shell did before it started: keep sshd from accepting
`PYTHON*` and `LD_*` from the client too.

**Callers.** A top-level key other than `programs` and `personal_sessions` that matches the caller pattern and holds
`verbs` (list of strings) and `sessions` (list of `fnmatch` globs, case-sensitive) is a caller.
An entry of any other shape is ignored, so that caller is refused. A verb listed that is not in
the table below is ignored. `programs` and `personal_sessions` can never be a caller's name.

### The operator's own sessions

`type` never types into a session on the operator's personal list, and types into nothing at all when it cannot read
that list. The key `personal_sessions` in `door-callers.json` is the absolute path of the list: the same JSON file stemd reads,
`{"sessions": [{"host": ..., "session": ...}]}`. When there is nothing to protect, name a file that says `{"sessions": []}`:
there is no word for "no list".

The entries of every host count, and names are compared whole, without regard to letter case. Every `type` is refused when the
file is missing, a symlink, another user's, writable by group or other, over 64 KiB, not JSON or nested too deep, when it has no
`sessions` list or names one key twice, and when an entry names no session or has a name with a space around it or a character
that cannot be seen in it. Remote send, mid-turn sends and the eye read the list by the same rules.

Without the key, or with any other value, every `type` is refused (exit 3) and the message says what to add. It has to be
said here because sshd starts the door: `$STEM_PERSONAL_SESSIONS` in stemd's service is not in the door's environment, so
the door could not tell "no list" from "a list nobody told it about". Name the file stemd uses, so that the two never
disagree.

The list is read on every call, before stdin is, and does not depend on stemd running. The caller is told neither the path
nor any name on the list; the audit line's `rule` says which case it was. `sessions`, `pane` and `panes` neither need the
key nor look at the list: what a caller may read is its `sessions` globs.

## The request

The ssh command string is split on **single spaces**. The first token is the verb, compared as is.
The rest are arguments, each **percent-decoded** (`%20` is a space, `%3B` a `;`). The whole
string must be printable ASCII and at most 8192 bytes, two spaces in a row (an empty token) are
refused, there are at most 6 arguments, and each is at most 256 bytes of printable ASCII after
decoding. Anything else exits 2. A session name must match `^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$`
(tmux itself turns `.` and `:` into `_`; a leading `-` could read as an option): a glob or a
target (`demo:1`, `demo.0`) is not a session name.

Arguments are bytes, never syntax: `;`, backticks, `$(` and `|` are carried as literal characters
into an argv element or refused, and no shell is ever invoked.

## Verbs

| verb | class | output |
|---|---|---|
| `sessions` | read, exec | one JSON list of `{"name", "attached", "windows"}` from `tmux list-sessions -F`, only the sessions the caller's globs match |
| `pane SESSION [N]` | read, exec | the last N rows (default 40, 1..200) of the session's active pane: `tmux capture-pane -p -t =SESSION: -S -N`, trailing blank rows dropped |
| `panes` | read, exec | one JSON object per pane of a matched session, in the worker-panes v0 wire format (`_stem_workerpanes`): `session, session_created, window, pane, pane_id, pane_pid, cmd, dead, claude, activity_ts, lines, lines_esc` (30 rows each; `lines_esc` keeps the escapes), then `{"complete": true}`. A pane that vanished mid-pass makes it `{"complete": false}` and exit 1. No `vm`: the caller adds the host it asked |
| `type SESSION` | exec only | stdin is the text. Runs `stem-send SESSION "[via door: CALLER] TEXT"` (one argv element) and prints its one-line result |

`type`'s text: at most 16384 bytes, UTF-8, trailing newlines dropped, not empty, and **no control
characters** (C0, DEL, C1). A typed newline is Enter and a typed ESC interrupts; either would act
on the pane after `stem-send` had checked it, so a multi-line text is refused (exit 2) rather
than typed.

Nor any character whose Unicode category (Python's `unicodedata.category`) is **`Cf`** (format:
bidi embeddings, overrides and isolates U+202A..202E and U+2066..2069, zero-width characters
U+200B..200F and U+2060..2064, the BOM U+FEFF, the soft hyphen U+00AD, tag characters
U+E0001..E007F, ...), **`Co`** (private use), **`Cn`** (unassigned, per the door's Python), or
**`Zl`/`Zp`** (U+2028, U+2029: a line break that is not a newline). They reach the agent's
composer with no visible trace, so a human reading the pane would not see what the agent read.
Such a text is refused (exit 2, nothing typed, an audit line as for any refusal) before `stem-send`
runs.

Some invisible characters are outside those categories and are refused the same way: the variation
selectors **U+E0100..E01EF** and the Mongolian ones U+180B..180D and U+180F, the combining grapheme
joiner U+034F, the Khmer inherent vowels U+17B4/17B5, and the Hangul fillers U+115F, U+1160, U+3164
and U+FFA0. A variation selector **U+FE00..FE0F** is taken only singly, directly after a character
that is not a mark (category `M*`, which includes the selectors): at the start, after a combining
mark or after another selector it is refused. A run of selectors can carry any bytes a terminal does
not show and a model still reads. One selector after each visible character remains possible, so a
long visible text can still carry a few hidden bits per character.

A run is refused too. At most **4** characters in a row may be combining marks (`Mn`, `Mc`, `Me`,
the selectors U+FE00..FE0F included) or Hangul vowel or trailing jamo (U+1161..11FF, U+D7B0..D7C6,
U+D7CB..D7FB), counted together; and at most 4 in a row may be Hangul leading jamo (U+1100..115E,
U+A960..A97C). tmux 3.4 keeps only 21 bytes in a cell: a longer stack loses its tail from the pane
but reaches the composer whole. Decomposed Vietnamese and Korean, pointed Hebrew, Tibetan stacks,
Devanagari, Thai and vowelled Arabic pass; a rare text stacking five or more is refused. What
remains: up to 4 marks on each visible character can still carry a small number of hidden bits.

Ordinary non-ASCII text (accents, CJK, emoji with a presentation selector or a skin tone) is typed
as is; the braille blank U+2800 is a visible cell and passes. Emoji joined with U+200D (a `Cf`
character) are refused. `stem-door-call` applies the same rule before it runs any ssh.

### Known limits

- **Mongolian free variation selectors are refused.** Mongolian text that uses the free variation
  selectors U+180B..180D or U+180F is refused (exit 2), as are the other default-ignorable
  characters above. This is deliberate: in a terminal they are invisible, so they could carry
  text a human reading the pane does not see. The same word without the selector is typed. This
  will be relaxed only if a real caller needs it, and then only as a narrow allow of U+180B..180F
  immediately after a Mongolian letter (U+1820..1878, U+1880..18AA), in both the door and
  `stem-door-call`. Both selftests pin the limit, so any relaxation is a visible test change.

`claude` is whether a process named `claude` is `pane_pid` or a descendant of it: a `/proc` walk
on Linux, one `/bin/ps -axo pid=,ppid=,comm=` per call and a walk of it on macOS, `false`
elsewhere (`_stem_hostrecords.agent_under`'s walk, capped at 200 processes).

## Checks, in order

1. `CALLER` and `CLASS` from the forced command are valid, else 2.
2. The forced command carries a valid, normalized `FROM` and the client address is inside it, else 3
   (see [Install](#install)).
3. The config loads (modes, owner, JSON, `programs`), else 3.
4. `SSH_ORIGINAL_COMMAND` is present and parses (above), else 2.
5. The caller is in `door-callers.json`; the verb is in the table and in the caller's `verbs`;
   an exec verb needs class `exec`. Else 3.
6. The rate limit, else 7. A call refused before this point, or by this limit, is not counted in the
   verb's bucket; every refused call is counted in the refusal bucket (below).
7. The verb's arguments, else 2; a named session matches one of the caller's globs, else 3; for
   `type`, the session is not in `door-protected`, and the personal list was read and does not hold it, else 3.
8. For `type`, the text (above), else 2. Then `stem-send`.

## Rate limits

Per caller, counted in `door-rate.json` under the lock: **read verbs 30 a minute and 1800 an
hour; exec verbs 10 a minute and 100 an hour.** Over either: exit 7. The two buckets are separate.

**Refused calls** (any call that ends 2, 3 or 7) are also counted per caller: **60 a minute and 600
an hour.** Past that the call exits 7 whatever it would have exited, and only the first such call in
each minute gets an audit line (marked `over_refusal_limit`), so a key holder cannot grow `door.log`
at the rate it can connect. Allowed calls are not affected.

**`type` stdin** must be complete (closed) within **10 seconds**, else exit 2; the door reads at most
16385 bytes of it.

## Client: `stem-door-call`

```sh
stem-door-call HOST VERB [ARG...]       # one call; stdin is the text for `type`
stem-door-call --poll HOST [HOST...]    # `panes` on each host, one worker-panes v0 stream
stem-door-call                          # --poll every host in doors.json
```

Targets are in `$CC_COCKPIT_STATE/doors.json`, 0600 and yours, or the client refuses (exit 3):

```json
{"vm1": {"ssh_host": "vm1.example", "user": "door", "port": 22,
         "key": "/abs/door_ed25519", "known_hosts": "/abs/door_known_hosts"}}
```

`HOST` is `[a-z0-9][a-z0-9-]{0,39}`, `port` is optional, and the two paths are absolute with no
spaces. The host key must already be in `known_hosts`.

- **`type`** first reads all of stdin and refuses it (exit 2, no ssh) if the door would refuse
  its characters (above), if it is over 16384 bytes, if it is not UTF-8, or if stdin is not closed
  within 10 seconds.
  Then it runs `pane SESSION` and sends nothing if the pane shows a dialog (exit 5) or
  cannot be read, so the caller also needs `pane` in its `verbs`, and each `type` counts one read.
- **Backoff.** An ssh exit status of 255 writes `$CC_COCKPIT_STATE/door-backoff/HOST`; for 900 s
  every call for that host exits 8 without running ssh. Delete the file to try sooner.
- **Exit status** is the door's (below), or 8 (backoff) or 255 (ssh failed).
- **`--poll`** caps each host at 30 s, and gives ssh 20 s (`ConnectTimeout`) for the connect and
  handshake where a single call gives it 8 s. ssh exits 255 when that expires, and a 255 starts
  the backoff, so on a busy host the short limit turned one slow handshake into 15 minutes with
  the host dark. Nothing is retried. Each pane record gets `vm` and `host`, then
  `{"vm": HOST, "complete": true}`. A failed host prints `unreachable` and `complete: false`; one
  that returned rows and then failed prints the rows, `partial` and `complete: false`. A host in
  backoff is not tried, and its `unreachable` line says so with `"backoff": true`. The sweep's
  adapter does not count that pass as a try toward `host-unreachable`.

**As the sweep's poller.** `stem-sweep` runs the program `STEM_WORKER_PANES` names with no
arguments, and only if it and its directory are owner-only. Install a copy (again after an update):

```sh
install -d -m 700 ~/.cockpit/poller
install -m 700 brainstem/bin/stem-door-call ~/.cockpit/poller/
# STEM_WORKER_PANES=$HOME/.cockpit/poller/stem-door-call
```

The sweep passes the program no `CC_COCKPIT_STATE`, so the copy reads `~/.cockpit/doors.json`.
The copy polls; `type` needs the checkout.

## Exit codes

| code | meaning |
|---|---|
| 0 | done |
| 1 | failed: tmux failed (no server, no such session), a `panes` pass was incomplete, or `stem-send` exited with anything but 0 or 2 (its 3, "queued, not yet confirmed", is a 1 here: the text is not confirmed in the pane) |
| 2 | bad request: no `SSH_ORIGINAL_COMMAND`, a malformed command or argument, a bad session name, a payload over 16384 bytes, not complete within 10 s, not UTF-8, empty, or carrying a control, format, private-use, unassigned or line-separator character; `--print-key-line`: a bad `FROM` or a `PUBKEYFILE` that is not exactly one key |
| 3 | refused: the key line's forced command has no `FROM` (re-print it), its `FROM` is malformed, there is no client address or it is outside `FROM`, the door is off, the caller is unknown, the verb is not allowed (or needs class `exec`), the session does not match, the session is protected or on the personal list, or (`type` only) the personal list is not named, missing or not trusted |
| 5 | `stem-send` refused: the pane is unsafe to type into (a dialog, or no agent in it) |
| 7 | rate limit (a verb bucket, or the refusal limit) |

## Audit

Every call, refused or not, appends one JSON line to `door.log` (when the state home exists;
past the refusal limit, one a minute), in one write under the lock:

```json
{"at": "2026-12-22T14:48:54Z", "bytes": 2, "caller": "conductor", "class": "exec", "rc": 0, "session": "demo", "sha256": "…", "verb": "type"}
```

`verb` is the verb when it is in the table, else `"unknown"` (the caller's string is not
recorded). `session` is set only once it has passed the name check. `rule` (`no-from`, `bad-from`,
`no-client-address`, `not-from`) appears on a call refused by the `FROM` check, and `personal-session`, `personal-list-unset`,
or `personal-list-unreadable` on a `type` refused by the personal list. `sha256` and `bytes` are of
the `type` text as received and appear only for `type` calls that got that far. **Never the text,
never pane content.**

## Out of scope

- The home dispatcher's `kill`, `put`, `mkdir`, `rm`, `git` and `cat` verbs (file verbs are a
  separate decision; see `PARITY.md`).
- Windows: `SSH_ORIGINAL_COMMAND` under Windows OpenSSH is a later story. On Windows the door is
  off (exit 3) and its selftest is skipped.
- Bus events: the door writes none. `door.log` is its whole record.
- Backoff on ssh failures and the dialog pre-check before `type` are the client's
  (`stem-door-call`).

## Testing

`stem-door --selftest` runs the door as sshd would (`python3 -I … serve CALLER CLASS FROM`, with `SSH_CONNECTION` set) against a
scratch state home, a fake tmux and a fake `stem-send` at absolute paths, with decoy programs on
`PATH` that fail the test if ever run.
