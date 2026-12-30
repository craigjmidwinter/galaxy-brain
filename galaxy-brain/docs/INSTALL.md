# Install — Galaxy Brain, per target

The operator's requirement, verbatim: **"something I can install on all the targets easily."** This
is that, plus the part that makes it honest — what the installer refuses to do, and what is
left for a human afterwards.

Authority: `docs/CONTRACT.md` §13 is the interface; this file describes what it specifies and
why. Where the two disagree, the contract wins and this file is wrong. D-numbers cite
`notes/PLAN.md`; measured facts cite `notes/PROPOSALS-OQ1-3.md` §0 and were probed read-only on
2026-08-17 unless a later date is given.

**On the names in the captured output below.** Some captures predate the 2026-08-21 CLI
rename and show `fabric`/`fabricd`; the binaries are `gb`/`gbd` today. **Read `fabric` as
`gb` and `fabricd` as `gbd` throughout** — typing the old name gets you a
`command not found`. The captures are quoted unedited because editing measured output to
match a later build is how a document starts lying about what it measured. Two of those
lines also predate the 2026-08-17 transport ruling and say `<tailnet-addr>`; today's
`gb preflight` says `<lan-addr>` (CONTRACT §16.1). The state directory did **not** rename —
`~/.fabric` is still `~/.fabric`.

**Transport, stated first because the rest of the document assumes it (CONTRACT §16.1,
SETTLED 2026-08-17).** Galaxy Brain's network **is your trusted LAN.** Every `gbd` binds a LAN
address it has declared in a `trusted-networks` file; peers reach each other directly over the
LAN, gated by a per-node bearer credential (`gb peer-token create`/`accept`; the older shared token only while the
legacy switch is on); the bind guard refuses any globally-routable or
unspecified address unconditionally, with no override flag. The installer sets up no tailnet,
no VPN and no rendezvous host, and it starts no link. Roaming in from outside the
LAN is **your own WireGuard** into it — Galaxy Brain neither installs nor manages that; reach
the LAN however you already do.

**Links between machines.** Use `gb link` with an ssh tunnel today: `gb link add PEER --mode ssh-tunnel` declares it (with `--ssh` and `--forward`), then `keygen`, `trust-host`, `up` and `status`; point each peer's address at the loopback end. Install the printed `authorized_keys` line in a dedicated tunnel account on the far machine, or set `AllowStreamLocalForwarding no` for that account in its sshd (a `Match User` block): no key option stops unix-socket forwarding. A WireGuard or Tailscale link you set up yourself also works. Pinned TLS is designed (`galaxy-brain/docs/notes/DESIGN-link-auth-2026-12-22.md`) and not built. Plain HTTP over the LAN is not recommended. **Known issue, under repair ([SECURITY.md](../../SECURITY.md)):** a machine sends its credential before it has authenticated who answered at a peer's address, so do not treat the LAN as a security boundary.

Two earlier transport designs — a Tailscale/tailnet model and
an SSH-reverse-tunnel-to-host-a model — were considered and superseded before this ruling;
they are not current (a `gb link` tunnel is not the second one: there is no rendezvous host) and nothing below describes them as instructions. History, if you want
it: `docs/CONTRACT.md` §16.1-OLD and §16.1-SSH.

**State of the world.** The installer, the service definitions and `gb preflight` exist and
were verified against real hardware: the **first proof ran green on 2026-08-17** — a laptop
(conductor) and a Proxmox VM (runner `host-e`) on a flat home LAN, a job posted on the
laptop, claimed and executed on the VM, its result federated back (`docs/QUICKSTART.md` has
the full captured transcript). Host-a, an earlier candidate second host, is **deferred** —
it may join later as a WireGuard client into the LAN, but it is not part of the current install
path and any mention of it below is historical.

---

## 1. What the installer does, and what it will not do

`install/install.sh` (darwin, linux) and the Windows installers:

| Does | Deliberately does not |
|---|---|
| detect the platform, refuse a fourth one | install anything from the network — no `curl \| sh`, no package manager, no `sudo` |
| verify python ≥ 3.8 and **refuse 3.7 or lower** | install python for you |
| copy the tree to `~/.local/lib/galaxybrain` | write outside `~/.local` and the service directory |
| symlink `gbd`, `gb` and `fab` into `~/.local/bin` (and `gb-mcp`, when the tree has it) | edit your `PATH` (it warns instead) |
| create `$GB_STATE` at 0700 | touch anything *inside* it |
| write the launchd plist / systemd `--user` unit | load, enable, or start it |
| run `gb preflight` and print every finding | fix a finding |
| — | declare your LAN in `trusted-networks`, or set up WireGuard for roaming — that is yours (CONTRACT §16.1) |
| — | install **node** (`claude` bundles its own runtime; measured: absent on PATH on a target box and `claude` ran fine) |
| — | admit a peer (C-6) or place credentials (C-5). See §10. |

**Why it does not start the service.** A runner that cannot resolve a bindable address must
stay **down and visible**, not flap. `transport.resolve_bind` raises `BindRefused` for any
globally-routable or unspecified address — loopback always works, and a declared
`trusted-networks` CIDR is what lets it bind a real LAN address — so on a machine with no
declared LAN and no loopback override the daemon exits nonzero every time it is started, which
is correct. Starting it from the installer would turn a clear preflight finding into a restart
loop. Read preflight, fix what it names, then start it by hand (§7).

**Idempotent.** Running the installer twice is safe: the code directory is replaced by a
staged swap (so a module deleted upstream does not survive as an importable ghost), symlinks
are relinked with `ln -sfn`, the service definition is rewritten, and nothing under
`$GB_STATE` is read or written except a `chmod 700` on the directory itself.

---

## 2. Layout after an install

