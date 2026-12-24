# Quickstart

From a clone to a job that runs on another machine and reports back. This is no longer a
promise: **the first proof ran on 2026-08-17**, and every block below is the real captured
output of it — a laptop (conductor) and an always-on VM (runner) on a flat home LAN, a job
posted on the laptop, claimed and executed on the VM, its result federated back to the laptop's
bus. The LAN addresses shown are example addresses.

**Today.** The captures are that day's record. Where a command or its output has changed since,
a **Today** note under the capture gives what main does now, run on 2026-12-01 in scratch state
directories. The biggest change: machines no longer share one bearer token; each pair makes
per-node credentials (step 3).

**On the names below.** This proof predates the CLI rename (2026-08-21): the captures show
`fabric`/`fabricd`/`bin/fabric` because that is what was literally typed and printed that day.
The same binaries are named `gb`/`gbd`/`gb-mcp` today (old names still resolve as a fallback
for one release); the package is `galaxybrain`, not `agentfabric`; the product is **Galaxy
Brain**, not "the fabric". The state directory itself did **not** rename — `~/.fabric` is
still correct and current. Nothing below is edited to match the new names, because these are
verbatim captures and editing quoted output would misrepresent what was measured; read
`fabric` as `gb` and `fabricd` as `gbd` throughout. The one edit inside them: the conductor's
LAN address is shown as an example address.

Two honesty notes, stated once:

- **galaxy-brain has no GUI of its own.** The cockpit is brainstem's (`brainstem/` in this
  repository) and consumes galaxy-brain's events and GET routes. Terminal output is this layer's
  whole interface, so terminal captures are the honest analogue of screenshots.
- Fingerprints below are real (they are public-key hashes, not secrets). No token value is ever
  printed — not by any command and not by any route.

**The transport, settled 2026-08-17 (CONTRACT §16.1):** Galaxy Brain's network **is your
trusted LAN**. Every `gbd` binds a LAN address it has declared in a `trusted-networks` file;
peers read each other's bus directly over the LAN, gated by a bearer: a per-node credential
today (the captures below used the fleet's one shared token, which main now honours only while
the legacy switch is on). The installer sets up no
tailnet and no public port, and it starts no link. Roaming in from outside is **your own WireGuard**
into the LAN — Galaxy Brain neither installs nor manages it; reach the LAN however you already
do.

**Links between machines.** Use `gb link` with an ssh tunnel today: `gb link add PEER --mode ssh-tunnel` declares it (with `--ssh` and `--forward`), then `keygen`, `trust-host`, `up` and `status`; point each peer's address at the loopback end. Install the printed `authorized_keys` line in a dedicated tunnel account on the far machine, or set `AllowStreamLocalForwarding no` for that account in its sshd (a `Match User` block): no key option stops unix-socket forwarding. A WireGuard or Tailscale link you set up yourself also works. Pinned TLS is designed (`galaxy-brain/docs/notes/DESIGN-link-auth-2026-12-22.md`) and not built. Plain HTTP over the LAN is not recommended. **Known issue, under repair ([SECURITY.md](../../SECURITY.md)):** a machine sends its credential before it has authenticated who answered at a peer's address, so do not treat the LAN as a security boundary. The captures below were made over plain LAN HTTP, before this advice.

Requirements: python3 ≥ 3.8 (the floor is real), `git`, and `tmux` if you want sessions. No
pip install; no third-party packages at runtime or in tests.

The worked example uses two machines on the `192.168.0.0/16` LAN:

| role | machine | example address |
|---|---|---|
| **conductor** (posts jobs, mirrors runners) | laptop | `10.255.1.10/16` |
| **runner** (claims + executes) | an always-on VM | `10.255.1.20/24` |

---

## 1. Clone and install

