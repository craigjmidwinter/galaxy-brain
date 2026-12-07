# GitHub Actions on your own machines (`gb-actions`)

> **Needs a security review before first use.** Everything on this page is code and tests only. Nothing has been
> installed, registered or run against a real GitHub, a real runner host or a real token. The steps below are
> what the review approves, not what has been done. Runner hosts are **dedicated Linux hosts** only.

`gb-actions` runs GitHub Actions jobs for **private** repositories on machines you own, so they cost no hosted
minutes. It is **default OFF**: every command refuses unless a config file exists and says `"enabled": true`.

The code is `galaxybrain/actions_runners.py`; the entry point is `bin/gb-actions`; the tests are
`tests/test_actions_runners.py` (a fake GitHub, recorded child processes, no network).

## The pieces

| piece | runs on | as | what it does |
|---|---|---|---|
| `gb-actions helper install` | each runner host | root (prints a plan without `--yes`) | Creates the dedicated runner user, downloads the official runner archive and checks it against the sha256 pinned in the config, writes the job hooks, the wipe script and the service units. |
| `gb-actions helper register --repo OWNER/NAME --kind jit\|registration` | each runner host | root (one sudo rule) | Reads one code from **stdin**, configures the official runner and starts it. A registered runner gets its repo's own **slot** (its own account, home and runner directory, below); refuses past `helper.max_slots` slots (`refused-host-full`) and beside a Docker slot (`refused-docker-exclusive`). |
| `gb-actions helper remove --repo OWNER/NAME` | each runner host | root (the same sudo rule) | Reads a **removal** token from stdin, stops and disables the runner's unit, runs `config.sh remove` with the token in its environment (GitHub forgets the runner), and deletes its directory; for a slot, also its hooks, drop-in, home and account. Other slots are not touched. |
| `gb-actions helper check [--repo R] [--quiet]` | each runner host | any | The state as JSON, without secrets: the user, the archive, the registered runner(s), the slots (`slots`, `slot_cap`, `docker_exclusive`, `docker_members`), whether any slot's account can read another slot's directory or home (`cross_slot_readable`, which must be `[]`), whether a legacy slot of the shared account is left (`legacy_shared_user`), whether the one-job runner is busy, the heavy-job lock, the prerequisites, and whether any runner account can read a path in `forbidden_paths`. It never opens a runner's credentials or an env file. |
| `gb-actions mint --stdout --repo R --host H` | the PAT's holder (runs no CI jobs) | the holder | Path A, the holder's half: gates the repo (name and allowlist before the PAT; the API gate right before minting), mints a **one-job** runner config and writes it to stdout and nothing else. No ssh. Refuses a terminal; a refusal writes nothing. (Without `--stdout`, `mint` also delivers it over ssh itself, for a holder that can reach the runner host.) |
| `gb-actions recheck` / `holder-check` | the PAT's holder | the holder | The gate for every allowlisted and watched repo, one verdict line each, deleting a repo's runners on an ALERT; and who holds the PAT (`minter.holder_account`) and whether its file passes, never its content. |
| `gb-actions deregister --repo R` / `unblock --repo R` | the PAT's holder | the holder | Delete every runner registered to R through the API; re-enable minting for a repo the poller blocked after an ALERT. |
| `gb-actions queue` | the PAT's holder | the holder | The queued jobs (ids and labels only, as JSON) of every allowlisted repo that passes the whole gate. |
| `gb-actions poll [--once]` | **the poller host** (holds no PAT) | the agent user | Needs `poller.enabled: true` as well. Each cycle: `ssh holder gb-actions queue` (the gate per repo: the re-check, with `deregister` over ssh on an ALERT), then for each queued job whose labels a runner host has, the relay below: at most one in flight per host, at most `max_per_cycle` per cycle, never twice for one job, backing off (doubling from `interval`, capped at `max_backoff`, at least GitHub's `Retry-After`) on any API error. One log line per decision, never a code. `--once` runs one cycle for a scheduled task, remembering what it did in `poller.state_file` (job ids and times, no secret). |
| `gb-actions laptop OWNER/NAME... --ssh USER@HOST [--remove]` | your laptop | you | Path B: mints a registration token (or with `--remove`, a removal token) per repo with your own `gh` login and pipes it to the host's helper over ssh stdin. |

## The rules, and where each is kept

**Private repositories only, and no forks.** A public repository's pull request from a fork would run a stranger's
code on your machine. So before anything is minted, `gate_repo` checks, in order:

1. the name is well formed and is **not `galaxy-brain` or `katra`**, refused by name whatever any list or the API
   says (`EXCLUDED_NAMES`; both are public or about to be);
2. the repo is on the config's `allow_repos` list (default empty, so nothing is allowed until you list it);
3. where a GitHub token is at hand (the laptop path, the minter), GitHub's own answer for the repo
   (`GET /repos/{repo}`) says `private: true`, `visibility: "private"` and `fork: false`, and then, by owner:
   * **an organization's repo**: `allow_forking: false` ("Allow forking" off; a missing field refuses);
   * **a personal repo** (owner type `User`; GitHub will not turn forking off there, it answers 422), forking may
     stay on, and instead every one of these must hold, or the repo refuses:
     - the owner is `personal_owner` (the config key; on the laptop, `--owner` or else your own login);
     - "Run workflows from fork pull requests" reads off
       (`GET /repos/{repo}/actions/permissions/fork-pr-workflows-private-repos`,
       `run_workflows_from_fork_pull_requests: false`); an endpoint that cannot be read refuses
       (`fork-pr-setting-unknown`);
     - the collaborators (`GET /repos/{repo}/collaborators?affiliation=all`) are the owner alone; anyone else
       refuses as `outside-collaborator` with an ALERT (deploy keys are not collaborators and are fine);
     - no workflow file on the default branch (`.github/workflows/*`) mentions `pull_request_target`, or uses
       `workflow_run` together with the triggering run's code (`workflow_run.head_sha`, `.head_branch`,
       `.head_repository`, `.pull_requests`). The check is on the text and conservative: a comment counts.