```
~/.local/lib/galaxybrain/        the installed tree — a mirror of the repo's layout
  galaxybrain/                     the python package (stdlib only, 3.8 compatible)
  bin/gbd  bin/gb  bin/fab         the daemon, the CLI and the TUI (bin/gb-mcp too, the MCP read tools)
  docs/  install/  README.md       this documentation, and the installer that placed it
  .install-stamps/<bin>            one file per installed binary: the commit and branch it came from, when, and from which checkout (`commit=`, `branch=`, `installed_at=`, `source=`);
                                   the installer reads them to refuse a regression (`--force` overrides) and for `--only`
~/.local/bin/gbd                 -> <prefix>/lib/galaxybrain/bin/gbd     (an ABSOLUTE link, measured 2026-11-30)
~/.local/bin/gb, fab, gb-mcp     -> the same directory's bin/gb, bin/fab, bin/gb-mcp

$GB_STATE (default ~/.fabric, mode 0700 — the directory name predates the rename and is
           unchanged: it is live state on every deployed machine)   NOT created or modified
                                  by content
  peer/{key,pub,fingerprint}   this machine's identity. key is 0600 and never leaves.
  token                        LEGACY shared bearer token, 0600, 32 random bytes hex; honoured
                               only while legacy-token-ok exists, deleted when the
                               per-node migration finishes (auto-join R1)
  legacy-token-ok              present = the shared token is still honoured, in and out
  projects/<id>/{fabric.yml,record.json}
                               CONDUCTOR, written by `gb project register` (0600): the pinned copy of a
                               project file and the record holding its sha256 (CLI.md §16b)
  projects-work/<project>/<name>
                               RUNNER: a project's working copy, a git clone made by `gb project open`;
                               remove it with `gb project evict`, which refuses while work is unsaved
  cloud.json                   the OFF-by-default switch AND the whole configuration of `gb cloud` (a regular file you own, not group- or other-writable; every field required, no credential in it): see docs/CLOUD.md
  cloud-ledger.json            what `gb cloud` created and spent (0600, written by `gb cloud`)
  cloud-joins.json             0600, one record per `gb cloud create --join` machine (name, fingerprint, tunnel): what `destroy`/`reap`/`kill` revoke first; dropped only when revoked
  cloud-joins.lock             the lock `gb cloud create --join` holds across its check-then-admit (empty, 0600)
  cloud-tunnel-*.sock          the ssh control socket of a joined machine's one tunnel (removed when it closes)
  loopback-trusted             present = loopback is the conductor on every route. OPT-IN, absent
                               by default: loopback confers no identity (API.md §3). A regular
                               file you own, mode 0600; never on a forwarded or LAN-bound node
  legacy-switch.init           0600, one-shot marker {via, ts}: the legacy switch was decided
                               once (upgrade, fresh, or by hand) and is never auto-created
                               again; via=upgrade starts the 14-day sunset clock
                               (a hand switch-off keeps it as upgrade_ts)
  legacy-switch.failed         when legacy-switch-failed last went on the bus (once a day)
  legacy-switch.lock           the lock every change to the legacy switch holds (empty)
  legacy-switch.init.corrupt-* a corrupt marker set aside; kept 7 days for diagnosis, then swept
  token.retired                0600, sha256 of the shared token, written at switch-off so the
                               retired token is still refused by name (legacy-auth-refused)
  peer-tokens                  0600, per-node INBOUND credentials: one sha256 hash per peer,
                               with its role (runner|conductor). Hashes only, never a secret
  peer-tokens.revoked          0600, tombstones of revoked/replaced hashes (refused as reuse)
  eye-devices                  0600 JSON lines, one per eye device: its name, the sha256 of its
                               token (a digest only, never a secret), scopes and expiry.
                               Written only by `gb peer-token accept-device` / `revoke`, by
                               atomic rename; refused whole if group/other bits or another owner
  eye-devices.tombstones       0600 JSON lines, digests of revoked or rotated devices; a digest
                               here is refused even if put back in eye-devices
  eye-devices.lock             the lock every change to the device store holds (empty, 0600).
                               Safe to delete when no `gb peer-token` is running
  eye-last-seen.json           0600, when each eye device was last accepted (at most once a
                               minute per device); no digests
  peer-creds/                  0600 files, the secret THIS machine presents to each peer,
                               named SHA256-<url-safe fingerprint>. Born here, never sent
  auth-stats.json              per-peer last per-node success + legacy hits (the switch-off)
  trusted-networks             CIDRs this machine may bind and send the token to (CONTRACT §16.1)
  admitted-peers               "<fingerprint> <name>" per line — operator-edited (C-6)
  runners                      "<fingerprint> <name> <k=v,k=v>" — operator-verified (D-20)
  runner.env                   0600, KEY=value, third-party tokens (C-5)
  lane-policy.json             lane placement policy (conductor only, operator-written, 0600; absent =
                               `gb lane up` refuses). Example: examples/lane-policy.example.json
  lane-facts.json              0600, this runner's last lane observations and where its current pass
                               over the working copies stands. Safe to delete: every lane reports again
  lane-drift.json              (conductor) the drift `gb lane inventory --emit` last saw, so each (lane,
                               class) is put on the bus once until it clears
  disk-floor                   bytes (operator-written); below this much free space on this volume the runner
                               refuses new jobs, reason disk-floor. Absent = no floor
  jobs-keep-days               NOT READ. Job archiving is the gbd start flag --jobs-keep-days N (CLI.md
                               §17): not under the state home and not in any file gb reads. The daemon's
                               argv is set by the operator's service unit, and a change there takes
                               effect only when gbd restarts. A file left here is ignored
  jobs-archive-last            when the runner last archived jobs (epoch seconds); it can only delay
                               the next daily run, never start one
  secrets/                     0700, `gb secret`: one secret per 0600 file, <name>.expose beside it (the projects
                               that may receive it) and .receipts.log (puts and removals, never values)
  clearances/                  one empty 0600 file per grant clearance a consumer has claimed (single use).
                               An `eye-act` claim is kept beside the bus file instead: `clearances/` in
                               the directory events.jsonl is in. Do not empty it: a claim file is what
                               stops a clearance, good for at most an hour, from being used twice
  secret-known                 operator-written, optional: `<glob>  # reason` lines `gb secret drift` accepts
  secret-mirror.json           0600, operator-written, optional: where `gb secret mirror` sends ciphertext.
                               Absent = the mirror is off
  keyadmin-door.json           optional {"argv": [...]}: replaces the command `gb keys` runs for the key-admin door
  runner-name                  this host's PINNED canonical name (see "Runner identity" below)
  remote-send-off              present = remote send is OFF on this machine (anything at that name). On the
                               CONDUCTOR it is the fleet kill switch. It wins over remote-send-intake
                               (brainstem's docs/REMOTE-SEND.md)
  remote-send-intake           operator-created on a RUNNER: present (a regular file, not a symlink) = this runner
                               takes in remote-send requests its pinned conductor signed, over its per-node link.
                               Absent by default, so nothing is taken in. The runner's brainstem must also list
                               the conductor in send-hosts before anything is typed. (Read only while
                               REMOTE_SEND_DEFAULT_ON is False, as in this build; a default-on build, which waits
                               on the operator, ignores it). Supported only with conductor.json pointing at
                               the loopback end of an ssh tunnel: `gb preflight` fails remote-send when it is on
                               over a LAN link
  remote-send-fleet-off        machine-written on a RUNNER: the conductor's last bus answer did not say remote
                               send is on (its kill switch), or said it without the conductor's signed proof.
                               Removed only on that proof. Safe to delete; it comes back if it still applies
  remote-send-kill-epoch       machine-written, one number: the last second the conductor's kill was on (the
                               conductor writes its own; a runner copies the value from the conductor's signed
                               proof). A request signed at or before it is never taken in or typed
  remote-send-intake-seen      machine-written on a RUNNER, 0600: the request ids its intake has decided (taken
                               in, or stopped by a switch), newest 20000. Deleting it lets a stopped request
                               younger than 300 s be read again: leave it
  remote-send-texts/           0700: the text of each remote-send request, one owner-only file per request id,
                               kept only while the request is fresh (it never travels on a bus)
  exec-seen                    0600, machine-written: "<sha256 of a signed payload> <signed ts>" per line, the signed
                               session requests this runner already decided (the replay guard; entries older than
                               the 15-minute freshness window drop out; an entry still inside it is never dropped:
                               at 4096 live entries a new session request is refused, `seen-set-full`). Every write
                               holds exec-seen.lock (no content). Safe to delete only with gbd stopped
  signature-refusals           0600, machine-written JSON: when each (kind, reason) of refused line last went to the
                               bus and the running total then, so a gbd restart does not re-arm the one-line-per-10-min
                               limit on refusals of unverified (and stale session) lines. Safe to delete
  runner-addresses.json        CONDUCTOR ONLY: where each runner says it is, keyed by
                               fingerprint — reported addresses, the source address, and the
                               one that last answered. Machine-written overlay on the runners
                               `host=` labels, never an edit to them; safe to delete
                               (galaxybrain/addresses.py)
  jobs/                        claims, child records, done records, logs, worktrees
  jobs-archive/                finished jobs' records moved out of jobs/ by `gb jobs archive`
                               (same file names, flat), plus manifest.jsonl, one line per job
                               moved or restored. Only created when someone archives; gbd
                               still answers /api/jobs/<id> from here. `gb jobs unarchive`
                               puts records back (galaxybrain/jobarchive.py, CLI.md §5a)
  job-bodies/                  CONDUCTOR ONLY, 0700: large COMMAND argvs moved off the bus
                               (<sha256>.json, 0600) and one <sha256>.<job_id>.ref per job.
                               Pruned 7 days after every referencing job ends; never hand-edit
                               — a changed body is refused by the runner (galaxybrain/jobbodies.py)
  federation/, peers/          byte-offset cursors
  links/                       `gb link`: one <peer>.json declaration, key, pid, log and backoff per link, the
                               pinned known_hosts, and watch.json (`gb link watch`'s state)
  observed.json                the census of plain-tmux agent sessions this node did NOT
                               create. Overwritten each poll, never appended — pure poll
                               state, not a record (galaxybrain/observed.py)
  envelopes/                   the admission envelopes themselves — one file per project,
                               naming which session subjects may post, which operator-authored
                               operations they may ask for, and the budget that bounds them
                               (CONTRACT §4.1, galaxybrain/envelope.py). This is the directory
                               to read or edit to change what a session is allowed to do; on a
                               single-UID deployment it is a cooperative bound and an audit
                               trail, not a security boundary
  admission.lock               the admission envelope's cross-process lock, so two sessions
                               cannot spend the same budget concurrently (submit.py)
  fab-workspace.json           `fab`'s saved panel layout, so a workspace survives a restart.
                               Written only by the TUI; deleting it loses an arrangement, not
                               any fabric state (galaxybrain/tui/workspace.py)
  fab-pins                     `fab`'s pinned rows — a note to self, NEVER a bus fact, so a
                               pin means nothing to any other machine. No extension by
                               design: it is a plain newline-delimited list, bounded at
                               MAX_PINS (galaxybrain/tui/pins.py)
  fab-index.json               `fab`'s bus index: the fold's accumulators and the byte offset
                               they cover, so `fab` folds only what was appended since its last
                               run. Created BESIDE whichever bus it folded (on a conductor, next
                               to ~/.cockpit/events.jsonl), 0600, JSON. Safe to delete: the next
                               `fab` folds the bus cold, once (galaxybrain/tui/busindex.py).
                               So does a rotated, truncated or rewritten bus: that next call is
                               slow (about 30-85 s on a 360 MB bus). After installing, run
                               `fab sessions --json` once so eye pick never pays it.
  events.jsonl.lock            the bus's cross-process lock. Created BESIDE whichever bus
                               file is in use, and created on READS as well as writes — so it
                               appears next to `~/.cockpit/events.jsonl` on a conductor, not
                               only here. Gitignored; safe to delete when nothing is running.
  events.jsonl.keys.lock       `gb keys`: the deploy-key ledger's cross-process lock, beside whichever bus file is
                               in use (<bus>.keys.lock). Safe to delete when no `gb keys` is running
  fabricd.log (darwin/linux),  the DAEMON's log (a job's output is jobs/<job_id>.log); see the
  gbd.log (Windows)            note just below on why the filename differs by platform