The heading said "Clone" and this step never showed the clone until 2026-08-25 — a reader
following from the top had no repository to install from:

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain && cd galaxy-brain/galaxy-brain
sh install/install.sh
```

`sh install/install.sh` downloads nothing, needs no sudo, reaches no network, creates
`$GB_STATE` at 0700 and otherwise never writes inside it, writes the systemd `--user` unit
(or launchd plist), and **does not start anything.** (The repository holds three layers;
galaxy-brain is the `galaxy-brain/` directory, hence the second `cd`.) This is its real first run
on a fresh Ubuntu 24.04 VM, from the pre-rename tree:

```
== checking python
ok   /usr/bin/python3 is 3.12.3 (floor is 3.8 — the oldest runner measured runs 3.8.10)

== checking the source tree
ok   /home/you/agent-fabric has agentfabric/ and bin/{fabricd,fabric}

== state directory
ok   created /home/you/.fabric at 0700

== installing code to /home/you/.local/lib/agentfabric
ok   installed /home/you/.local/lib/agentfabric

== linking entry points into /home/you/.local/bin
ok   /home/you/.local/bin/fabricd -> /home/you/.local/lib/agentfabric/bin/fabricd
ok   /home/you/.local/bin/fabric -> /home/you/.local/lib/agentfabric/bin/fabric
ok   /home/you/.local/bin/fabric-mcp -> /home/you/.local/lib/agentfabric/bin/fabric-mcp

== service definition
ok   wrote /home/you/.config/systemd/user/fabricd.service

== fabric preflight
[... findings, shown in step 3 ...]

== installed
  code     /home/you/.local/lib/agentfabric
  bin      /home/you/.local/bin/fabricd, /home/you/.local/bin/fabric
  state    /home/you/.fabric (0700, contents untouched)
  python   /usr/bin/python3 (3.12.3)
  service  written, not started
```

The script exits 0 even when preflight exits 1: the install succeeded, and the findings are
about the machine, not the install. Per-target detail is in [INSTALL.md](INSTALL.md).

> **VM note:** the Ubuntu cloud image emitted **no IPv4 DHCP at all** on first boot. A static
> address in the VM's network config (for example `10.255.1.20/24 gw 10.255.1.1`) fixed it. A first-boot runner
> unreachable over IPv4 is a static-addressing case, not a Galaxy Brain fault.

## 2. `gb identity` — one keypair per machine

Creates the machine's ed25519 keypair, fingerprint, and bearer token (32 random bytes, 0600).
Run it on **both** machines. The conductor (laptop):

```
$ fabric identity
fingerprint  SHA256:zekQxZIRjjiSL7eZV/zyS+Wd5+vVZnFpOSd8z7hZsdY
scheme       ssh-ed25519
public key   /home/you/.fabric/peer/pub
private key  /home/you/.fabric/peer/key (never leaves this machine)
token        /home/you/.fabric/token (mode 0600, value not printed)
state        /home/you/.fabric
```

and the runner (VM) prints its own distinct fingerprint
(`SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0`). The private key never leaves the
machine; the token value is never printed.

**Today** the token line reads `token  …/token (protection 0600, value not printed)`.

**One shared token — the 2026-08-17 setup, no longer the default.** That day the two machines
held the **same** token, copied from the conductor to the runner. Main refuses a shared token
unless the legacy switch is on (`legacy-token-ok`); instead each machine makes its own credential
for each peer and only its hash travels (step 3, **Today**).

## 3. Declare the LAN, the inventory, and the admission

Three human-edited files, the way `admitted-peers` has always been human-edited.

**`trusted-networks`** (both machines) — the CIDRs a `gbd` here may bind and send the token
to. This is what makes a machine a LAN peer; absent, it is loopback-only:

```
$ cat ~/.fabric/trusted-networks
192.168.0.0/16
```

**`runners`** (on the conductor) — the authoritative inventory (D-20). The runner's address
rides as a `host=` label (the inventory has no address column; §16.31), and connection labels
are excluded from job selector-matching so `host=` can never pin a job. Where `fab` and `eye` ssh to
attach to a session on the runner is a separate label, `ssh=<alias or user@host>`; without it they ssh to
the runner's name, never to `host=`, and a loopback target is refused. To aim a job at ONE machine, use the built-in
`--select node=<name>`: it matches the name the runner was admitted under (`host-e` below), with no label written:

```
$ cat ~/.fabric/runners
SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0 host-e os=linux,host=10.255.1.20
```

**Admit each peer** (C-6 — your own act). On the conductor:

```
$ fabric admit SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0 host-e --yes
admitted SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0 as host-e
```

The runner records its conductor — whose bus it pulls — with the shared token from stdin:

```
$ fabric conductor set --name laptop --host 10.255.1.10 --port 8787 \
    --fingerprint SHA256:zekQxZIRjjiSL7eZV/zyS+Wd5+vVZnFpOSd8z7hZsdY --token-stdin < ~/.fabric/token