On an organization's repo the API does not show "Run workflows from fork pull requests", so **confirm by hand that
it is off** there (Settings, Actions, General, and the organization's own setting). The gate runs at registration,
right before every mint, and **continuously on the PAT's holder** (below).

**The continuous re-check (path A's poller).** Every poll cycle, jobs or not, and at least every 15 minutes while
GitHub answers (`interval` and `max_backoff` are capped at 900 s), the poller has the holder re-run the whole gate for
every repo in the **holder's** `allow_repos` and `watch_repos` (any other repo that has a runner of ours, for
example one registered by path B and not allowlisted). Both lists live only in the holder's config, under its
ACL; the poller host's config refuses to carry them and learns the repos from the holder's `queue` answer. When a condition **stops holding** (public, internal, a fork, forking on for an
organization's repo, the wrong owner, fork-PR workflows on, a collaborator besides the owner,
`pull_request_target`, or a `workflow_run` with the triggering run's PR code), it:

1. deletes **every** self-hosted runner registered to that repo through the API
   (`GET /repos/{repo}/actions/runners`, then `DELETE .../runners/{id}`), whether a one-job runner or one
   registered by path B: the runner hosts hold no GitHub credential, so this can only happen where the PAT is;
2. prints one line, `ALERT <repo> <condition>: <what it means>; runners deregistered: N; minting stopped until
   gb-actions unblock --repo <repo>`, to the poller's log;
3. mints nothing more for the repo, even after the condition holds again, until you run
   `gb-actions unblock --repo OWNER/NAME` (the block is kept in `poller.state_file`).

If the delete fails (the API down, the holder unreachable), the repo stays blocked and the delete is **retried every
cycle**, with the ALERT line repeated (`retrying every cycle`), until a count comes back, even if the repo has left
the lists meanwhile.

A condition that cannot be **read** this cycle (an endpoint that fails) is not a failure: the repo is skipped for
that cycle and nothing is deregistered, by the poller or by `recheck`. One repo's server error does not stop the
others being checked; only a rate limit backs off the whole cycle. After **4 consecutive** unreadable cycles (about
an hour at the cap), and again every 4 until a clean read, it prints `ALERT <repo> unreadable: not re-checked for N
cycles (<why>); nothing deregistered`, or `ALERT queue unreadable: ...` when the holder itself could not be
reached or refused. The counts are kept in the state file and reset on a readable cycle. The state file is written after every cycle
that ran (atomically, mode 0600), so a supervised loop keeps its blocks, counts and in-flight entries across a
restart. **A damaged state fails closed, never open:** each save also writes a last good copy,
`<state_file>.good` (atomic, 0600). On start:

* **neither file exists:** a first run, the only case that starts clean (that is how a first run is told apart);
* **the state file loads and validates** (strictly: any field of the wrong shape is a failure): it;
* **it is missing, truncated, corrupt or invalid but the good copy is fine:** the good copy, with
  `ALERT state the state file is ...; loaded the last good copy` each cycle until the next clean save;
* **both are unusable:** every repo the holder's queue reports, and every `OWNER/NAME` still legible in either
  file, is held **blocked** (no mint) and unreadable, with
  `ALERT state ... ; every repo held blocked until a clean cycle` each cycle. The first fully readable cycle
  (the holder re-gating every repo) lifts the hold; minting resumes the cycle after. A state rebuilt this way is
  never saved as the good copy.

In **every** load mode (the good-copy fallback and the hold included), a condition that **reads** as failed
still deletes that repo's runners and ALERTs, and its block is the real, sticky one that only `unblock` lifts; only
an **unreadable** condition deletes nothing.

The holder's `deregister` acts only on a repo in its own `allow_repos` or `watch_repos`, so a name planted in
the poller host's state file cannot reach any other repo the PAT administers. (To remove the runners of a repo that has left
the allowlist, keep it in `watch_repos`.) Every cycle that runs logs one line, `cycle ok: N repos, M queued jobs, U unreadable, B blocked, K minted`,
so a quiet poller is visibly alive. A runner host whose idle check fails or hangs (as opposed to answering busy)
gets no mint; the job is retried with backoff.
Every call the poller host makes to the holder (`queue`, `mint --stdout`, `deregister`) is bounded by `holder.timeout`
(default 300 s): a hung, dead or refusing holder counts as an unreadable cycle for every repo its last readable
`queue` covered, never stalls or stops the poller, and deletes nothing; a delete that times out is retried (above). `gb-actions deregister --repo OWNER/NAME` deletes a repo's runners by hand.
The laptop path and `mint` print the same `ALERT` line when GitHub's answer refuses a repo; under
`mint --stdout` the words go to stderr only (stdout is the code's pipe), and the poller host logs
`ALERT <repo> mint-refused` on a refused mint and re-checks at once, which names the condition.

**Path B has no token anywhere**, so a runner registered by the laptop script is gated **only at registration**.
The continuous re-check exists only while the poller host's poller runs (with the holder answering), and the repo is in the
holder's `allow_repos` or `watch_repos`. Without it, re-run the laptop path's checks yourself and `laptop --remove` a repo that fails them.

The runner helper has no GitHub token, so it applies 1 and its own allowlist (`helper.allow_repos`, else
`allow_repos`). **Removal is never gated** beyond the name's shape: the repo to take a runner away from is often
exactly one that left the allowlist or turned public.

**A code never appears in argv, output or a log.** A registration, removal or one-job code is read from stdin,
held in a `Secret` (whose repr is `Secret(<redacted>)`), passed to the next host over ssh **stdin**, and handed to
the official runner through the environment variable it reads as its input (`ACTIONS_RUNNER_INPUT_TOKEN`,
`ACTIONS_RUNNER_INPUT_JITCONFIG`), never as `--token` or `--jitconfig` on a command line, where any local user
could read it with `ps`. Output is only a repo, a host and an outcome word (`registered`, `removed`,
`already-registered`, `refused-forking-allowed`, ...). The one place a code touches a file is the one-job path: a
root-only file on `/run` (memory, not disk) that systemd reads as the unit starts and that is removed straight
after (by the unit's `ExecStartPost` and again by the helper).

**A slot per repo.** Each repo's registered runner runs in its own slot, so one repo's job cannot read another
repo's runner credentials (`.credentials`, `.runner`) or rewrite its `run.sh`, and one repo's job-completed hook
never empties a home another repo's job is using:

* **its own account**, `ghr-<h>`, where `<h>` is the first 10 hex characters of sha256 of the lower-cased
  `OWNER/NAME` (14 characters, inside the 32-character limit whatever the repo is called). A system account with
  no login shell, no sudo, no ssh key, and no group but its own;
* **an explicit uid** from `helper.slot_uid_min`..`helper.slot_uid_max` (default 1201-1299), given only when no
  user, no group and no other slot holds it and `find / -xdev ( -uid N -o -gid N )` prints nothing (a scan that
  cannot finish refuses): a plain `useradd` adopts an orphaned uid and every file it owns (step 6 below). On a busy
  host `find` exits 1 when a file goes between listing its directory and visiting it; an exit 1 whose every error
  line is `No such file or directory` counts as a finished scan, and any other error, or a timeout
  (`helper.uid_scan_timeout`, default 600 s, 1 to 86400), refuses. On a slow disk the walk may never finish inside
  any cap, so the helper first asks its **own uid census** (below): when that census is usable, a uid or gid it lists
  is taken, one it does not list is clear, and no walk runs; when it is not usable, the live walk runs exactly as
  before. If the
  account cannot be created after its group was, the helper deletes the group it has just made and refuses, so the
  gid and the name are not left held;
* **its own home**, `<slot_homes>/<h>` (default `/var/lib/gb-actions/homes/<h>`), and **its own runner directory**,
  `<root>/repo-<slug>`, both mode 0700 and owned by the slot's account. The home is made without ever following a
  link at its path: whatever is there must be a plain directory (`lstat`), and is removed; then it is created 0700,
  opened `O_DIRECTORY|O_NOFOLLOW` and given to the account through that descriptor (`fchown`). A link or a file there
  refuses (`refused-step-failed`) and nothing is chowned;
* **its own unit instance**: `gb-actions-runner@repo-<slug>` keeps its name; a per-instance drop-in
  (`/etc/systemd/system/gb-actions-runner@repo-<slug>.service.d/gb-actions-slot.conf`) sets `User=` and `Group=`
  to the slot's account, `HOME` to its home, the two hooks to the slot's own copies, and resets `ReadWritePaths=`
  to that slot's directory and home alone. Every other sandbox line of the template stays;
* **its own hooks** under `<root>/bin/slots/repo-<slug>/`, root-owned, with the slot's paths fixed when root writes
  them (the unit picks them, never the job): `job-completed.sh` empties only that slot's `_work` and that slot's
  home. The heavy-job lock stays one shared, exclusive lock for the host;
* **a line in the slot map**, `<root>/state/slots.json` (root-owned, 0600, in the 0700 state directory): the slot
  directory, the repo, the account, the uid, the home and the Docker mark. A map that is a link, not root's alone,
  unreadable or malformed refuses every register and remove: it fails closed. It is written durably: a fresh tmp
  file in the same directory (a stale one is removed, never followed), fsynced, renamed over the map, and the
  directory fsynced (as is every file the helper writes: the hooks, the drop-in, the units, the ownership-scan cache,
  and the poller's state file and its good copy).

**One at a time.** `helper register` and `helper remove` each hold an exclusive `flock` on `<root>/state/helper.lock`
from reading the slot map to the end of the plan, and read the map under it, so two runs at once (the wrapper's,
or the admin login's own `sudo`) cannot both pass the cap or the Docker rule. The code on stdin is read and checked
**before** the lock is taken (an empty or misshapen one refuses with `refused-bad-code`, as before), and a stdin
that has not delivered a complete code (to its end) within 30 s (`helper.code_read_timeout`, 5 to 300 s, for a worker whose
mint is slow: the wrapper streams the mint straight into stdin) refuses the same way, so a caller that holds stdin
open blocks nobody, itself included. The lock file is root's (0600, opened with `O_NOFOLLOW`: a planted link
refuses) in the root-only state directory. Before it is opened, the state directory and its parent (the runner
root) are each checked with `lstat`: a plain directory, not a link, not group- or other-writable, and (as root)
root's; otherwise the command refuses (`refused-step-failed`). Under root, a lock file that is not root's alone
refuses too. The helper runs under `umask 022`, so what root creates has exactly the modes
the plan names, whatever `sudo` handed down.

**The hooks' ancestors are root's alone.** Before a slot is touched, `<root>`, `<root>/bin`, `<root>/bin/slots` and the
slot homes' parent (`slot_homes`) must be plain directories (not links), not group- or other-writable, and (as root) owned by root; and before its unit
starts, the same holds for the slot's hook directory and both hooks. Otherwise the register refuses
(`refused-step-failed`); the first check runs before anything of the slot is changed (only a missing
`<root>/bin/slots` or `slot_homes` is created, 0755, ahead of it).

`helper check` runs every path in `forbidden_paths` as every runner account, and **as each slot's account against
every other slot's directory and home**; each one it can read or traverse (`test -r` or `-x`: a 0711 directory gives
away the names in it) is listed in `cross_slot_readable`, which must be `[]`. When the slot map cannot be read,
every slot-shaped answer (`cross_slot_readable`, `slots`, `slot_cap`, `docker_exclusive`, `legacy_shared_user`,
`jit_beside_slots`) reads `unknown`, never clean, and the ownership scan reports `incomplete` (`slot-map-invalid`).

**The cap.** A host takes up to `helper.max_slots` slots (default 6), legacy slots included; one more refuses with
`refused-host-full`. Registering a repo that already has a slot re-registers it (`config.sh --replace`), as before.
The slots' jobs still run one at a time, because every job takes the host's heavy-job lock: several repos queue on
one host instead of failing for lack of a runner. A one-job runner, which runs as the shared account, still refuses
while any registered slot is on the host, and the converse holds: a slot register refuses with
`refused-host-has-repo` while any one-job runner unit (`gb-actions-jit@*`) is active, and when systemd cannot be
asked. `helper check` lists the active ones (`jit_active_units`) and says whether one shares the host with a slot
(`jit_beside_slots`).

**Docker is one slot per host.** Membership of the `docker` group is root on the host, so a Docker slot could read
every other slot's credentials. A repo the **worker's own** config marks `"docker": true`
(`helper.repos.{OWNER/NAME}.docker`) must be the only slot on its host: registering it beside any other slot
refuses with `refused-docker-exclusive`, and so does registering any slot beside it. The rule is judged from the
host's **real** `docker` group too (its listed members, plus every account whose primary group it is): a register
that would leave more than one slot on the host refuses with `refused-docker-exclusive` while **any** account is in
the group but a marked Docker slot's own, whether the shared `gh-runner`, another slot's account or a person. Only
the Docker slot's account joins `docker`; `helper check` lists every member of the group (`docker_group`), the
runner accounts among them (`docker_members`), whether those are only the Docker slot's (`docker_members_ok`), and
`docker_exclusive: violated` when more than one slot shares the host with a Docker slot or any docker member. Rootless Docker per slot is a later item. Two Docker repos need a host each, and share none
with other repos.

**The residual.** A repo's own jobs can still touch **its own** runner between jobs: they run as the slot's account,
which owns the slot's directory. Re-register (remove, then register) on any suspicion, and prefer one-job runners.

**Legacy slots and the move.** A registered runner of the shared account (`helper.user`, `gh-runner`), from before
slots, is a **legacy slot**: a `repo-*` directory with a `.runner` and no line in the slot map. It counts toward the
cap, `helper remove` removes it (as the shared account, which stays for one-job runners), and a new registration of
the **same** repo moves it: the old unit is stopped, its directory replaced, and the slot's account registers with
`--replace`, which takes over the runner's name at GitHub. "The same" is read from the legacy runner's own
`.runner` (its `gitHubUrl`; the file holds no credential, and is opened without following a link): two names can
share a slot directory (`OWNER/b.c` and `OWNER/b-c`), so a legacy runner whose `.runner` names another repo, or
cannot be read, refuses (`refused-step-failed`) and is left as it is. `helper check` reports `legacy_shared_user: true` until no
legacy slot is left.

**The runner accounts hold nothing of the fleet's.** The shared account (`gh-runner`, for one-job runners and legacy
slots) and every slot's account are system accounts with no login shell, no sudo, not in the docker group (except a
Docker slot's own), no ssh key, no agent home and no token. List the paths none of them may read in
`helper.forbidden_paths`; `helper check` tests each one as each account.

**The units are a sandbox.** Both generated units (`gb-actions-runner@.service` for a registered runner,
`gb-actions-jit@.service` for a one-job runner) carry:

* `ProtectSystem=strict` with `ReadWritePaths=` only the runner's own directory and its account's home (a slot's
  drop-in narrows it to that slot's directory and home), plus
  `PrivateTmp`, `ProtectHome` (no `/home`, no `/root`), `NoNewPrivileges` and `KillMode=control-group`;
* a private `/dev/shm` (`TemporaryFileSystem=/dev/shm:mode=1777`: browsers need one, and the host's would be shared
  by every slot) and `ProtectProc=invisible` (a job sees no other account's processes in `/proc`). Other slots'
  directories and homes are not also hidden by `InaccessiblePaths=`: each is 0700 and another account's, which
  `helper check` tests, and a per-slot list would have to be rewritten into every other slot's drop-in on each
  register and remove;
* `IPAddressDeny=10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 fc00::/7 fe80::/10`: a job reaches the
  internet, not the LAN. Loopback stays open (tests start local servers). A DNS resolver on the LAN goes in
  `helper.dns_allow`, which becomes `IPAddressAllow=` and wins over the deny;
* `MemoryMax=` / `CPUQuota=` / `TasksMax=` from `helper.memory_max` (default `2G`), `helper.cpu_quota` (`200%`) and
  `helper.tasks_max` (`512`);
* the two job hooks, below.

**Every job takes the host's heavy-job lock, and never runs without it.** `ACTIONS_RUNNER_HOOK_JOB_STARTED` runs
`job-started.sh`, which takes an exclusive `flock` on `helper.heavy_lock` before the job's first step and keeps it (a
background holder, with the hook's output closed so the runner does not wait on it) until `job-completed.sh` lets
go, or until the job's worker process ends, which is how a **cancelled** job releases it. It never fails open:

* before a runner starts, the unit's root `ExecStartPre=+` runs `ensure-heavy-lock.sh`, which creates the lock file
  if it is missing (after a reboot cleans `/tmp`, say): with `O_EXCL`, never through a link, owned by
  `helper.heavy_lock_owner` (the account whose own heavy work takes the same lock), mode 0644 so the runner user
  can open it to lock it. The unit then binds it in read-only, with no `-`: without the file the unit does not start;
* inside a job, a lock file that is still missing is created (`O_CREAT|O_EXCL`, mode 0600) where the runner user
  can, and one that is a link, not a plain file, unreadable, or not free within `helper.heavy_lock_wait` seconds
  (default 5400) **fails the job** instead of running it.

**A light repo can opt out, by the worker's own config only.** `helper.repos.{OWNER/NAME}.heavy_lock: false` writes
that repo's slot `job-started.sh` with no lock, so its jobs never queue behind the host's heavy work (a sub-second
board job once waited 48 minutes behind a build, and a wait past `heavy_lock_wait` fails the job). The default is
`true`, any value but a boolean refuses with `bad-config`, and the slot's hook is written at its `helper register`, so
re-register the repo after changing it. One-job runners always take the lock. Mark only repos whose jobs are truly
light: an opted-out job runs beside a build with nothing but the slot's own `memory_max` and `cpu_quota` between them.

**Why 0644 and not 0600 for the shared lock:** a 0600 file opens for one account only, and the lock is shared by two
(the host's npm wrapper and the runner user). On a shared runner VM whose npm wrapper locks
`/tmp/fleet-heavy-1000.lock` as uid 1000, set `heavy_lock` to that path and `heavy_lock_owner` to `1000`: in sticky
`/tmp` the wrapper's own `flock` can open (with `O_CREAT`) only a file its own account owns. **Known gap:** the bind
holds the file that existed when the unit started; if `/tmp` cleaning deletes it while the unit runs and the
wrapper makes a new one, the two stop excluding each other until the unit restarts. Moving the wrapper's lock out
of `/tmp` (for example to `/var/lib/gb-actions/heavy.lock`) closes it; `helper check` reports the lock `present` or
`missing`.

**A one-job runner that never gets a job is reaped.** A one-job runner takes *any* queued job of its repo whose
labels match, and one minted for a job that was then cancelled, or taken by another runner, would sit idle and keep
the host busy. `job-started.sh` marks the runner home when a job begins; `helper check` (which the poller runs
before every mint) stops a one-job runner that has been up longer than `helper.jit_idle_max` seconds (default 900)
without that mark, which wipes its slot. GitHub still lists that runner, offline, until it expires it.

**No queued job starves.** The poller remembers which job it minted for, but GitHub may give that runner another
job. Once the host's in-flight entry lapses (`poller.inflight_ttl`, default 900 s) with the job still queued, the
job is eligible again; the host's idle check is what stops a second runner while the first one lives. A failed or
refused mint is retried with backoff (the interval, doubling, capped at 900 s), never dropped.

**Every job starts clean.**
* One-job runners (`--kind jit`): the runner directory is a fresh copy of the pinned archive. When the job ends, the
  unit's `ExecStopPost` runs `wipe-slot.sh` as root, which deletes the whole directory and empties the runner
  user's home.
* Registered runners (`--kind registration`, path B): the slot's own `job-completed.sh` empties that slot's work
  directory and that slot's home after every job, and nothing of any other slot. The hooks and the wipe script are
  root-owned, so a job cannot edit them. What a job can still reach is its own slot's runner directory (it runs as
  the slot's account): **re-register (remove, then register) on any suspicion**, and prefer one-job runners.

**The config is a root-equivalent input.** Run as root, `gb-actions` refuses a config file that is not root-owned
or is group- or other-writable, and the same for every directory above it (symlinks resolved). `helper.root` and
`helper.home` (and `helper.slot_homes`) must be absolute and normalized, must not contain each other, and must be outside the system's trees:
not `/`, `/var`, `/opt`, `/srv`, `/tmp`, `/mnt` or `/media` themselves, and nowhere under `/etc`, `/usr`, `/bin`,
`/sbin`, `/lib*`, `/boot`, `/proc`, `/sys`, `/dev`, `/run`, `/home`, `/root` or `/var/lib`, except under
`/var/lib/gb-actions/` (the default home is `/var/lib/gb-actions/home`).

**Runner self-update: allowed.** A registered runner updates itself when GitHub ships a new version, which replaces
the sha256-pinned archive: the pin covers the first install only. The alternative, `--disableupdate`, breaks the
runner within weeks because GitHub stops serving jobs to old versions. Re-pin `runner_version` and
`runner_sha256` when you rebuild a host.

**The pipeline starts on the poller host, which holds no PAT** (the holder cannot reach the runner hosts; the poller host reaches
both). For each mint the poller on the poller host:

1. asks the runner host whether its one-job runner is idle (`ssh host sudo -n gb-actions helper check --jit-idle`),
   and mints nothing for a busy one;
2. starts `ssh holder gb-actions mint --stdout --repo R --host H` and
   `ssh host sudo -n gb-actions helper register --repo R --kind jit`, with the first one's stdout handed to the
   second as its stdin. The poller never reads that pipe: the one-job code crosses only a kernel pipe between two
   ssh processes, never the poller's memory, a file, an argv, a log or a pane (both stderrs go to /dev/null).

The holder never opens an ssh connection. The residual: a process on the poller host under the same account could read
that pipe through `/proc/<pid>/fd` while it is open; that is one one-job config, for one job. Hardening, not
required: make the poller host's key on the holder a forced command limited to `gb-actions queue|mint --stdout|recheck|
deregister`, so the poller host's key cannot read the PAT file there either.

**The token goes to `https://api.github.com` and nowhere else.** The base is pinned in code (the config's `api`
key is ignored), and a redirect is never followed (urllib would replay the `Authorization` header to its target).

**The PAT lives on exactly one machine, which runs no CI jobs.** The holder is a config choice
(`minter.holder`), and the minter refuses to read the PAT unless it is private to that holder:

* `windows-user`: a file in the holding user's profile (for example
  `%USERPROFILE%\.config\fleet\gh-runner-registration`), owned by that user (or SYSTEM or Administrators), whose
  ACL grants **nothing** to anyone but that user, SYSTEM and Administrators: no inherited Users entry, no
  Everyone, no other account. Read with PowerShell's `Get-Acl` (the file is not opened) and judged by a pure
  function, `windows_acl_problem`; anything it cannot parse refuses. The holder's **config** must pass the same
  rule, because whoever can edit `hosts` could send one-job codes to a machine of their own.
* `posix-root`: a regular file (not a link) owned by root, mode exactly 0600, read by the minter run as root.

The PAT reaches only the `Authorization` header of an https request to GitHub: never argv, never a log, never
another file. Every runner host only ever receives a one-job config, which GitHub deletes after its one job, so a
compromised runner host holds nothing that lasts. The minter checks the name and the allowlist **before** it reads
the PAT, and the API gate before it mints.

## Which path registers a runner

| path | who mints | the runner | when to re-run |
|---|---|---|---|
| **A: one-job (JIT)** | a minter on the one machine that holds the fine-grained token | registered for exactly one job, then GitHub deletes it | never: each job gets a new one |
| **B: the laptop script** | you, with your own `gh` login, one registration token per repo (valid about an hour) | registered **once per repo**, not one-job, `--replace` on a re-run; the job-completed hook wipes between jobs | a new repo, or a rebuilt host |

A is the path CI depends on. Under B the runner cannot re-register itself after a job, because nothing on the host can mint another token; that
is why it stays registered and why the hook does the cleaning. B is a bootstrap, not the way CI should depend on
you.

## The config

One JSON file per host, `root:root`, mode 0644, in a root-owned directory: `/etc/gb-actions/config.json`, or
`$GB_ACTIONS_CONFIG`, or `--config`. It holds no secret.

```json
{
  "enabled": true,
  "allow_repos": ["OWNER/exercise-snacks"],
  "personal_owner": "OWNER",
  "helper": {
    "host": "host-a",
    "os": "linux",
    "user": "gh-runner",
    "root": "/opt/gh-actions",
    "home": "/var/lib/gb-actions/home",
    "runner_version": "2.321.0",
    "runner_sha256": "<the sha256 of actions-runner-linux-x64-2.321.0.tar.gz from the release page>",
    "forbidden_paths": ["/root", "/srv/agent-home/.ssh"],
    "dns_allow": [],
    "memory_max": "2G",
    "cpu_quota": "200%",
    "tasks_max": "512",
    "heavy_lock": "/tmp/fleet-heavy-1000.lock",
    "heavy_lock_owner": "1000",
    "heavy_lock_wait": 5400,
    "ffmpeg_path": "/opt/ffmpeg-lgpl/bin/ffmpeg",
    "ffmpeg_version": "7.1.1",
    "node_major": 22,
    "min_free_mb": 3072,
    "jit_idle_max": 900,
    "slot_homes": "/var/lib/gb-actions/homes",
    "slot_uid_min": 1201,
    "slot_uid_max": 1299,
    "max_slots": 6,
    "repos": {"OWNER/castapp": {"docker": true}, "OWNER/board": {"heavy_lock": false}}
  }
}
```

Up to `max_slots` repos per host, each in its own slot; a repo under `repos` with `"docker": true` is the only slot
on its host. Labels are always `self-hosted`, `linux` and the host name, plus any `extra_labels`, and the official
runner adds its own `self-hosted`, `Linux` and `X64`: a workflow selects the host with
`runs-on: [self-hosted, linux, host-a]` or `[self-hosted, linux, x64, host-a]`. Every slot on a host carries the
same labels; a registered runner belongs to its own repo, so the same labels never let one repo's job reach another
repo's runner.

The PAT's holder has its own config, with the runner hosts it delivers to and the poller (off until you turn it
on). On the Windows holder it lives at `%ProgramData%\gb-actions\config.json`, or wherever
`$GB_ACTIONS_CONFIG` or `--config` points:

```json
{
  "enabled": true,
  "allow_repos": ["OWNER/exercise-snacks", "OWNER/jobroom"],
  "personal_owner": "OWNER",
  "minter": {"holder": "windows-user", "holder_account": "<machine>\\<holder>",
             "pat_file": "C:\\Users\\<holder>\\.config\\fleet\\gh-runner-registration"},
  "hosts": {"host-a": {"os": "linux"}}
}
```

The holder knows each host's labels, not how to reach it. Fabric's config has no `minter` and no secret; it says
how to reach the holder and the hosts, and turns the poller on:

```json
{
  "enabled": true,
  "holder": {"ssh": ["ssh", "-T", "-o", "BatchMode=yes", "--", "<holder>@<windows-host>"],
             "command": ["C:\\ProgramData\\gb-actions-bin\\gb-actions.cmd"]},
  "hosts": {"host-a": {"os": "linux", "ssh": ["ssh", "-T", "-o", "BatchMode=yes", "--", "gh-admin@host-a"]}},
  "poller": {"enabled": false, "interval": 60, "max_backoff": 900, "max_per_cycle": 4,
             "state_file": "/var/lib/gb-actions/poll-state.json"}
}
```

`minter.holder_account` records which account holds the PAT (`holder-check` shows it). Today that is the operator's
own interactive account on the holder, so every process running as that account there can read the PAT: accepted,
and to be moved to a dedicated local account (the ACL then grants that account alone) when convenient.

Every ssh argv must carry `BatchMode=yes` and end `--`, target. Its `helper` defaults to
`sudo -n /usr/local/bin/gb-actions helper`; every remote word must be a plain word (ssh joins them into a shell
line), and the code is never one of them.

## Host prerequisites

Installed **by root at setup**, because the runner user has no sudo and a job cannot install system packages:

* **Node 22** on the default `PATH` (`node --version` major is checked against `node_major`).
* **Playwright's Chromium system libraries**: run `npx playwright install-deps chromium` once, as root. (The browser
  itself a job downloads into its own home; the libraries it cannot.) Not probed by `helper check`.
* **3 GB or more free memory** (`min_free_mb`, read from `MemAvailable`).
* **The pinned LGPL ffmpeg** a job may need (`ffmpeg_path`, `ffmpeg_version`; `ffmpeg -version`'s first line must
  name that version). The units export its path as `GB_ACTIONS_FFMPEG`.

`helper check` reports each under `prerequisites`.

## Operator steps: before the first host (needs the security review first)

**Deregister the old galaxy-brain runner on the poller host first.** galaxy-brain is public, and a runner registered to it
on the poller host (registered 2026-10-01) would run a fork's pull request there. With your own login (not done by this
tool; `gb-actions` refuses galaxy-brain by name):