darwin service:  ~/Library/LaunchAgents/org.galaxybrain.fabricd.plist
linux service:   ~/.config/systemd/user/fabricd.service
```

Deleting `legacy-switch.init` (with `token.retired`) re-arms the upgrade, and deleting
`legacy-token-ok` by hand counts as an interruption and is resumed; use
`gb peer-token legacy off`.

**Those two paths belong to a DEFAULT install (changed 2026-08-27).** launchd and systemd
`--user` each read exactly one directory, so writing there replaces whatever unit the machine
already has. `install.sh` used to do that unconditionally — `--prefix`/`--state` did not move
it — so a trial install into a throwaway prefix overwrote the operator's real unit, and
`--prefix … --uninstall` deleted it. Now any `--prefix`/`--state` (or `GB_PREFIX`/`GB_STATE`)
off the defaults makes the install a **sandbox**: the unit is written to
`$PREFIX/lib/galaxybrain/service/` instead, where nothing will load it, and the installer says
so. `--service-dir DIR` names the destination outright and always wins — that is how you write
a real, loadable unit from a non-default prefix. Uninstall follows the same rule and prints the
real unit's path as one it did **not** remove. Guarded by `tests/install_service_dest.sh`
(laptop-local, like `tests/install_guard.sh` — not CI).

**On the `fabricd`-named service artifacts:** the launchd label, the systemd unit filename,
and the daemon's own log filename are still literally `fabricd` / `fabricd.service` /
`fabricd.log` on darwin and linux — deliberately not yet renamed, because they are live
identifiers on deployed machines and renaming them is a separate, per-machine act, not part of
the CLI rename. The binary they supervise is `gbd`. Windows is the exception: its scheduled
task and shims are already named `gbd` (§6).

The installed tree mirrors the repo's layout — `galaxybrain/` beside `bin/` — so the entry
points resolve the package identically installed and in a checkout. The state directory is
`$GB_STATE`, **not** `~/.cockpit`: a runner machine has no cockpit at all (CONTRACT §16.8
supersedes PLAN D-11/D-20's `~/.cockpit/` paths). The bus is the one exception and resolves
separately — into `~/.cockpit/events.jsonl` where a cockpit exists, into
`$GB_STATE/events.jsonl` where one does not (CONTRACT §2).

### Runner identity — one canonical name per host, renamed only on purpose

A runner's name appears in `source` and in every `session` field on the bus, so a machine
that renames itself forks its own health history and litters the fold with ghosts of its
former names. Each host therefore resolves **one** canonical name, **once per start**, and
**pins** it to `$GB_STATE/runner-name`. Precedence, highest first — each non-pin source
also refreshes the pin, so the operator's latest deliberate statement becomes the new sticky
default:

1. **`gbd --name <n>`** — an explicit override at launch.
2. **the D-20 `runners` inventory entry for this fingerprint** — the authoritative fleet
   record, and the normal way to name or rename a host. Editing this line IS the rename.
3. **`$GB_RUNNER_NAME`** (`$FABRIC_RUNNER_NAME` accepted as a fallback).
4. **the pinned last-used name** (`runner-name`) — the anti-flap: a machine that has been
   named keeps that name even if its inventory line is briefly unreadable or absent.
5. **the hostname** — used only the very first time a host is ever seen, then pinned.

The hostname is a first-time *seed* only, never a live source, because it flaps: this Mac's
`gethostname()` returned `Mac`, then `My-MacBook`, within an hour under DHCP. **To rename a
runner, do it deliberately**: change its `runners` inventory line (and its `admitted-peers`
line if you want the trust record to read the same), or relaunch with `--name`. The
fingerprint, not the name, is the stable identity — admissions and claims key on it — so a
rename never re-admits or re-verifies anything; it only relabels.

---

## 3. The targets, as measured

| | this Mac | Proxmox VM `host-e` | Windows desktop `host-d` |
|---|---|---|---|
| os label | `os=darwin` | `os=linux` | `os=windows` |
| measured | darwin, python 3.14.7 | Ubuntu **24.04**, python **3.12.3** | Windows 11 on `host-b`, Python **3.12.3**, complete native suite (§6) |
| network | roaming NAT LAN (for example `192.0.2.10`), sleeps | LAN, a static address (for example `192.0.2.20/24`; DHCP gave no lease on first boot — see §5's note) | LAN, stationary |
| transport (CONTRACT §16.1) | `trusted-networks: 192.168.0.0/16` | `trusted-networks: 192.168.0.0/16` | firewall rule scoped to the same CIDR (§6) |
| session substrate | tmux | tmux | psmux (native tmux protocol) |
| `claude` | present, Keychain auth (`unverifiable`, permitted) | present, working | binary present; expired login is correctly refused |
| installer | `install.sh` | `install.sh` | `install.ps1` plus `install-windows-stack.ps1`, exercised (§6) |
| service | launchd LaunchAgent | systemd `--user` + **lingering** | limited interactive-user Scheduled Task with logon + watchdog triggers |

This is the pair the first proof (2026-08-17) actually ran on — see `docs/QUICKSTART.md` for
the full captured transcript, and CONTRACT §16.1 for the transport ruling. **host-a is
deferred**, not one of the current targets: an earlier design used it as the second host over
a tailnet or an SSH tunnel, both since superseded. It may rejoin later as a WireGuard client
into the LAN; §9.1 below keeps the historical troubleshooting for that case, clearly labeled.

**python 3.8.10 remains the floor**, not because either current target runs it, but because
host-a did when this was written and every module is still 3.8-syntax (CONTRACT §0.1). The
installer refuses 3.7 or lower outright, because the alternative is an `ImportError` inside a
daemon at 3am rather than a line on your screen.

---

## 4. Target: this Mac (darwin) — the conductor machine

**Prerequisites.** python ≥ 3.8 (measured 3.14.7), `git`, `ssh-keygen` (identity generation
prefers real Ed25519 via `ssh-keygen`), and `tmux` if you want sessions. All present.

```sh
cd ~/workspace/galaxy-brain
sh install/install.sh
```

Then, in this order:

```sh
gb identity                     # keypair + fingerprint + 0600 token. Prints the fingerprint.
echo 192.168.0.0/16 > ~/.fabric/trusted-networks   # YOUR LAN's CIDR — declares this machine
                                 # a LAN peer (CONTRACT §16.1). Absent, it is loopback-only.
