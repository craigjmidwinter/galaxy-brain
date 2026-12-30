# Install

```
stem-install --check      # preflight only, changes nothing
stem-install              # install or upgrade
stem-install --dry-run    # say what it would do
stem-install --drift      # has a live charter drifted from its template?
```

## Python 3.8: one optional package

Brainstem is standard library only, from Python 3.8. One thing is not in 3.8's library: `zoneinfo` (3.9+), which reads
the reset time an agent prints with a named zone ("resets Nov 13, 6am (America/Chicago)"). On 3.8, without it, that
time reads as unstated: the account is still marked limited, it just has no known reset. `pip install
backports.zoneinfo` (with the system time zone database, `tzdata`, which most systems already have) gives 3.8 the same behaviour as 3.9+, and the selftests' zone checks need it on 3.8 (CI's 3.8
cell installs it).

## What it does, in order

1. **Preflight, every check by name** — python, tmux, platform, the
   distribution, the fabric, a writable state home, the federation bearer and
   the trusted proxies (eight lines today). Named individually because
   "install failed" is not actionable and "tmux is not on PATH" is. A failure
   refuses rather than half-installing.
2. **Creates the state home** to the documented layout (`plans/`, `briefs/`,
   `uploads/`, the bus). That home is `~/.cockpit` unless `$CC_COCKPIT_STATE`
   says otherwise, and every program in the distribution reads the same
   variable — installer, daemon and every CLI. **Export it before you run
   anything and the whole thing lands in scratch**, which is the supported way
   to try Brainstem on a machine that already has a live fleet on it:

   ```
   export CC_COCKPIT_STATE=/tmp/brainstem-trial
   stem-install --check
   ```

   It is named here rather than only in the charter because it is the one
   setting that makes trying this safe, and a reader who has to find it in
   `AGENTS.md` has already run the installer.
3. **Renders the charters** from templates and records both checksums, so drift
   is computable later.
4. **Writes no policy.**

## The three things it will not do

**It writes no policy.** An installer that generated a default envelope would
be granting authority nobody asked for. The default is the *absence* of a file,
and the absence means `watch`. Every run says so out loud, because a silent
non-action is indistinguishable from a forgotten one.

**It touches no existing state.** An existing bus, ledger or plan is left
exactly as it stands and reported as `keep` with its size. Installing is not a
reason to lose twelve days of history.

**It does not overwrite a hand-edited charter.** Somebody's edit may be the
thing keeping the fleet running, and an installer is not entitled to that
judgement. It reports `PRESERVED` and `--drift` shows it thereafter.

## Restarting stemd

Any install that changes `stemd`, or a module it loads, needs a restart to go
live. Check first:

```
$ stemd --held          # exit 0: nothing held; exit 1: lists id, session, age
```

Held sends survive a restart. The daemon journals its queue to
`$CC_COCKPIT_STATE/held-sends.json` (mode 0600) on every change, and the next
daemon requeues it under the same ids. That holds for a hard kill too, because
nothing is written at shutdown. Each requeue puts one `requeued` line on the
bus. Three cases become `send-lost` instead, each naming its reason:

- the daemon was down longer than 15 minutes;
- a send was held longer than 24 hours;
- the daemon stopped while typing a send, which is never typed twice.

So a quick restart is safe with sends held. A long outage is not, and
`--held` is how to see what one would cost.

## The fabric is optional

A missing fabric is *reported*, not fatal — Brainstem ran on one machine long
before a fabric existed, and refusing to install without one would be inventing
a dependency. Every host that hosts a manager does need Brainstem installed,
because directive delivery is local by design.

## Your own rules: the local charter

Put your fleet's own rules in **`$CC_COCKPIT_STATE/charter-local.md`** (`~/.cockpit/charter-local.md` by default) and run
`stem-install`. It adds that text to the Conductor's rendered charter, `director/CLAUDE.md`, so the rules live beside the
shipped text and not in an edited copy or a branch.

- **Order.** The shipped charter comes first, byte for byte. Then a heading, `# Local charter: this fleet's own rules`, says
  that everything below it is yours. Then your text, and one closing line that repeats which part wins.
- **Which part wins.** The shipped part. Yours adds rules and may make a shipped rule stricter; it never loosens or cancels
  one. The rendered text tells the agent this, and tells it to report a conflict to you. That is prose: nothing in code
  checks it. To change a shipped rule, change `charters/director.md`.
- **No file, or a blank one:** the rendered charter is the shipped one, exactly as before.
- **Refused:** a symbolic link, a file with a second name (a hard link), a file that group or others can write or that
  another user owns, anything but a regular file, more than 64 KiB, or text that is not UTF-8. Also a state home or
  `director/` that group or others can write or that another user owns: `chmod go-w` it. Also **any `@` import**: an
  `@` right before other text, in a code block too, because whoever can write the imported file would steer the agent
  unseen. An address like `a@b` is fine; write an option like `cc_role` without its `@`. `stem-install` names the
  reason, exits 2 and writes nothing, so the charter you had stays whole. `--check` shows it as `local charter`, a line
  that is there only when the file is.