wrote /home/you/.fabric/conductor.json (mode 0600)
  name         laptop
  address      10.255.1.10:8787
  fingerprint  SHA256:zekQxZIRjjiSL7eZV/zyS+Wd5+vVZnFpOSd8z7hZsdY
  token        present (value not printed)
```

**Today** `--token-stdin` is refused while the legacy switch is off, which is the default. The
same wiring, run on main with two scratch state directories (names `laptop` and `runner-1`):

```sh
# both machines: gb identity, and the LAN CIDR in trusted-networks (above)

# conductor: admit the runner, and list it (bearer=lan-http lets brainstem's stemd send a
# bearer to it over plain HTTP, on the trusted LAN only)
gb admit SHA256:<runner-fp> runner-1 --yes
echo "SHA256:<runner-fp> runner-1 os=linux,host=10.255.1.20,bearer=lan-http" >> ~/.fabric/runners

# runner: admit the conductor, list it, record it, and make its credential for it
gb admit SHA256:<conductor-fp> laptop --yes
echo "SHA256:<conductor-fp> laptop os=darwin,host=10.255.1.10,bearer=lan-http" >> ~/.fabric/runners
gb conductor set --name laptop --host 10.255.1.10 --port 8787 --fingerprint SHA256:<conductor-fp>
gb peer-token create --for laptop
#   prints: gb peer-token accept runner-1 sha256:<64 hex> --role runner

# conductor: run that line, then make its own credential for the runner
gb peer-token accept runner-1 sha256:<64 hex from the runner> --role runner
gb peer-token create --for runner-1
#   prints: gb peer-token accept laptop sha256:<64 hex> --role runner