gb preflight                    # repeat until only NOTE lines remain
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.galaxybrain.fabricd.plist
launchctl print gui/$(id -u)/org.galaxybrain.fabricd
```

To stop and unload: `launchctl bootout gui/$(id -u)/org.galaxybrain.fabricd`.

**The launchd asymmetry, stated rather than papered over.** The plist uses
`KeepAlive={SuccessfulExit=false}` (come back on a nonzero exit, believe a clean one) and
`ThrottleInterval=60`. launchd has **no equivalent of systemd's `StartLimitBurst`** — there is
no "give up after five attempts and stay failed". A daemon that refuses to start because it has
no bindable address — no `trusted-networks` entry and no loopback override — will retry once a
minute, forever. The only evidence is the repeated refusal in `$GB_STATE/fabricd.log`
(the service artifact keeps its pre-rename filename — §2). **On darwin the log is the
status**: after loading, read it once.

---

## 5. Target: the Proxmox VM `host-e` (linux)

**Prerequisites.** python3 (measured 3.12.3 on Ubuntu 24.04), `git`, `tmux`, `ssh-keygen`,
systemd 245+ (`StandardOutput=append:` needs 240+).

```sh
sh install/install.sh
```

Then, in this order:

```sh
gb identity                           # prints this machine's fingerprint
echo 192.168.0.0/16 > ~/.fabric/trusted-networks   # same LAN CIDR as the conductor
claude                                # interactive login, once — see §9.2
loginctl enable-linger $(id -un)      # NOT OPTIONAL — see below
loginctl show-user $(id -un) --property=Linger    # expect Linger=yes
gb preflight                          # until only NOTE lines remain
systemctl --user daemon-reload
systemctl --user enable --now fabricd
systemctl --user status fabricd
```

**A gotcha on a fresh Ubuntu cloud image in a VM (2026-08-17):** it emitted **no IPv4
DHCP packets at all** on first boot. A static address set on the hypervisor side (for example
`192.0.2.20/24 gw 192.0.2.1`) fixed it — a first-boot runner unreachable over IPv4 with no DHCP lease is
a static-addressing case, not a Galaxy Brain fault.

**Lingering is not optional and is the single easiest thing to forget.** A systemd `--user`
unit lives inside a user session: it dies at logout and does not start at boot. If you are not
logged into this box most of the time, without `loginctl enable-linger` the runner is simply
**not running**, and it fails silently — `systemctl --user status` from a fresh ssh session
will happily show a unit that started when you logged in and will die when you leave.

**Why `--user` and not `--system`.** The runner must run as the user whose
`~/.claude/.credentials.json` the `claude` CLI reads. Galaxy Brain never distributes agent auth
(PROPOSALS §2.1); a system unit would run as root or a service account with no agent auth at
all, and the first job would die on login.

**The restart policy, and the trade it makes.** `Restart=on-failure`, `RestartSec=10`, with
`StartLimitIntervalSec=300` / `StartLimitBurst=5`. A crash comes back. A **refusal** — no
bindable LAN address, so `BindRefused` every time — exhausts the burst after five attempts and
the unit lands in `failed`, where it **stays**: down, and red in `systemctl --user status`,
with the exit status that put it there. The cost, stated: a genuine crash loop also lands in
`failed` and needs `systemctl --user reset-failed fabricd` before it will start again. That is
the right trade — a daemon that cannot stay up for two minutes needs a human either way.

**Historical: host-a.** An earlier design used host-a — a public host — as the
second target, reached over a tailnet (CONTRACT §16.1-OLD, superseded) or an SSH tunnel
(§16.1-SSH, superseded). Both are historical; host-a is deferred (CONTRACT §16.1 point 4)
and may join later as a WireGuard client into the LAN, using the same steps as any other LAN
peer above. §9.1 keeps the dated troubleshooting from when it was the target, clearly labeled.

---

## 6. Target: Windows — native interactive sessions

> **Windows is EXPERIMENTAL.** When the ratchet was set (CI run 39997382739, 2026-10-23) 17 of 45
> brainstem suites failed on Windows CI; today `tools/windows-baseline.json` lists 6 known-failing
> brainstem suites and allows 0 galaxy-brain and 0 minds-eye failures (the baseline at 2026-11-30;
> the page of record is [WINDOWS.md](../../docs/WINDOWS.md)). Windows results are read by a ratchet that ignores that known debt
> and fails on any new breakage (`tools/windows_ratchet.py`); there is no Windows cell in Actions since 2026-12-03. Tracked as katra `windows-portability-of-brainstem`, and this
> note goes when that list is empty.

**Historical evidence.** On 2026-08-27 these scripts had only been parsed by PowerShell on
macOS, and the guide correctly called their Windows runtime unproven. That is no longer the
current state: the installers and supervisor have now run repeatedly on `host-b`, including
task re-registration, daemon adoption/replacement, ACL hardening, and parse/ASCII guards for
every shipped PowerShell script. The older gbd-only `install-service.ps1` is retired (only its
`-Uninstall` still does anything); `install-windows-stack.ps1` is the supervision installer.

**Current evidence (2026-09-13).** OPEN-QUESTIONS #9 is resolved on `host-b` without
WSL. psmux is the Windows session substrate and tmux remains the Unix substrate. The full
repository audit passes natively (1,779 tests at the checkpoint, zero failures, 45 explicit
platform skips), and real command and Codex jobs completed through the full lifecycle.

What is different there, and what it costs:

- **Sessions use psmux.** Create/list/stream/end use the same tmux identity and ownership
  checks as Unix. Mind's Eye can therefore use the same session, pane, popup, and Hop model.
  Brainstem is the sole guarded input owner; Galaxy Brain's runner API stays GET-only.
- **One Scheduled Task starts the native stack; a supervisor process keeps it running.**
  `install-windows-stack.ps1` registers a limited interactive-user task with an at-logon trigger and
  five-minute watchdog. The task's action (`wscript`) starts the supervisor and exits at once, so the
  task does not track it: `Stop-ScheduledTask` does not stop the supervisor, and recovery comes from
  the watchdog plus the supervisor's mutex (`-Uninstall` and a reinstall stop it by its command line).
  The single-instance supervisor adopts live `gbd`/Brainstem children and preserves a live
  conductor instead of duplicating it. An SCM service is still deliberately avoided because
  the mux and agent sessions belong to the interactive desktop.
- **The task's gbd binds loopback unless you ask for the LAN.** The supervisor's `-Bind`
  defaults to `127.0.0.1` (peers reach it through an ssh tunnel); pass
  `install-windows-stack.ps1 -Bind lan` for a runner that peers reach directly on the LAN. On a
  loopback bind the supervisor holds `trusted-networks` to `127.0.0.1/32` alone on every start,
  removing any other entry (it names each in `.fabric\stack-supervisor.log`) and ignoring
  `-TrustedNetwork`, which then reaches only the firewall rule.
- **So does its stemd.** On a loopback bind the supervisor starts stemd with `--loopback-only`, which
  keeps it on `127.0.0.1` even when a `lan-token` exists (the token is left as it is); with `-Bind lan`
  stemd follows its token as before. A running stemd that listens off loopback is not adopted on a
  loopback bind: the log says so, nothing is stopped and nothing is started in its place.
- **A second copy never starts a second daemon.** If the supervisor runs twice for one user and
  one state (a stray manual start, an old task, a copy in another logon session), each of gbd,
  stemd and the optional tunnel is run by whichever copy holds that component's lock (a lock
  file in `.fabric\stack-locks` and a `Global\` mutex); the other copy adopts or leaves it, and
  nothing is ever stopped. An optional ssh tunnel is read only from `.fabric\gb-tunnel.args`.
- **The firewall rule is explicit and LAN-scoped.** With `-Elevated -Bind lan`, the installer owns
  one rule for the selected Python executable, TCP 7431/8787, and `192.168.0.0/16` by default.
  A run without `-Elevated` prints `NEEDS-ELEVATION firewall`. It never rewrites an unrelated
  broad “Allow Python” rule.
- **Shims, not symlinks.** Creating a symlink on Windows needs Developer Mode or an elevated
  shell, so `install.ps1` writes `gbd.cmd` / `gb.cmd` shims that set `PYTHONPATH` explicitly.
  Being explicit removes one variable from a path whose path handling is exactly what OQ9
  flags as unverified. `$GB_STATE` is not preset by the shims themselves; the daemon resolves
  it the same way as elsewhere (`$GB_STATE`, then `$FABRIC_STATE`, then `~/.fabric`).
- **State uses native ACLs, not synthetic mode bits.** `.fabric`, `.cockpit`, bearer files,
  claims, child identities, specs, and job logs are restricted to the current user, SYSTEM,
  and Administrators. Secret-bearing writes and child spawn fail closed if hardening fails.

```
powershell -ExecutionPolicy Bypass -File install\install.ps1
powershell -ExecutionPolicy Bypass -File install\install-windows-stack.ps1 -Elevated   # as administrator

