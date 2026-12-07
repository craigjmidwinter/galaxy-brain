# Cloud runners: a throwaway machine, your credentials, your cap

`gb cloud` starts a short-lived virtual machine on your own cloud account (AWS or DigitalOcean, whichever `cloud.json` names), installs Galaxy Brain on it from a commit you pinned, and destroys it when its time is up. It is
**off** until you create one file, it spends **your** money with **your** credentials, and it never joins the machine to anything: the machine is up and idle until you run
`gb admit` yourself. Nothing here talks to anyone's account but yours.

## What it will and will not do

- It does **not** ship with credentials, a default budget, a default machine type or a default lifetime. Every number below is yours to set, and a missing one is a refusal.
- It reads credentials only from the environment and from the `aws` CLI's own configuration. It writes none of them anywhere: not into `cloud.json`, not into the ledger,
  not into the machine's user-data, not into any message it prints (a test plants recognisable fake credentials and checks every line `gb cloud` prints, every
  argument it hands the `aws` command, and the ledger, the one file it writes).
- It starts the `aws` command only after `cloud.json` has been read and passed every check. Without the file, every subcommand exits 2 and calls nothing.
- It never terminates a machine that does not carry your owner tag. `destroy` asks the provider about the machine first and refuses one without the tag.
- The cloud-init it hands the machine carries no secret and does not admit the machine. **Admission stays manual.**

## Turn it on