# runner: run that line
gb peer-token accept laptop sha256:<64 hex from the conductor> --role runner
```

The name in each printed `accept` line is that machine's own name: its line in its own
`runners`, else `GB_RUNNER_NAME`, else its hostname. **It must be the name the other machine
admitted it under** (`accept` refuses a name that is not in `admitted-peers`); if it differs,
type the admitted name. Afterwards the runner's `gb conductor show` reads `credential
per-node, peer-creds for SHA256:… (value not printed)` and its preflight passes `conductor`.

## 4. `gb preflight` — read the findings

Preflight is the load-bearing command in this document: it checks the machine and **names the
human action for every failure**. On the conductor, once wired, it is green except for two
NOTEs that are correct-by-role:

```
$ fabric preflight
PASS python           3.14.7 at /opt/homebrew/opt/python@3.14/bin/python3.14 (>= 3.8)
PASS git              /opt/homebrew/bin/git
PASS transport        LAN peer: trusted-networks declares 192.168.0.0/16
PASS bind             127.0.0.1 (loopback default; a LAN peer binds its declared trusted-networks address — CONTRACT §16.1)
PASS claude           /home/you/.local/bin/claude (not executed here)
NOTE agent-auth       logged in via the macOS Keychain (state unverifiable, source macos-keychain) [placement PERMITTED with this recorded — §16.13]
PASS admitted-peers   /home/you/.fabric/admitted-peers: 1 admitted
PASS runners          /home/you/.fabric/runners: 1 machine(s) — host-e
NOTE conductor        absent: conductor.json (correct on the conductor's own machine, which pulls nobody)
PASS token            /home/you/.fabric/token present, mode 0600 (value not read)
```

How to read it: `PASS` is done, `FAIL` blocks something, `NOTE` is information whose correctness
depends on the machine's role — `conductor` absent is *right* on the conductor and *wrong* on a
runner, and the line says both.

**Today** preflight prints sixteen checks (seventeen on Windows): the ten above, plus
`runner.env`, `loopback-trust`, `tmux`, `bus-capacity`, `bus-split` and `service-unit`; the
`bind` line no longer ends with the CONTRACT reference; and on a machine with no
`trusted-networks` the `transport`, `admitted-peers` and `runners` lines are NOTEs, not failures.

## 5. Start the daemons

Each `gbd` binds its own LAN address. On the conductor (laptop):

```
$ fabricd --bind 10.255.1.10 --port 8787 --foreground
fabricd: conductor: mirroring host-e
```

"conductor: mirroring host-e" is the machine announcing which role it is (no `conductor.json`
⇒ it is the conductor, and it mirrors every runner in the inventory). On the runner (VM):

```
$ fabricd --bind 10.255.1.20 --port 8787 --name host-e --foreground
fabricd: this machine has a conductor record at /home/you/.fabric/conductor.json, so it is a RUNNER: it tails the conductor by cursor and mirrors nothing (§16.28)
```

**The boundary holds over the plain LAN.** An unauthenticated cross-machine GET is refused; an
authenticated one succeeds — measured both directions:

```
$ curl -s -o /dev/null -w 'HTTP %{http_code}\n' http://10.255.1.20:8787/api/health   # no token
HTTP 401
$ curl -s -H "Authorization: Bearer $TOKEN" http://10.255.1.20:8787/api/health         # with token
HTTP OK; methods=['GET'] routes=8
```

(and the same VM → laptop: `HTTP 401` without the token, `HTTP OK` with it.) **Today** a runner
serves ten routes, and the bearer is the caller's per-node credential (its `peer-creds/<fp>`
file), not a shared token; loopback confers no identity either, except an anonymous
`/api/health` probe from the machine itself.

## 6. The first proof — post a job, watch it run on the VM, see the result come back

Post on the conductor. Placement matches the selector to the inventory and picks `host-e`:

```
$ fabric post --repo /home/you/proof-repo-1 \
    --ref 7c8f2ad33d185ba91fb71864462af5d1ea6a20ac \
    --prompt "Create a file named output.txt whose contents are exactly: OK" \
    --select os=linux --artifact output.txt --timeout 300
queued  20260817-233749-1dcb55 -> host-e
  auth  refresh token good until 2026-09-16    # judged from host-e's own /api/health
```

That `auth` line is judged from **the target runner's** health, not the conductor's — see the bug
note below. The VM tails the conductor's bus, **claims** the job, creates a worktree at the exact
spec ref, runs the agent, and it writes the artifact. On the runner:

```
$ fabric job 20260817-233749-1dcb55
state       done
assignee    host-e
worktree    /home/you/.fabric/jobs/20260817-233749-1dcb55
done        {"outcome": "done", "exit_code": 0, "duration_s": 10,
             "artifact": "output.txt", "artifact_bytes": 2,
             "artifact_sha256": "565339bc4d33d728..."}
```

And on the **conductor's own bus**, federation mirrors the runner's events straight back — the
whole loop, four events, ending in `job-done`:

```
{"state": "job-queued",  "msg": "queued for host-e: Create a file named output.txt ..."}
{"state": "job-claimed", "origin": "host-e", "msg": "claimed by host-e (pid 5458)"}
{"state": "job-running", "origin": "host-e", "msg": "running on host-e: claude in worktree"}
{"state": "job-done",    "origin": "host-e", "msg": "done on host-e in 10s: output.txt"}
```

Finally, verify the artifact **on the laptop side** — pull the file and check its bytes independently
against the sha the runner reported over the bus:

```
$ scp host-e:.../output.txt .  &&  python3 -c 'print(open("output.txt","rb").read())'
b'OK'
$ shasum -a256 output.txt
565339bc4d33d728...  output.txt          # == the sha256 host-e reported
```

**This is the first proof, green.** A job posted on the laptop was claimed and executed on the VM,
it wrote its artifact, `job-done` arrived back on the laptop's bus, and the file's bytes were
verified on the laptop — over the plain LAN, with a shared token, no tunnels.

**Two bugs the first (failed) run caught, both fixed:**

1. **Placement judged the wrong machine.** The §6 auth gate is meant to refuse a runner whose
   `claude` is not logged in — but `fabric post` (today `gb post`) was checking the *conductor's*
   credentials, not the runner's, so an unauthenticated runner claimed the job and failed inside
   `claude`. Fixed: the conductor now fetches the target's `/api/health` (`transport.fetch_health`)
   and refuses placement with the reason named, failing closed if it cannot verify (`gb post` on
   an unauthenticated runner now returns `unassigned`, naming the runner and "run `claude`
   interactively").
2. **The agent couldn't write its artifact.** Headless `claude -p` stalled on a permission prompt
   that never comes, exiting 0 with the file missing. Fixed: the runner runs
   `--permission-mode acceptEdits` (`runner.AGENT_PERMISSION_MODE`) — it may edit files in its
   disposable worktree and nothing more; a broader policy (unattended shell commands) is a reserved
   decision.

Agent auth itself is still never distributed by Galaxy Brain (§16, PROPOSALS §2.1): logging
`claude` in on the runner was an interactive act, done once.

## What works right now, reproducible offline

Two commands, no network, no second machine — and they are the honest answer to "did my
install work?".

```sh
python3 bin/gbd --selftest      # routing/bind guard, 5 checks
python3 bin/gb selftest         # a full dispatch round trip in a temp dir it then deletes
python3 -m unittest discover -s tests -q
```

**`gb selftest` is the one to run first.** It dispatches a job end-to-end — request, placement,
spec, `job-queued`, a negative placement case and a cancel — entirely inside a temp directory
it deletes afterwards, so your real bus is never touched. It ends in `selftest passed`, which
is a visible success rather than an absence of errors.

The capture below is from **2026-08-17**, kept as the record of that day's run rather than
re-synced: the binary names are pre-rename (`fabricd`), and **the suite has grown a long way
past 1005 tests since** — the README's Status section carries the current figure. Do not read
the number as something to match.

```
$ fabricd --selftest
ok    routing table is exactly CONTRACT §10.1, every route GET-only
ok    the table's method set is exactly {GET}
ok    the bind guard refuses public and unspecified addresses
ok    live process: every route x every non-GET method -> 405
ok    the suite's fast route and auth assertions
PASSED: 5 check(s), 0 failure(s)

$ python3 -m unittest discover -s tests
Ran 1005 tests in 41.9s
OK (skipped=1)
```

Full per-command reference: [CLI.md](CLI.md).

## What is still pending, and why

- **A broader agent permission policy.** File-editing jobs run today (`acceptEdits`); jobs that need
  to run shell commands unattended need a wider mode (`bypassPermissions` or an allow-list) — a
  deliberately-reserved security decision, since it grants command execution on the runner.
- **Windows** is a native runner now: `install/install.ps1` with psmux sessions, measured on
  native Windows on 2026-09-13, and `install-windows-stack.ps1` for supervision
  ([INSTALL.md](INSTALL.md) §6).
- **A session posting a job.** A session subject posts only through `gb submit`, bounded by the
  operator's admission envelope (`galaxybrain/envelope.py`); on a single-user machine that is a
  cooperative bound and an audit trail, not a security boundary.
- **See any of this in a UI.** Not this layer — the cockpit is brainstem's, built against
  [EVENTS.md](EVENTS.md) and [API.md](API.md).

## Uninstalling

```sh
sh install/install.sh --uninstall
```

Removes installed code, the symlinks, and the service definition. **Never removes state** — your
identity, token, admitted peers and job history are not the installer's property.

## Next

[CONCEPTS.md](CONCEPTS.md) for the mental model, [ARCHITECTURE.md](ARCHITECTURE.md) for the shape
of the code, [INSTALL.md](INSTALL.md) for your specific target, [ERRORS.md](ERRORS.md) when a
message needs decoding, and [../README.md](../README.md) for the map of everything.