# removes the task and its stack-specific firewall rule; sessions and state remain:
powershell -ExecutionPolicy Bypass -File install\install-windows-stack.ps1 -Uninstall
```

---

## 7. Starting the daemon

Not before preflight is clean. Both platforms log to `$GB_STATE/fabricd.log` — one
location, named once, on purpose (the filename itself predates the rename — §2). That is the
**daemon's** log; a job's stdout and stderr go to `jobs/<job_id>.log` from the first instant
and never through the daemon (CONTRACT §4.3 — this is what makes adopting a surviving child
after a daemon restart possible at all).

| | darwin | linux |
|---|---|---|
| start | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.galaxybrain.fabricd.plist` | `systemctl --user enable --now fabricd` |
| state | `launchctl print gui/$(id -u)/org.galaxybrain.fabricd` | `systemctl --user status fabricd` |
| stop | `launchctl bootout gui/$(id -u)/org.galaxybrain.fabricd` | `systemctl --user disable --now fabricd` |
| unit log | the file above (launchd keeps no separate journal for this) | `journalctl --user -u fabricd` |
| survives logout | yes (a LaunchAgent belongs to the GUI session) | **only with `loginctl enable-linger`** |
| gives up permanently | **no** — retries every 60s forever | yes — `failed` after 5 tries in 300s |

---

## 8. What preflight will say

`gb preflight` is the deliverable that makes the install honest (CONTRACT §13): one pass/fail
line per check, and every failing line names the **human action**, not the verdict. `bind:
FAIL` teaches nobody by itself — the text after `->` is what has to.

**The capture below is SUPERSEDED evidence, kept for what it shows about the tool, not the
transport.** It is real output, from a run on 2026-08-17 *before* the LAN-primary ruling
(CONTRACT §16.1), back when this machine had no `trusted-networks` declared and the checks
were named `tailscale`/`bind` against a tailnet that was never brought up. The check names and
the transport story below are historical. **For what a clean preflight looks like on the
current, settled transport, see `docs/QUICKSTART.md` §3–4** — the same command, run against a
`trusted-networks` file, shows `PASS transport` and `PASS bind`. What this old capture still
demonstrates honestly: the shape of the output (`PASS`/`FAIL`/`NOTE`, one action per failure)
and the unrelated findings (`admitted-peers`, `runners`, `token`) that any fresh install still
produces. Command was `fabric preflight`, the pre-rename name for what is now `gb preflight`;
the sandbox prefix has been replaced with `~` for readability, nothing else is edited.

```
fabric preflight — 2026-08-17 15:33:14Z (state ~/.fabric)
PASS python           3.14.7 at /opt/homebrew/opt/python@3.14/bin/python3.14 (>= 3.8)
PASS git              /opt/homebrew/bin/git
FAIL tailscale        not on PATH and no tailnet address -> install Tailscale then run `tailscale up` (measured 2026-08-17: absent on both machines; the tailnet is what keeps strangers off the socket, PROPOSALS §1.1)
FAIL bind             no bindable address: no tailnet address on this machine, so there is nothing safe to bind -> bring up the tailnet (`tailscale up`), or pass an explicit loopback address for a single-machine test — the fabric refuses to bind a routable address (CONTRACT §5.1)
PASS claude           /home/you/.local/bin/claude (not executed here)
NOTE agent-auth       logged in via the macOS Keychain (Claude Code-credentials), so ~/.claude/.credentials.json does not exist and the expiry cannot be read (state unverifiable, source macos-keychain) (expiry unverifiable on darwin — reading it would need `security -w`, i.e. the token in a process (CONTRACT §6). Placement is PERMITTED with this reason recorded (§16.13); it is the target's /api/health that gives a remote runner a verified expiry)
FAIL admitted-peers   missing: ~/.fabric/admitted-peers -> admit the peers this machine should trust with `fabric admit <fingerprint> <name>` , after checking that machine's announce bundle yourself. Admission is always a person's decision, never automatic
FAIL runners          missing: ~/.fabric/runners -> create it with one `<fingerprint> <name> <k=v,k=v>` line per machine you have verified: `<fingerprint> <name> <k=v,k=v>` (for example `SHA256:... laptop os=linux`). It is the authority on which machines exist; a machine's own report never overrides it
NOTE conductor        absent: ~/.fabric/conductor.json (correct on the conductor's own machine, which pulls nobody. On a RUNNER this means it tails no conductor and will run nothing: point it with `fabric conductor set --name <conductor> --host <tailnet-addr> --token-stdin`)
FAIL token            missing: ~/.fabric/token -> run `fabric identity` on this machine to create it (32 random bytes, 0600); every authenticated route needs it, and a machine with no token refuses everyone
NOTE runner.env       absent: ~/.fabric/runner.env (normal until a job needs a third-party token; create it 0600 when a job needs a `needs:` name)
PASS tmux             /opt/homebrew/bin/tmux — attachable sessions available

5 finding(s) to fix: tailscale, bind, admitted-peers, runners, token
  - tailscale: install Tailscale then run `tailscale up` ...
  - bind: bring up the tailnet (`tailscale up`), or pass an explicit loopback address ...
  - admitted-peers: admit the peers this machine should trust with `fabric admit ...` ...
  - runners: create it with one `<fingerprint> <name> <k=v,k=v>` line per verified machine ...
  - token: run `fabric identity` on this machine to create it ...
```