Create `<state>/cloud.json` (the state directory is `~/.fabric` unless you set it elsewhere). It must be a regular file you own, not a symlink, and not writable by group or
other (`chmod 600`). `provider` picks the adapter, and each provider has its own required fields and formats (the table below); none has a default. Every field the provider
needs is required, except `user` on AWS (the machine's login user, `ubuntu` when absent), `claude_code_version` (a pinned `x.y.z`, needed only by `build-image`, below) and the
`autoscale` block (below). The example is AWS; the DigitalOcean one is in its own section.

### Providers

| `provider` | `region` | `image` | `owner_tag` may hold | extra required | `allowed_types` are | images (`build-image`, `images`) | credentials, from the environment only |
|---|---|---|---|---|---|---|---|
| `aws` | `us-east-1` style | an `ami-...` id | plain names (letters, digits, `. _ -`) | none (`user` optional, default `ubuntu`) | EC2 types with a price in the table (`t3.nano` .. `t3.large`) | yes | `AWS_PROFILE`, or the key variables, and the CLI's own config |
| `digitalocean` | a slug such as `nyc3` | a slug (`ubuntu-24-04-x64`) or a numeric id | letters, digits, `-` and `_` (a droplet tag is one string, so no `.`) | **`user`** (no default: see below) | droplet sizes with a price in the table (`s-1vcpu-512mb-10gb` .. `s-2vcpu-4gb`) | no | `DIGITALOCEAN_ACCESS_TOKEN` only |

A provider name this build does not have, a missing field, or a value in another provider's format is a refusal that names the field and the provider, before anything is called.
Another provider is added by one row in `config.PROVIDERS`, one class in `cli.PROVIDER_CLASSES`, and its runner in `runner.py`; a test fails if the two tables disagree.

```json
{
  "provider": "aws",
  "region": "us-east-1",
  "cap_usd": 2.00,
  "window_hours": 24,
  "max_instances": 2,
  "max_ttl_hours": 4,
  "allowed_types": ["t3.micro", "t3.small"],
  "owner_tag": "gb=testbox",
  "image": "ami-0123456789abcdef0",
  "repo_url": "https://example.test/org/galaxy-brain.git",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

| field | meaning |
|---|---|
| `cap_usd`, `window_hours` | the most the machines may cost, counted over a rolling window. What a machine **may** cost is reserved when it is created (hourly price x the lifetime you asked for) and counts at once; what ended machines cost inside the last `window_hours` counts too. |
| `max_instances` | the most machines that may carry the owner tag at once, counted from what AWS lists, not only from `gb`'s own memory. |
| `max_ttl_hours` | the longest any machine may be asked to live. |
| `allowed_types` | the only instance types that may be started. Prices come from a small table inside `gb` (t3.nano to t3.large, on-demand, instance-hours only); a type with no price is refused. |
| `owner_tag` | `key=value`. Every machine carries it, and it is the **only** thing that lets `gb` list, count, reap or destroy a machine. Make your IAM policy allow the destructive calls only on resources carrying this tag, so even a bug in `gb` cannot touch the rest of the account. |
| `image`, `repo_url`, `ref` | the machine image, an `https` repository URL, and a **full 40-hex commit** (never a branch: a branch can move under a machine nobody is watching). |

Your credentials come from the usual places (`AWS_PROFILE`, the environment, the shared credentials file). For `create`, `list`, `reap`, `destroy` and `kill` the IAM
identity needs `ec2:RunInstances`, `ec2:CreateTags` (the tags are set in the launch call itself), `ec2:DescribeInstances` and `ec2:TerminateInstances`. The image commands
(`build-image`, `images`) also call `ec2:StopInstances`, `ec2:GetConsoleOutput`, `ec2:CreateImage`, `ec2:DescribeImages`, `ec2:DescribeImageAttribute`,
`ec2:DescribeSnapshots`, `ec2:DeregisterImage` and `ec2:DeleteSnapshot`; leave those out of the policy if you never build an image.

## Use it

```
gb cloud price  --type t3.micro --ttl-hours 1        # the reservation and the headroom; calls nothing
gb cloud create --type t3.micro --ttl-hours 1 --yes  # starts one machine; refuses without --yes
gb cloud list                                         # what AWS says carries your tag
gb cloud reap                                         # destroy what has passed its time
gb cloud destroy <id>
gb cloud kill --yes                                   # destroy every MACHINE the tag marks, then refuse new creates until `gb cloud reset`
gb cloud reset                                        # lift the kill switch
gb cloud images                                       # the images that exist and what they cost a month (below)
```

`price`, `list` and `images` take `--json`. `destroy` refuses, exit 1, a machine that exists without your owner tag, and terminates nothing. An id
the provider reports as already gone (terminated, or never there) is answered `destroyed <id>`, exit 0, with no terminate call: destroying is idempotent.

**Exit codes:** `0` done; `1` a refusal by the cap, the limits or the provider (the cap or `max_instances` would be passed, a type not in
`allowed_types` or with no price, a TTL over `max_ttl_hours`, the kill switch, a machine without your tag, a public image, an AWS error); `2` not
allowed to run at all (no `cloud.json`, an unsafe or incomplete one, an unknown key, a bad argument such as a TTL that is not positive, a `ref`
that is not a full sha, a `claude_code_version` that is not `x.y.z`, or `--yes` missing). Nothing is called on an exit 2.

`price` reads only `gb`'s own ledger: it asks AWS nothing, so its headroom does not count an image or a machine `gb` does not remember. `create` checks both against the
cap before it starts anything, so `price` can show headroom that `create` then refuses. `kill` destroys machines, **not images**: an image keeps its monthly storage cost
(below) after a kill.

## A prebuilt image (optional)

Installing from scratch takes minutes. `gb cloud build-image --type T --ttl-hours H --yes` builds a **private** machine image once, and `create` then uses it.

- It starts a build machine from your `image` (a Debian or Ubuntu image: the build installs with `apt`), through the same cap and limits as any machine, and installs git, tmux,
  node and python, **Claude Code as a package at the version you pin in `claude_code_version` (never logged in)**, and the stack at your pinned `ref` (the repository's
  `install.sh`, every layer).
- It then **scrubs** the machine: SSH host keys, every `authorized_keys`, `machine-id` (emptied), cloud-init state and logs, login records (`wtmp`, `btmp`, `lastlog`), `auth.log`, `syslog`, the `dpkg` and `apt` logs, the persistent journal, the systemd random seed, shell histories, `~/.claude*` and any `.credentials*`,
  the state directories of Galaxy Brain and Brainstem, `/tmp`, package caches, plus SSH private keys, `.aws`, `.netrc` and `.git-credentials`. A **check** then looks for each of
  those, and the machine reports on its console that the check passed. **If it did not, or says nothing, no image is made** and the build machine is destroyed.
- The image and its snapshots are tagged `gb=testbox` (your `owner_tag`), `gb-commit=<sha>` and `gb-install-sha=<sha256 of the install.sh the machine ran>`. **They are never
  made public:** `gb` has no code that changes who can launch an image, and it refuses (loudly) to list or use one that has been made public.
- At most **two** are kept. Building a third removes the oldest and its snapshot, and only things carrying your owner tag are ever removed. **No `gb cloud` command removes an
  image otherwise** (`kill` does not): to stop paying for one, deregister it and delete its snapshot in your AWS account.
- `create` launches from the newest image whose `gb-install-sha` equals the sha256 of today's `install.sh`; with none, it falls back to the cloud-init install and says so.
  Building is always an explicit command.
- A machine from an image makes its **own** host keys, machine-id and node identity at first boot, and **admission stays manual**.

**What an image costs:** a snapshot of about 8 GB is about **$0.40 a month per image, every month it exists**, running machines or not (so about $0.80 with two). Unlike an
instance-hour it is not under the TTL, so the cap counts it differently: **every image that exists reserves a full month of storage against `cap_usd`, outside the rolling window,
until the image is removed**, and `build-image` reserves the month for the image it is about to make before it starts the build machine. A small cap therefore refuses a build, and
two images take $0.80 of every cap before any machine is started. `gb cloud images` shows what exists and the monthly figure.

**What the image can still contain.** The check runs while the build machine is still running, and then the controller stops the machine, and **a stopping Linux machine writes
to its disk**: a shutdown record in `wtmp`, the last lines of the journal if it is persistent, a fresh random seed, and whatever `cloud-init`'s final stage logs as it ends. All of
those can be present in the image. They hold times, boot ids and the names of services, **not credentials**; nothing the build ran puts a secret there, and the first boot of
a machine launched from the image writes its own. They are not scrubbed after the stop, and no check looks at them after it. The scrub is also only as good as its list: it does not
know about a secret you put somewhere unusual on a build machine. **Do not put credentials on a build machine.** That is the whole rule, and the scrub is the second line behind it.

## First-class nodes: `create --join` (off by default, held for security review)

`gb cloud create ... --join --name box-1 --yes` starts the machine **and** admits it to your own fleet in one step, so it is on the fleet map and in the hop list under exactly the
name it has in the cloud. Admission is the one thing the fleet keeps for a human, so this is deliberately narrow, and **off until you turn it on**: `cloud.json` needs a `join`
object (`enabled: true`, `ssh_user`, `ssh_key`, `gb_port`, `local_port`, and optionally `conductor_port`, `labels`), and the command needs `--join`, `--name` and `--yes`.

What it does, in order, and what stops it:

0. **Refuses what it cannot make safe.** A state directory open to group or other, a machine whose fingerprint this machine **already knows** (its own, or any peer in `admitted-peers`,
   `peer-tokens`, `runners` or `peer-creds`: fingerprints are public on the bus and a cloned image reports its parent's; a padded `=` spelling of one is refused, and compared without the padding, because
   the credential file is named without it), and any failure to build the conductor's identity or the ssh
   runner all end the command **before a machine is created** or, for the fingerprint, destroy it without touching that peer: admitting it would replace the real peer's credential, and the
   undo would revoke the real node.
1. **Refuses a group that opens the gb port.** It reads the machine's firewall rules; if **any** rule lets **any** source (any CIDR, another group, a prefix list, or one it cannot
   attribute) reach `gb_port`, over tcp or all protocols, the join is refused, nothing is admitted and the machine is destroyed. **If the rules cannot be read** (no group, a group id it does not
   recognise, a failed or incomplete answer) that is a refusal too, never "nothing open". No gb port is opened to anyone.
2. **Reads the machine's gb fingerprint over ssh pinned to its host key.** The host keys come from the machine's own console, read through the cloud's API, and ssh runs with
   `StrictHostKeyChecking=yes` against exactly them, so someone on the network between you and the machine cannot hand back a fingerprint of their own. This pins the connection; it does
   not protect against the machine itself being the attacker (it writes its own console).
3. **Admits it and exchanges credentials without any secret travelling.** Each side makes its own secret and sends only its `sha256:` hash to the other, the way `gb peer-token create` and
   `accept` do by hand (`via=join`). Your side adds a `runners` line.
4. **Brings up one ssh tunnel**, started on your machine, bound to loopback on both ends, to the machine's gb port.
5. **Holds one lock across "is this fingerprint new?" and "admit it".** Two machines cloned from one image report the same fingerprint; without the lock both would pass the check and one's rollback would
   revoke the other. The loser is refused. (`cloud-joins.lock` in the state directory, the bus's own bounded lock.)
6. **Undoes all of it if any step fails.** The record of what was done is written before the first change to the fleet's files; a failure rolls the join back and destroys the machine.

`destroy`, `reap` and `kill` **revoke first**, in the same call: the tunnel, then the credentials, the `runners` line and the admission (the code `gb revoke` runs), then the machine. A
revoke that cannot finish never keeps a machine running, because the kill switch has to work; it exits 1, says what is left, and keeps the record so the next `reap` tries again.

The ssh key is the operator's own: `gb` reads only its path, never its contents, and never forwards an agent. ssh runs with `-F /dev/null` and no global known hosts (none of your ssh config applies), with
only `PATH`, `HOME` and a few locale variables in its environment (no `AWS_*`, no agent socket), and the tunnel has keepalives. **Any** failure during the join, not only a refusal, destroys the machine. **Not measured against a real machine yet:** the commands run on the machine
(`gb admit`, `gb peer-token create`/`accept`) assume `gb` is on the machine's PATH for `ssh_user`.

## How a machine ends, even if `gb` is gone

Three independent things end it. The cloud-init's **first** command schedules `shutdown -h` for an **absolute deadline** (the same instant as the `gb-expires` tag), and the machine is
started with shutdown-means-terminate, so it deletes itself even if your laptop is off. The command runs on every boot and re-arms for the time that is *left*, so rebooting a
machine cannot extend it. `create` also stamps a `gb-expires` tag (a Unix time) in the same call that creates the machine,
so it is never untagged, and `reap` destroys anything past it. And `kill` destroys whatever AWS lists under your tag, whatever `gb` remembers.

## DigitalOcean

`galaxybrain/cloud/digitalocean.py` is a second provider beside AWS, chosen with `"provider": "digitalocean"`. It passes the same conformance tests the in-memory fake and the AWS adapter
pass (create, list, destroy, status, price, ownership, stop, raw state), through an in-memory `doctl`, and `gb cloud price`, `create`, `list`, `destroy`, `reap`, `kill` and `reset` are
tested against it. No test or document here has touched a real DigitalOcean account. Its `cloud.json`:

```json
{
  "provider": "digitalocean",
  "region": "nyc3",
  "cap_usd": 2.00,
  "window_hours": 24,
  "max_instances": 2,
  "max_ttl_hours": 4,
  "allowed_types": ["s-1vcpu-1gb", "s-1vcpu-2gb"],
  "owner_tag": "gb=testbox",
  "image": "ubuntu-24-04-x64",
  "user": "ubuntu",
  "repo_url": "https://example.test/org/galaxy-brain.git",
  "ref": "0123456789abcdef0123456789abcdef01234567"
}
```

`user` is required here and has no default: a DigitalOcean image logs in as root and holds no unprivileged account unless the image you name has one, and the cloud-init that installs
Galaxy Brain runs as that account without creating it. Name an account your image already has (a snapshot you made, or a distribution image that ships one).

- **Credentials.** The token comes from `DIGITALOCEAN_ACCESS_TOKEN` in the environment and from nowhere else. It is never put in argv (the adapter does not build `--access-token`, and
  `runner.doctl_runner` refuses a command line that names one), never in the user-data, never in a message (the value and anything shaped like a `dop_v1_` token or a `Bearer` header
  is scrubbed from every error), and never in a repr, the ledger or a spec's dict. A sentinel test plants a recognisable token and searches every one of those.
- **Ownership by tag, on every destructive call.** The owner label is stored as the droplet tag `galaxy-brain-fleet:<fleet>` (a droplet tag may hold letters, digits, `:`, `-` and `_`,
  so a label with a `.` is refused before any call). `destroy` and `stop` first read the droplet's tags (`droplet get`) and act, by its numeric id, only on one that carries the tag;
  one that does not is refused with `NotOwned` and left running. Nothing ever deletes **by tag**, because that would remove every droplet wearing it, including ones that were never looked at.
- **How a machine ends: read this before you rely on it.** The cloud-init's first command is the same absolute-deadline `shutdown -h` as on AWS, but **a DigitalOcean droplet that
  shuts down from the inside is powered off, not deleted, and DigitalOcean keeps billing a powered-off droplet until it is destroyed.** AWS's terminate-on-shutdown has no
  equivalent here, and the machine cannot be given a delete credential (the account token would then sit on every process on the box). So the deadline stops the machine's work, and only
  the controller's `reap` (it finds a droplet by its `gb-expires` tag) or `kill` ends the charge. If `gb` is gone and nothing reaps, a DigitalOcean machine keeps costing its hourly
  rate after its deadline. Run `reap` from cron, and set a billing alert on the DigitalOcean account too.
- **No images yet.** DigitalOcean has no API to read a droplet's console, and the image build waits for a marker on the console, so `supports_images` is False and `build-image` is AWS-only.
- **Sizes and prices.** A small static table of basic droplets (`s-1vcpu-512mb-10gb` to `s-2vcpu-4gb`), refreshed by hand and used only for the cap; an unknown size is refused
  before any call.

## What the cap is, and is not

The cap is a ceiling on what `gb` will **let you start**, computed from a price table that is refreshed by hand. It is not a billing control. It counts instance-hours
only: disk, snapshots and data transfer are not in it. AWS's own bill is the authority, so set an AWS budget alert as well, and use your own cap.

## Autoscaling (the decision only: nothing runs it yet)

`galaxybrain/cloud/autoscale.py` decides which machines to start and which to stop, and says why; no command or daemon calls it yet, so adding the block changes
nothing that runs today. Without an `autoscale` block in `cloud.json`, autoscaling is off. With one, every field in it is required:

```json
"autoscale": {
  "scale_out_after_s": 120,
  "idle_teardown_s": 900,
  "max_launch_per_pass": 1,
  "min_nodes": 0,
  "ttl_hours": 2,
  "type_labels": {"t3.micro": {"os": "linux"}, "t3.small": {"os": "linux", "docker": "true"}}
}
```

| field | meaning |
|---|---|
| `scale_out_after_s` | how long a job waits before a machine is started for it. A machine is started only when **no** node can run the job: not a live one (even a busy one, which will free up), and not a machine already started for it that has not joined yet. |
| `idle_teardown_s` | how long a machine autoscaling started sits idle before it is stopped. A machine you added by hand is never stopped, nor is one with a job running, nor one that could run a job that is waiting. |
| `max_launch_per_pass` | the most machines one pass starts. Jobs that need the same labels share one machine, and the longest-waiting go first. |
| `min_nodes` | machines autoscaling started that are kept running even when idle. |
| `ttl_hours` | the longest lifetime a machine is started with; at most `max_ttl_hours`. When every job waiting for that machine has a timeout, it lives the longest of those timeouts plus a 300 s boot margin instead, if that is shorter (`gb shard --shard-ttl`, [CLI.md §3a](CLI.md#3a-gb-shard)). The cap reserves the TTL the machine is actually given. |
| `type_labels` | what a machine of each type can run, as labels. Every type must be in `allowed_types`. A job gets the cheapest type whose labels cover what it needs. |

The cap, `max_instances` and `max_ttl_hours` above bind autoscaling as they bind `create`: a start they would refuse is reported as blocked, with the reason, and is
not attempted. With the kill switch thrown, nothing is started and every machine autoscaling started is stopped. A job that names a machine (`node=`) never causes
a start.