1. In GitHub: galaxy-brain, Settings, Actions, Runners; pick the runner that names the poller host; "Remove runner"; follow
   the page (it gives a removal command; on the poller host run it, or just stop and delete the runner's service and
   directory afterwards).
2. Or with the API: `gh api repos/OWNER/galaxy-brain/actions/runners --jq '.runners[] | [.id, .name, .status] |
   @tsv'` to find its id, then `gh api -X DELETE repos/OWNER/galaxy-brain/actions/runners/ID`. Then, on the poller host, stop
   and disable the runner's service (`svc.sh stop` and `svc.sh uninstall` in its directory, as root) and delete the
   directory.
3. Check: the same `gh api .../actions/runners` lists no runner.

## Operator steps: a Linux runner host (needs the security review first)

1. Install a **root-owned** copy of `gb-actions` from the reviewed commit, so the code root runs cannot be edited by
   the agent user: `git archive <reviewed sha> galaxy-brain | sudo tar -x -C /usr/local/lib/gb-actions`, then
   `sudo ln -s /usr/local/lib/gb-actions/galaxy-brain/bin/gb-actions /usr/local/bin/gb-actions`.
2. Install the prerequisites above, as root.
3. Write `/etc/gb-actions/config.json` as above.
4. `sudo gb-actions helper install` prints the plan. Read it, then `sudo gb-actions helper install --yes`.
5. `sudo gb-actions helper check --scan`: the user exists, the archive is there, `forbidden_readable` and
   `cross_slot_readable` are empty, `legacy_shared_user` is false (or a legacy slot is still to be moved),
   every prerequisite is ok, `heavy_lock` is `present`, and `foreign_owned_system_files` is `status: complete,
   count: 0`.