- **An upgrade.** With a local charter, `stem-install` re-renders a charter nobody edited, from the current template and
  your file. Without one it leaves an existing `director/CLAUDE.md` alone and says `PRESERVED`.
- **You already edited `director/CLAUDE.md`?** It is still never overwritten, so your local file is not added to it. Move
  your rules into `charter-local.md`, move the edited file away, and run `stem-install`.

**Whoever can write this file can steer the agent that reads it**, and the Conductor runs with permission prompts off by
default. Keep it `0600`, in a directory only you can write. Any program that runs as you can still change it; `--drift` shows
a change since the last install, but nothing stops one. **Write down the sha256 that `--drift` prints** after an install you
checked: a changed file that was installed again reads `matches`, and only that number tells you. The text is instructions,
not a place for a secret.

A running session keeps the charter it started with. Restart it, or clear it, after an install.

**Which sessions get it.** Only a Conductor whose working directory is `$CC_COCKPIT_STATE/director`, which is where `cccond`
and `prefix` + `g` open it. **A Conductor run inside a Brainstem checkout reads that checkout's `AGENTS.md`, and cannot use
this yet:** `stem-install` does not write that file. Move it to the state home's `director/` first, and compare the two texts
before you do, because `AGENTS.md` and `charters/director.md` are not the same text. The manager charter has no local part
either; a project's own rules go in its own `AGENTS.md`.

## Drift

```
$ stem-install --drift
charters/manager.md          delivered PER REPO by `stem-install --manager <repo>` — this report covers the state home only. Check a project with: grep -c '@.stem/MANAGER.md' <repo>/AGENTS.md
director/CLAUDE.md           matches
                             BUT NO LIVE SESSION HAS <state home>/director AS ITS CWD — nothing is reading it
```

after a hand edit the second line reads `DRIFTED from the shipped template` (the first and third are unchanged). The
last line is the point of the command: a charter that matches but that no session has as its working directory is not
governing anything.

Verdicts: `matches`, `DRIFTED from the shipped template`, `template moved
upstream — an upgrade is available`, `MISSING`, `unrecorded`.

A local charter has its own row, `charter-local.md`, so your change never reads as drift in the shipped part: `matches`,
`NOT RENDERED`, `CHANGED` since it was rendered, `REMOVED`, `EDITED` by hand in the rendered file, or `REFUSED` with the reason.
It ends with the first 12 digits of the sha256 of your file and of the text last rendered.

This is the only mechanical grip on a prose artifact. It cannot make an agent
obey a charter; it answers "is it obeying the charter we think it is", which is
the question you actually need when behaviour surprises you.

## `install.sh`: the layer's own installer

`stem-install` above sets up the **state home** and renders the director charter. The wider install is `./install.sh [RC_FILE]` (bash), which is what the
repository's root `install.sh` runs for this layer. Measured in a scratch `$HOME` with `systemctl` replaced by a recording stub (`STEM_SYSTEMCTL`; macOS has
`STEM_LAUNCHCTL` the same way), 2026-11-30:

- it writes `~/.claude/cc-flag.sh` and `~/.claude/cc-sessions.sh`, `~/.tmux.conf` (new files here), and `~/.claude/settings.json`; it edits the rc file you name (a backup, `.bak-<time>`, is made first);
- it links one command per file of `bin/` into `~/.local/bin` (63 links, the `cockpit*` aliases included), each pointing at the checkout, so **the checkout must stay where it is**;
- it creates `$CC_COCKPIT_STATE` and its own ledger of what it changed (`install-ledger.tsv`);
- **on a Linux machine where `systemctl --user` answers, it writes three user units and starts them**: the calls the stub recorded were `daemon-reload`, `enable stemd.service stem-sweep.timer`, `restart stemd.service` and
  `start stem-sweep.timer`. On macOS it installs and loads the launchd plists, and with no user manager it prints the manual commands instead (both read from the script, not run for this page). This is why "the installers start nothing" is true of the Windows scripts and of galaxy-brain's
  installer, and **not** of this one.

`./install.sh --uninstall` reverses it from the ledger: it removes the files the install created (`cc-flag.sh`, `cc-sessions.sh`, `~/.tmux.conf`), restores the rc file from its backup, removes the command links, and
disables and removes the three units. It **leaves** `~/.claude/settings.json` when the install created it (it says to review it), it does **not** stop a running `stemd` (it prints the command), and it does not touch the state home.

On a node whose hooks were installed with `stem-hook --install`, run `stem-hook --check --emit` from a
five-minute timer. It notices a settings file that has lost the hooks `stem-hook --install` writes, and
says so on the bus.

**Nodes wired by `install.sh` (through `cc-flag.sh`) must not run it** until `--check` recognises those
entries: today it reports every hook missing there and raises a false `hooks-absent`.

## Uninstall

See `install.sh` above for what `--uninstall` removes and restores. It does **not** remove the state home: the bus
is the durable record, and an uninstaller that deletes it because someone typed
a command is not a tool anyone should trust.