(The trailing findings list repeats each failure's action so it can be pasted as a to-do; the
six lines are truncated above only to avoid printing the same sentences twice.)

Reading it — the format still holds today, only the `tailscale`/`bind` findings are dated:

- **`PASS`** — checked and satisfied.
- **`FAIL`** — something a human must do. The text after `->` is that thing.
- **`NOTE`** — the honest third case. It does **not** make the run fail. `runner.env` absent is
  normal in phase 1. A runner without tmux or psmux is honestly reported as jobs-only.
- `PASS claude` means the binary was found, **not** that it works. `agent-auth` is the check
  that reads the credentials file's **timestamps only, never a token**, and it is the
  highest-value line here: it is what turns a 3am auth failure into a placement refusal that
  names its reason (CONTRACT §6).
- Failures do not stop the install. The installer exits 0 with findings printed, because
  "preflight found a bind refusal" and "the copy failed" are different facts and must not share
  an exit code.

`admitted-peers`, `runners`, and `token` are the findings any fresh install still produces —
those are real regardless of transport. `tailscale`/`bind` in the capture above are what the
check used to be named; today the equivalent finding is `transport`/`bind` against
`trusted-networks` (§9.1 below), and it is `PASS` on both current targets as of the 2026-08-17
first proof (`docs/QUICKSTART.md` §4).

---

## 9. Troubleshooting, keyed to what was actually measured

### 9.1 `NOTE transport` — loopback-only, no `trusted-networks` declared (and a refused `--bind`)

This used to be `FAIL transport` / `FAIL bind`; **it no longer is.** Measured 2026-11-30 in a scratch state with no `trusted-networks`: preflight prints
`NOTE transport  loopback-only (no trusted-networks declared)` ("not a failure: one machine running local jobs needs no declared network") and
`PASS bind  127.0.0.1 (loopback default; ...)`; with `192.168.0.0/16` declared it prints `PASS transport  LAN peer: trusted-networks declares 192.168.0.0/16`.
So on one machine there is nothing to fix. The symptom that is left is "another machine cannot reach this one", and the fix is on the machine itself:

```sh
echo 192.168.0.0/16 > ~/.fabric/trusted-networks   # your actual LAN CIDR
gb preflight | grep -E 'transport|bind'
```

A service installed with the default `--bind lan` listens on loopback plus every address inside a declared CIDR, so with no `trusted-networks` it is up and
reachable by no peer; it does not fail to start. What **does** fail is asking for an address the guard refuses: `gbd --bind 0.0.0.0` and `gbd --bind 8.8.8.8` each
print `refusing to bind <addr>: ...` and exit **2** (measured), and a systemd unit with such a `--bind` goes to `failed` (9.7).

**The bind guard is code, not a wish** (CONTRACT §5.1): `transport.is_allowed_bind` permits
loopback always and any CIDR declared in `trusted-networks`; it **refuses `0.0.0.0`, `::`, and
any globally-routable address unconditionally, with no flag to override it.** A machine on a
public IP (the old host-a case) cannot be talked into binding it by any config file — that
refusal is the point.

**Roaming access is not this installer's job.** CONTRACT §16.1: reaching the LAN from outside
it is **your own WireGuard**, set up and dialed the way you already do for anything else on
that LAN. Galaxy Brain does not install, configure, or require it — it only needs the machine
to already be *on* the LAN (by whatever means) when `gbd` starts, so it can bind an address
inside a declared `trusted-networks` CIDR.

**Wire authentication is a bearer alone (a per-node credential, or the shared token while the
legacy switch is on); `trusted-networks` is the second layer.** CONTRACT §16.1: another device
already on the LAN could reach a runner with a stolen credential —
`trusted-networks` (and, on Windows, the firewall rule §6 writes) scope who can reach the port
at all, which is cheaper than mTLS and matches the trust model of a home LAN. mTLS remains a
later, optional, in-band layer (§16.1 point 5), never a public listener.

**Historical, superseded (kept for the record): a tailnet.** An earlier design routed this
same problem through Tailscale — every `fabricd` binding a tailnet address, `tailscale up` as
a required step, a Tailscale ACL as the second auth layer. The operator rejected it explicitly
(CONTRACT §16.1-OLD: *"I just really wanted to avoid tailscale as part of the stack"*) before
also rejecting an SSH-tunnel carrier (§16.1-SSH) on the way to the LAN-primary ruling above.
Neither is current; do not install Tailscale as part of this procedure.

### 9.2 `FAIL agent-auth` — `claude` is not logged in, or its token expired

> **CORRECTED 2026-08-17.** This section previously called host-a's auth dead and "the real
> blocker for the first proof", on the strength of a `refreshTokenExpiresAt` of 2026-08-09.
> **The timestamp was real; the conclusion was wrong.** the operator reported login working, and a
> read-only re-probe found two live `claude` processes on that box with the credentials file
> rewritten to hold **both tokens empty**. The file is not an oracle for whether a machine can
> run `claude`, and nothing is being asked of the operator here. See PROPOSALS §2.1.

This check tells you whether the *credential record* can be verified — not whether `claude`
works. Those are different questions, and conflating them is the mistake above.

Fix — on the runner, as the user the daemon runs as:

```sh
claude          # interactive login, once. Then quit it.
gb preflight | grep agent-auth
```

Galaxy Brain never distributes agent auth (PROPOSALS §2.1): the CLI reads its own credentials
file and nothing else touches it. The daemon never reads the token — only the **timestamps**,
which is what `creds.agent_auth_expiry` returns and what `/api/health` reports. The cost of
this design, stated: it is per-machine manual, every new runner is a login the operator performs by
hand, and it expires. The mitigation is the check itself — the conductor refuses to place a job
on a runner whose auth expires inside the job's `timeout_s`.

`PASS claude` with `FAIL agent-auth` would mean a record that carries real token material
whose expiry has genuinely passed. That is **not** what host-a showed when this was
measured: its record held no token material at all, so it read `NOTE agent-auth` /
`unverifiable`, and placement proceeded. A machine that cannot prove its auth is not the same
as a machine whose auth is dead.

**On darwin you will see `NOTE agent-auth`, not `FAIL`, and that is correct.** Claude Code on
macOS keeps its OAuth record in the **Keychain** (`Claude Code-credentials`), so
`~/.claude/.credentials.json` does not exist on a perfectly logged-in Mac. Presence is provable
without touching the secret (`security find-generic-password -s ...`, exit status only, never
`-w`); the **expiry is not provable at all**, because reading it would mean pulling the token
into a process — exactly what this design exists to avoid. So there are five states, not two:

| state | source | placement |
|---|---|---|
| `verified-ok` | credentials file | permitted |
| `verified-expired` | credentials file | **refused**, naming the date — the historical host-a case (§9.2 above) |
| `unverifiable` | macOS Keychain | **permitted**, with the reason recorded on the bus |
| `absent` | nothing found | **refused**, naming the login to run |
| `malformed` | credentials file | **refused** — a garbled record is a fault, not a configuration |

`unverifiable` permits because refusing it would block every placement on the conductor's own
machine, and a check that tells you to log in while you are logged in is a check that gets
ignored. `malformed` is deliberately *not* folded into `unverifiable` for the same reason in
reverse: folding it would silently turn a refusal into a pass. A remote runner still gets a
verified expiry — it comes from that runner's `/api/health`, where the file is the linux one.

*Also worth stating:* one Max subscription driving headless jobs on several machines
concurrently is a rate-limit and terms question. It arises as soon as more than one runner runs
agent jobs on the same subscription.

### 9.3 `~/.local/bin` is not on PATH

The installer warns and continues. Fix:

```sh
export PATH="$HOME/.local/bin:$PATH"          # add to ~/.profile, ~/.zshrc, ~/.bashrc
```

On Ubuntu the default `~/.profile` adds `~/.local/bin` **only if the directory existed at login
time**, so on a fresh Ubuntu box a fresh install often needs a logout
and login (or just sourcing the line) before `gb` is found by name. This does not affect the
daemon: the plist and the unit both use absolute paths and set their own `PATH` — with
`~/.local/bin` first, because that is exactly where `claude` lives and a launchd/systemd unit
inherits almost nothing.

### 9.4 python is too old

The installer refuses and installs nothing:

```
install.sh: python at /usr/bin/python3 is 3.7.9; Galaxy Brain requires 3.8 or newer.
```

3.8 is the floor because the oldest runner measured ran 3.8.10. Install a newer
python3 and re-run with `--python /path/to/python3`. The installer does not run a package
manager and will not ask for sudo.

### 9.5 `NOTE tmux` — no interactive session backend on this Unix runner

A mode, not a fault. Jobs run; **sessions do not exist** on that Unix machine (CONTRACT §11).
The runner is labelled jobs-only and placement can respect it. Windows uses psmux and enters
this category only when that tmux-compatible substrate is absent (§6).

### 9.6 The unit is `active` when you ssh in and gone an hour later

Lingering. See §5. `loginctl show-user $(id -un) --property=Linger` must print `Linger=yes`.

### 9.7 The unit is in `failed` and will not start

Expected after five failed starts in five minutes (`StartLimitBurst=5`, `StartLimitIntervalSec=300` in the unit). With the default `--bind lan` a missing
`trusted-networks` does **not** cause it (the daemon binds loopback alone, 9.1); a refused explicit `--bind` (an unspecified or public address, exit 2), a port already
in use, or a python that cannot start the daemon does. Read the refusal, not a guess. Fix what `journalctl --user -u fabricd` and `gb preflight` name, then:

```sh
systemctl --user reset-failed fabricd
systemctl --user start fabricd
```

### 9.8 `~/.local/bin/gb` is a wrapper script, not a symlink

**Historical, and no longer what happens.** On 2026-08-17 `bin/gb` used `os.path.abspath(__file__)`, which through the `~/.local/bin/gb` symlink resolved the repo root to `~/.local`
and could not import `galaxybrain`, so the installer probed for exactly this after linking and replaced the links with three-line `PYTHONPATH` wrappers. `bin/gb` now uses
`os.path.realpath` (`bin/gb:54`), and a fresh install into a scratch HOME on 2026-11-30 left four real symlinks and `gb --version` ran through them. The probe and the wrapper
fallback are still in `install/install.sh` as a safeguard: if you do see "is a PYTHONPATH wrapper instead of a symlink", something broke the `realpath` resolution, and that is a bug to report,
not an expected state. Running the installer again re-probes and re-decides.

### 9.9 `gb` and the daemon disagree about where state is

Only possible if you passed `--state` somewhere other than `~/.fabric`. The service definition
carries `GB_STATE`; the CLI resolves it independently and defaults to `~/.fabric`. The
installer warns and tells you to `export GB_STATE=...` in your shell (`FABRIC_STATE` is
accepted as a fallback, so anything already exporting the old name keeps working). On Windows
the shim does not preset it — the daemon resolves it the same way. That is a deliberate
asymmetry — the Windows target has no service definition to carry it centrally.

### 9.10 Jobs never start, and everything looks fine

Check, in this order: the daemon is actually running (§7); `gb preflight` is clean on both
machines, `transport` and `bind` included; each side has accepted the other's per-node credential
(`gb peer-token list` on each shows the other, with the right role); the runner's `admitted-peers`
contains the conductor's fingerprint and vice versa; `curl` a runner's own `/api/health` from the
*other* machine with that machine's per-node credential for it (the shared token works only while the
legacy switch is on) and confirm `200` (QUICKSTART.md §5 shows the command). A runner that
cannot reach the conductor is **not** a failure state — `Unreachable` is never a job failure
(CONTRACT §5.2). The laptop sleeps and roams by design; the first proof ran with the lid closed
mid-run. The runner keeps working and queues its results locally.

### 9.11 `FAIL firewall` — the Windows stack rule is absent or too broad

This check exists only on Windows. It reads, but never changes, the stack-owned rule and
requires TCP 7431/8787, the current Python executable, and a remote scope matching
`trusted-networks`. Run the full-stack installer once from an elevated PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File install\install-windows-stack.ps1
```

The runtime task remains limited; elevation is needed only to create the firewall rule. The
installer deliberately does not modify Windows' generic “Allow Python” rules because another
user-owned Python service may depend on them.

---

### 9.12 `FAIL token` — "missing: .../token"

Measured: a state directory with no `token` prints `FAIL token  missing: <state>/token -> run `gb identity` on this machine to create it (32 random bytes, 0600); every authenticated route needs it, and a machine with no token refuses everyone`.
Fix: `gb identity`, which also creates the machine's key and fingerprint; then `gb preflight` again.

### 9.13 `FAIL claude` — "found at ... but NOT on this environment's PATH"

Measured, with a `claude` installed in `/usr/local/bin` and a `PATH` that lacks it: `FAIL claude  found at /usr/local/bin/claude but NOT on this environment's PATH -> add /usr/local/bin to the PATH the daemon runs with (a launchd/systemd unit does not inherit a login shell's PATH)`.
It is a different fault from `FAIL agent-auth` (9.2: logged in or not): here the binary is found but the environment preflight ran in cannot see it. The installed unit sets its own `PATH` (`<bindir>:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`, `install/fabricd.service`), so a `claude` in `/usr/local/bin` is already visible to the daemon and the finding is about your shell; for a `claude` anywhere else (an npm global directory, nvm), add its directory to the unit's `Environment=PATH=` line (the plist's `PATH` key on macOS), reload, and re-run preflight with that `PATH`.

## 10. What the installer will never do for you: C-5 and C-6

Two things in this system are permanently a human's act, and no flag, prompt, or "convenience"
mode changes that. Both are gates in `notes/PLAN.md` §1.1, and neither is a limitation of the
installer — they are the design.

**C-6 — per-machine admission. A standing gate, never delegated.** Admitting a peer to the bus
admits a keyboard-adjacent surface. Every admit is the operator's own act: verify the out-of-band
announce bundle (fingerprint + machine name + label claims, carried by hand — there is no
network step before admission, because a not-yet-member cannot announce over a members-only
network), then append the fingerprint.

```sh
gb identity                                     # on the runner: prints its fingerprint
ssh-keygen -lf ~/.fabric/peer/pub               # verify it independently, by hand
gb admit SHA256:<fingerprint> host-e          # on the conductor — and the conductor's
                                                # fingerprint into the runner's file, same sitting