6. Create the admin login (`gh-admin`, or `helper.admin_user`) **with an explicit, unused uid**, after making sure
   no file already belongs to it or to no one. An archive extracted as root with numeric owners (a Node tarball, say)
   leaves files owned by a uid that has no account, and the next plain `useradd` adopts that uid and with it every
   such file: on two hosts the admin login came to own 5,864 files under `/usr/local`, including `/usr/local/bin`,
   which root runs.
   * `find /usr /opt /etc -xdev -nouser` must print nothing; `chown -h root:root` anything it does print;
   * pick a uid, e.g. 1101, and check `find / -xdev -uid 1101` prints nothing;
   * `useradd --uid 1101 --create-home --shell /bin/bash gh-admin` and lock its password (`passwd -l gh-admin`).
   `foreign_owned_system_files` lists files under `/usr`, `/opt` (outside the runner root) and `/etc` owned by the
   runner user, a slot's account, the admin login, or no account: one `find -xdev`, stopped at 50 hits, and killed with its whole
   process group at a hard cap (`helper.foreign_scan_timeout`, default 60 s; a scan that hits it is why the daily
   service exits 2 on a slow disk, so raise it there). It is slow, so it runs only in `helper check --scan` (at
   install) and from the daily `gb-actions-scan.timer` the install enables, whose service runs `helper scan` (the
   scans and nothing else: no probes, no reap) in a sandbox: `ProtectSystem=strict` with only `<root>/state`
   writable, `ProtectHome=read-only` and no `PrivateTmp` (the census below must see the real `/home`, `/root` and
   `/tmp`, read-only), `PrivateDevices`, `NoNewPrivileges`, `PrivateNetwork=yes`,
   `IPAddressDeny=any`, `RestrictAddressFamilies=AF_UNIX`, memory/CPU/task caps and idle priority; the result is cached (root-only) under
   `<root>/state/foreign-scan.json`, and plain `helper check` reports that cache with its age (`stale` past 26 h,
   `never-scanned` before the first). A scan that hit the cap or failed reports `status: incomplete` with the
   reason, never `count: 0`. The pre-mint call (`helper check --jit-idle`) never scans. It must read `status:
   complete, count: 0`.

   **The uid census.** The same daily service also walks the root filesystem once (`find / -xdev -printf '%U %G'`,
   capped at `helper.uid_census_timeout`, default 3600 s; the unit's `TimeoutStartSec` covers both caps) and records
   every uid and gid that owns a file there, with `complete: true` and its finish time, in
   `<root>/state/uid-census.json` (root, 0600, through the durable writer). A census that times out or fails writes
   `complete: false` with the reason and no sets, so no older complete census outlives a failed run, and
   `helper scan` reports `uid_census: {status: incomplete, reason}` and exits 2. The uid check uses a census only
   when it is a regular file (lstat, then opened `O_NOFOLLOW`), root's, mode 0600 or tighter, `complete: true` for
   `/` with `-xdev`, and finished within `helper.uid_scan_max_age_hours` (default 24, 1 to 168) and not in the
   future; anything else (missing, stale, partial, a link, wrong owner or mode, unparsable) means the live walk.
   **Turning the census off.** On a host whose disk cannot afford a daily walk of `/` (a single HDD shared with
   other work), set `helper.uid_census: false`. The daily service then runs only the system-file scan, writes
   `complete: false, reason: disabled` (so a census from before the switch is never used), reports
   `uid_census: {status: disabled}` and exits 0; a register that creates a NEW slot account (the only one that
   checks a uid) walks `/` itself, bounded by `helper.uid_scan_timeout` and refusing when it cannot finish. That
   walk runs under `nice -n19` and `ionice -c3`, and with `helper.uid_walk_read_max` set (e.g. `"20M"`) inside a
   `systemd-run --scope` with `IOReadBandwidthMax=/ <rate>` (at least 1M), which caps it on any I/O scheduler.
   On an HDD, seeks rather than bytes are the cost: `helper.uid_walk_read_iops` (10 to 100000) adds
   `IOReadIOPSMax=/ <n>`. Either cap puts the walk in its own scope, outside the helper's cgroup, so the scope
   carries `RuntimeMaxSec=<uid_scan_timeout + 30>` and ends with the walk even if the helper is killed. A slow
   cap can need a larger `uid_scan_timeout`. The scan unit has `Nice=19` and `IOSchedulingClass=idle`, but the idle class is honoured
   only by the BFQ I/O scheduler (`cat /sys/block/<dev>/queue/scheduler`); it also has `MemorySwapMax=0`, so at
   its `MemoryMax` it reclaims cache rather than swapping. Re-run `helper install` to pick up the unit change.
   **What the census does not see.** It covers `/` with `-xdev`: the root filesystem only, exactly what the live
   walk covers (the same `-xdev` limit). Files on any other filesystem (a separate `/home`, `/var`, `/opt`, `/srv`, a
   data disk) are in neither. So before the first register on a host, the operator checks `findmnt -rn -o TARGET,FSTYPE`
   (or `df -x tmpfs -x devtmpfs`): on a single-filesystem host nothing more is needed; with other real filesystems,
   run `find <mount> -xdev \( \( -uid +1200 -uid -1300 \) -o \( -gid +1200 -gid -1300 \) \) -printf '%U %G %p\n'`
   on each (the default slot range 1201-1299; use `helper.slot_uid_min`..`slot_uid_max`). For each line, give the file
   to root with `chown -h root:root` ONLY if its uid or gid has no account (`getent passwd N` and `getent group N`
   both print nothing): a file whose uid or gid is a real account in that range belongs to that account, so leave it,
   and keep that uid out of the slot range instead. Or keep runner hosts to one filesystem. **Accepted residual:** a uid handed to a file after the census, within `uid_scan_max_age_hours`, is not
   seen until the next census.
7. Give the ssh login that registers runners exactly this sudo rule and nothing else (no `SETENV`), in
   `/etc/sudoers.d/gb-actions`:
   `gh-admin ALL=(root) NOPASSWD: /usr/local/bin/gb-actions helper register *, /usr/local/bin/gb-actions helper remove *, /usr/local/bin/gb-actions helper check *`.
8. On each allowlisted repo: "Run workflows from fork pull requests" off, no collaborator but you (a personal
   repo), or "Allow forking" off (an organization's).
9. Register (path B, from your laptop): `gb-actions laptop OWNER/exercise-snacks --ssh gh-admin@host-a --dry-run`,
   then again without `--dry-run`. The output is one line per repo.
10. Run the first-host smoke below and record it **before** any workflow's push or pull-request trigger comes back.
11. Remove a runner whenever its repo leaves the allowlist or changes visibility:
    `gb-actions laptop OWNER/NAME --ssh gh-admin@host-a --remove`.

## Operator steps: the PAT's holder on Windows (needs the security review first)

The holder mints and polls; it runs no CI job and is no runner host.

1. Install `gb-actions` from the reviewed commit somewhere only Administrators can write, with Python 3.8 or
   later (from `git archive <reviewed sha> galaxy-brain`), and a wrapper that runs it, for example
   `C:\ProgramData\gb-actions-bin\gb-actions.cmd` (`@echo off`, then Python on `bin\gb-actions` with `%*`).
   **The wrapper's path must have no spaces**: the poller host's `holder.command` is a list of plain words (ssh joins them
   into one remote command line), so `C:\Program Files\...` is refused; use a space-free directory or a name on
   the holder's PATH.
2. The PAT file: in the holder's profile, then lock it to the holder:
   `icacls <pat file> /inheritance:r /grant:r "%USERNAME%:R" "*S-1-5-18:F" "*S-1-5-32-544:F"`. Check with
   `(Get-Acl <pat file>).Sddl`: one entry for the holder, `SY`, `BA`, and nothing else.
3. The config as above, locked the same way (`/grant:r "%USERNAME%:F"` in place of read).
4. `gb-actions holder-check`: the holder, its account, the file path and `pat_file_check: ok`. No ssh key on the
   holder and no scheduled task: the holder only answers the poller host's ssh.
5. On the poller host: its config as above, and the poller host's key in each runner host's `gh-admin` `authorized_keys`, limited
   by the host's sudo rule (runner-host step 7) to `helper register|remove|check`.
6. By hand first, from the poller host: `gb-actions poll --once` with `poller.enabled` true and one queued job, or the two
   halves yourself. Then run `gb-actions poll` on the poller host under a supervisor (a systemd user unit). Its log lines are
   one per decision, never a code; an `ALERT` line names the repo and the condition.
7. Rotate the PAT before it expires: replace the file's content (the ACL stays), then revoke the old token.

## The first-host smoke (record it before any trigger is switched back on)

No fake covers these. On the first host, after step 9, record each outcome with the date and the reviewed sha in
the run-record directory for runner reviews (`testbox-runs/`), and switch no push or pull-request trigger back on
until every line passes:

1. **The token is never visible.** While step 9 runs, on the host, as root:
   `while :; do ps -eo user,args | grep -E 'config\.sh|Runner\.' | grep -v grep; sleep 0.2; done`. No line carries
   `--token` or a token-shaped argument. The runner then registered (`helper check` says `active`), so it read
   `ACTIONS_RUNNER_INPUT_TOKEN`.
2. **A dispatched no-op job runs.** In the repo, a workflow with `on: workflow_dispatch` and one step,
   `runs-on: [self-hosted, linux, host-a]`, that prints `id -un; hostname`. Dispatch it; record the run URL and the
   log line (the slot's `ghr-` account, the host).
3. **The sandbox holds, from inside a job.** In the same dispatched workflow, steps that must each FAIL and say so:
   write a file into another runner directory under the root; list another slot's directory and home (with a
   second repo registered on the host); read each `forbidden_paths` entry;
   `curl -m 5 http://192.0.2.1/` (any LAN address); and one that must pass: `curl -sI https://github.com`.
4. **The hooks.** The next job finds the work directory and the home empty (`ls -A ~ | wc -l` prints 0), and the
   heavy-job lock was held during the job (`flock -n <heavy_lock> true` fails on the host while the job runs).
   Cancel a running job: the lock is free again within seconds. Reboot, then `helper check` says
   `heavy_lock: present`.
5. **`gb-actions helper check`** output, pasted whole: no secret is in it.
6. **On the poller (the poller host):** the holder's `command` (`gb-actions.cmd` above, in a space-free directory) is a wrapper that prints nothing
   of its own (`@echo off`, no banner), or its echo lands in the code's pipe and the host refuses it. Then plant a
   failure (add a collaborator, or turn the fork-PR setting on), and record from the poller host's log the `ALERT` line and
   its `runners deregistered: N`, and that `GET .../actions/runners` lists none; then `unblock`.

## What is not tested on a real host

The tests run every plan through a recording executor, run the generated hook, lock and wipe scripts for real in a
temporary directory (the lock against a real `flock`), and fake GitHub and ssh. Not exercised against the real
thing, and the first-host smoke is where each is checked: the official runner reading its input from
`ACTIONS_RUNNER_INPUT_*`; systemd starting the generated units (`ProtectSystem=strict`, `IPAddressDeny`, the
limits, the lock bind, a slot's drop-in resetting `ReadWritePaths=` and setting `User=`, the private `/dev/shm` and `ProtectProc=invisible`); `groupadd`, `useradd` and
`userdel` with an explicit uid, and the `find / -xdev` uid check on a real filesystem; the runner tolerating its work directory being emptied by its own
job-completed hook; the runner leaving the started hook's background lock holder alone until the job ends.
Nothing has run on Windows at all: the PowerShell `Get-Acl` read of the PAT and config ACLs (the SDDL rule is tested
on fixture strings; PowerShell is called by its absolute path under `%SystemRoot%`), and `mint --stdout` writing
binary-clean to stdout through Windows OpenSSH. The relay's pipe between two real ssh processes is tested with fake
processes only (that the poller hands the pipe on and never reads it).