```

`admitted-peers` and `runners` are human-readable and human-edited on purpose (D-19, D-20). A
runner's self-report **never** overrides `runners` — that file is the operator's verified claim, and
placement matches a job's selectors against it, not against whatever a machine says about
itself.

**How the conductor learns to reach a runner** — host, port, fingerprint — is the runner's
line in the conductor's `runners` file (`host=` or `url=`, optional `port=`, default 8787;
CONTRACT §16.4, §16.31). Those labels are for the API only: `fab` and `eye` attach over ssh to the
line's `ssh=<alias or user@host>` label, or to the runner's name when there is none, and refuse a
loopback target. **What it presents** is a per-node credential: each machine makes its
own secret for each peer with `gb peer-token create --for <peer>`, which prints a
`gb peer-token accept …` line carrying only its hash, and the peer runs that line. The secret
never leaves the machine that made it (`peer-creds/`), and it is a bearer, not mutual
authentication (CONTRACT §16.1). The fleet's older shared `token` is honoured only while the
legacy switch is on. `docs/QUICKSTART.md` step 3 has the whole exchange, run on main.

**C-5 — credential and repo-key provisioning.** the operator places `$GB_STATE/runner.env` (0600,
`KEY=value`, no shell evaluation) and the per-repo deploy keys, and approves what each runner
holds. The plan specifies the container; the operator fills and approves it, because key custody is never
the plan's to decide.

**And the ask is smaller than PLAN thinks.** PROPOSALS §2.5 corrects it: the first proof
needs **only agent auth** — `claude` logged in on the runner — plus the cross-check's toolchain
preconditions. **Not** deploy keys, **not** Cartesia, **not** YouTube. Full credential
provisioning gates the *later* orchard render and publish jobs. Preflight reflects this: a
missing `runner.env` is a `NOTE`, not a `FAIL`.

A `needs:` name the runner does not hold is a `job-refused` bus event **before a worktree
exists**, so a missing credential costs nothing. `needs:` puts **names** on the bus; values
never appear anywhere — not in a log, not in an artifact, not in an error string. The bus can be
replayed forever, in front of anyone.

---

## 11. Where to put the conductor — and the Remote Control caveat

**Recommendation: if you want Claude's Remote Control to keep reaching a session, run its
conductor on an always-on host.**

The reason is mechanical, not preference. Sessions are host-bound: a session's transcript, its
tool availability and its agent auth all live on the machine it runs on, and **Galaxy Brain does
not move a running session between hosts.** So a conductor on a laptop is reachable exactly as
long as that laptop is awake and on the network — which, measured, is not most of the day.

**Be aware this is a real change, not a box already ticked.** As measured on 2026-08-17 the
conductor runs on the Mac (§3), which roams between networks and sleeps when the lid closes. Taking
this recommendation means *moving* the conductor to a stationary machine, not confirming it is
already there.

Candidates, in the order they make sense:

| host | fit |
|---|---|
| a stationary LAN machine or a Proxmox VM | best: always on, on the LAN, no public exposure (this is what `host-e` already is — §3, §5) |
| a remote always-on server | works only if it is reachable over the LAN or your own WireGuard — a publicly addressable host is not a hardened runner, and the bind guard will still refuse to serve a routable address |
| the laptop | fine for everything **except** continuity; expect the session to go quiet whenever the lid closes |

**A complementary answer, not an alternative: channels.** A Telegram or Discord channel reaches a
project wherever it runs, because it binds to a bot token and a chat rather than to a host — so it
survives a respawn in a way Remote Control's session binding does not. It is **v1-eligible**, and it
converges with this section rather than replacing it: the design needs a token-owning ingress
gateway, and that gateway needs an always-on host. What a channel cannot do is press a permission
dialog or show you a pane. See `notes/PROPOSALS-PROJECT-CONDUCTORS.md` Part 3.

**What this does not solve, and is deliberately out of scope for v1:** moving an *existing*
session between hosts while preserving its conversation. That is a genuinely hard problem — a hop
has a correctness boundary, because a session killed mid-tool-call can repeat an external effect
on restart — and it is analysed as a post-v1 question in `notes/PROPOSALS-PROJECT-CONDUCTORS.md` Part 2.
V1's answer is this section: site the conductor somewhere it will not go away.

---

## 11.5 Historical: ssh to host-a hangs on the default identity

Kept for the record; host-a is deferred (§5) and this is not part of the current install
path. Measured 2026-08-17. `ssh host-a` **times out** rather than failing fast, because
`~/.ssh/config` offers the hardware security key (`id_ecdsa_sk_rk`) and the token is not
present, so the client waits on a touch that never comes. The host itself is fine — ICMP
answers in ~40 ms and port 22 is open.

Every command aimed at that machine therefore needs the identity forced:

```sh
ssh -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519 host-a
```

This is worth writing down rather than rediscovering: the failure looks like *"the host is
down"* and is not. The same key absence is why commits in this repo are unsigned.

---

## 12. Uninstall — what it deliberately keeps

```sh
sh install/install.sh --uninstall
powershell -ExecutionPolicy Bypass -File install\install.ps1 -Uninstall
```

Removed: `~/.local/lib/galaxybrain`, the `~/.local/bin` symlinks (**only** when they point into
that directory — a stranger's file with the same name is reported and left alone), and the
service definition file.

**Never removed, and there is no flag that removes it:**

| kept | why |
|---|---|
| `peer/` | this machine's identity. Deleting it de-admits the machine everywhere and forces a fresh C-6 admission. |
| `token`, `peer-creds/`, `peer-tokens` | the legacy shared token and the per-node credentials, outbound and inbound. Deleting them locks peers out, and a peer locked out by surprise looks exactly like a compromise. |
| `admitted-peers` | The operator's admissions (C-6). Not ours to revoke. |
| `runners` | The operator's verified inventory (D-20). |
| `runner.env` | credentials (C-5). Not ours to destroy either. |
| `jobs/` | claims, done records, logs, worktrees — the job history, which is evidence. |
| `federation/`, `peers/` | cursors. Deleting these replays a bus from offset 0. |

The uninstaller prints this list on screen. Remove `$GB_STATE` (default `~/.fabric`) by hand
if you mean it.

It also does **not** stop a running service — it prints the command instead. Stopping a daemon
is an act with consequences on a live fleet, and the file removal alone leaves a loaded unit
pointing at code that no longer exists, so run the stop command it prints if you had ever
loaded it.

---

## 13. What is not built, and what is not verified

Stated because a doc that describes phase 2 in the present tense is how someone reaches for a
feature that does not exist.

**Not built in phase 1** (CONTRACT §8): sessions-as-requesters beyond the narrow OQ4 answer (a
session subject posts only through `gb submit`'s admission envelope, a cooperative bound and an
audit trail on a single-user machine, not a security boundary); containerized
orchard (OQ6/7); live migration; a mesh of agent-to-agent channels; or write federation.
MCP ships read tools only — `fabric_post_job` and `fabric_cancel_job` are deliberately
unregistered (CONTRACT §12). Guarded session input exists through Brainstem, whose web UI is
the portable Mind's Eye; it does not widen Galaxy Brain's GET-only runner API.

**Verified since the section below was first written (2026-08-17), stated so this document does
not contradict `docs/QUICKSTART.md`:** `install.sh`'s linux path, the systemd `--user` unit, and
a real end-to-end job dispatch all ran for real on the Proxmox VM `host-e` (Ubuntu 24.04) —
the first proof. The launchd plist was loaded on the Mac side of the same proof. Both are real
installs, not throwaway-`HOME` exercises. What follows is what remained unverified as of that
proof, or is unverified for a reason unrelated to it:

- **The Windows cold-login boundary is not yet proven.** The task's at-logon and watchdog
  triggers, stop/start behavior, re-registration, daemon replacement, and session preservation
  are verified. A real logoff/logon or reboot acceptance run is still owed (§6).
- **The launchd plist's every key has not been exhaustively exercised.** It has been loaded and
  the daemon came up (the first proof), which verifies the common path; `plutil -lint` passing
  on the template only ever proved valid property-list XML, not launchd's full acceptance of
  every key — that residual claim is narrower than it once was but not zero.
- **Wire-level identity pinning does not exist.** D-19's mutual pinning is unbuilt; wire
  authentication is the bearer token plus `trusted-networks` (CONTRACT §16.1). This is why
  §9.1's note on `trusted-networks` scoping is part of the install and not an appendix.
- **Fabric-wide Windows acceptance still needs a second machine.** Local hostname/LAN-address
  authentication is proven, but the remote browser/firewall path awaits a recovered admitted
  peer. Claude also awaits an interactive login; Codex is proven natively (§6).
