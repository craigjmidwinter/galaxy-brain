# Changelog

The galaxy-brain monorepo: **one version for all three layers**, tagged
`v<VERSION>`. `tools/release.py check` refuses a tag with no section here.
Each layer's history before the merge stays in its own changelog:
`galaxy-brain/CHANGELOG.md`, `brainstem/CHANGELOG.md` and
`minds-eye/CHANGELOG.md`.

## 0.3.0 (2026-12-31)

### Added

- **`stem-pin plan` and `install` take `--exact`, and `stem-pin` works from a galaxy-brain clone.** `stem-pin --repo <clone> install --onto
  <live-pin-sha> --exact <40-digit commit>` pins that one commit itself, with no cherry-pick, so a host can move from a pin of the standalone
  Brainstem repository to the monorepo, and `stem-pin revert` goes back. The tools are found in `bin/` or in `brainstem/bin/`; a tree with both or
  neither is refused. Later pins are picks onto the monorepo pin, as before. New refusal reasons: `commit-not-exact`, `tools-missing`,
  `tools-dir-unclear` and `onto-pin-foreign` (the live pin is not your own git worktree). A pin directory that exists is never reused: remove
  a reverted pin with `git worktree remove` before you install the same commit again. A partial clone is refused: use a full one.
  An exact install compares every file it checked out with the commit. `--require-selftests-record` refuses when the
  `--selftests-verified-at` record is not used, instead of running the selftests here (`selftests-record-not-used`). An evidence record for a monorepo pin
  matches by the tree of `brainstem/bin/` or of `brainstem/`, or by its blobs. An install
  from the standalone repository works as it did.
- **A local charter: `charter-local.md` in the state home.** `stem-install` adds your fleet's own rules to the Conductor's
  charter, after the shipped text and under a heading that says they are yours, so you no longer edit a copy of it. The shipped part wins
  where the two disagree. A link, a file or directory others can write, a file over 64 KiB, one that is not UTF-8 or one with an `@` import is refused, and then nothing is
  rendered. `--drift` reports your part in its own row, with its sha256. **Whoever can write that file can steer the Conductor.** It reaches only a Conductor
  that runs in the state home's `director/`, not one that reads a checkout's `AGENTS.md`. With no file nothing changes. See
  `brainstem/docs/INSTALL.md`.
- **`stem-grant check --digest SHA256`, and an `eye-act` clearance bound to its card.** For `eye-act` only, a clearance
  is cut only from a grant that is signed, names exactly `eye-act` and one device, and has an `enforced_at` between its
  recording and now, when the signed question is exactly `Grant eye-act to device <NAME> with token digest <64hex>?`. The
  digest is required and goes on the line as `clearance.digest`. `record --enforced-at now` stamps the moment of recording.
  `--digest` is refused for every other capability, which are as they were. An interlock between
  cooperating tools: anyone who can append to the bus can still write a clearance line.
- **A rotating Conductor is not woken between its brief and the `/clear`.** Once stemd sees the brief it asked for, it sets a marker, and
  its drain nudge and `stem-events --wait` hold their wakes until the `/clear` has run: ten minutes at most, and fifteen minutes in any
  hour. Nothing is lost; held lines stay unread and wake it afterwards. Your own input, new asks, refused credentials, joins and eye writes,
  and an eye write made with a presence check or to a protected session are never held. New bus lines: `rotate-marker-set` (wakes are
  held from here), `rotate-marker-cleared` (the hold is over), `rotate-marker-expired` (ten minutes passed and the rotation did not
  finish) and `rotate-marker-overheld` (the fifteen minutes are used up, so the marker is ignored); the last two wake.
- **The bus lines of the Conductor's context rotation are now documented**, in `brainstem/schema/events.md`. `rotate-asked`: stemd asked the
  Conductor to write its brief. `rotate-cleared`: the brief is in, and the `/clear` was sent. `rotate-abandoned`: no usable brief came, so
  stemd gave up and asks again later. `rotate-failed`: the `/clear` step ended with an error. `conductor-transcript`: which transcript the
  Conductor is in, by id and never by path, once per change.
- **New names: `stem-ask --no-image "<why>"`, the bus line `ask-no-image`, and the setting `s1_fallback_before` in `operator.json`.** The flag
  mints a decision whose pictures sit behind a link, and the bus line says that it was used. The setting is the time of an upgrade: signed
  answers to questions opened before it still verify over the old one-line text. A time later than now counts as unset. Both are explained
  under Changed.
- **A paired eye device can send with no prompt.** `stem-keys add-device LABEL PUB --assurance device` enrols a second key for a device,
  which signs sends, requests to read a chat, and answers that are input only. **Any program running as you on that machine can use it**, and
  what it sends can be typed into a running turn: treat such a send as an ordinary message, never as your approval. At most 20 sends and
  read requests a minute and 300 an hour. Such an `eye-act` line says `via: "device"`, names the key (`kid`) and says how the send goes (`delivery`).
  `stem-keys policy LABEL presence` asks for a prompt every time (the setting `send_auth` in `answer-keys.json`), and `stem-keys remove LABEL KID`
  removes one key. A session named in `STEM_EYE_PROTECTED_SESSIONS`, or on your personal session list, always asks. `GET /api/health`
  lists what a send may be signed with, `eye_send_algs`.
- **The eye can answer a decision or an approval with no prompt, as input.** Every answer from the eye, prompted or not, is recorded as
  `eye:<device>` with `grant: "no"`, and `stem-ask --verify` never passes on one signed without a prompt. At most 10 in ten minutes per
  device. `GET /api/health` lists `eye_answer_algs`.
- **`stem-ask --gated CLASS` and `stem-request raise --gated CLASS`** mark a question that only your typed words can grant: `access`, `agent`,
  `contact`, `creds`, `hold`, `legal`, `public` or `spend`. The mark is shown, served as `gated`, and part of what an answer signs. `stem-ask --verify`
  never passes on an eye's answer to one.
- **The eye can scroll back in a session's conversation.** `POST /api/eye/read`, signed, opens one session's chat to its device for ten minutes, and
  `GET /api/chat/<session>` with the header `X-Eye-Read` serves it page by page, on the eye door only. Text only: no tool output, no
  thinking, no system text. **A paired device can read your sessions' current conversations.** A session on your lists has no chat, and stemd must run on Linux:
  on macOS and Windows no session has one, which health does not show. New
  bus line: `eye-read`, a chat opened or ended, which is quiet; one that says a device opened more than 30 in an hour wakes.
- **`GET /api/queue` on the eye door lists how the eye's own sends ended**, as `settled`: id, state, seconds taken, and whether the text was seen to go. Only
  while exactly one eye device is enrolled. It is empty after a restart.
- **stemd remembers the newest time each eye key has signed**, in `eye-last-ts.json` in the state home, so a send that was spent before a restart cannot be
  played again after it, and a new one goes at once. Without the file, eye writes wait 30 seconds after a start (`503 starting`). **Going back to an older
  build and then forward again: delete the file first.**

### Changed

- **`stem-pin` no longer reads your git config or runs a repo's hooks.** Every git call it makes ignores the system's and the user's git
  config, hooks, replace refs and inherited `GIT_*` variables other than the author's and committer's. An identity from `~/.gitconfig` is not used
  for a pick any more: set `GIT_AUTHOR_NAME` and its like, or `user.name` in the repo, else `stem-pin` commits under its own name.
  `safe.directory` and the ignore file from there do not count either.
- **`stem-pin` refuses a repo whose own git config can run a command or bring in other config** (`repo-config-refused`, naming the keys): filters,
  diff and merge drivers, includes, configured hooks, an alternate-refs command, `core.worktree` (a submodule has one), a partial clone, in the
  shared config or any `config.worktree`.
  This holds for `--repo` and for the live pin's repo, for picks and `--exact` alike, so also for an install from the standalone repository.
  If `git lfs install --local` or a tool of yours wrote such a key, use a clone without it. A hooks path, fsmonitor, `core.sshCommand`, the
  pager and the editor are replaced on every call, so a repo may name them. No git call of `stem-pin` can reach a remote any more.
- **A `claude-version` line is quiet while its session is at most one Claude Code release behind.** Two or more behind, or a line
  without a usable count, still wakes the Conductor. Nothing in this repository writes the line yet.
- **A question keeps its line breaks.** Its text was served on one line, so a command block could not be copied as it was written. Line
  breaks and inner spaces now reach every reader; hidden characters are still dropped. **Action needed if you verify older signed
  answers:** a signed answer, or a grant that rests on one, to a question with a line break or a double space was signed over the one
  line and no longer verifies. Set `s1_fallback_before` in `operator.json` to the time of the upgrade and those verify as before; unset,
  they do not. An open card with such a text changes its version once, so a client must read it again before it answers.
- **`stem-ask` refuses a decision whose pictures sit behind a link.** With `--option`, a question that links to a site and says image,
  screenshot, mockup, "side by side" or the like, and has no `--image` or `--option-image`, exits 2 and nothing is minted: put the pictures
  on the card. The new `--no-image "<why>"` mints it anyway and adds one `ask-no-image` bus line, which holds the ask's id and never the
  reason. It reads the question's text only, and no host is exempt. Free-text questions are not affected.
- **A send from the eye does not wait for the turn to end.** It goes ahead of agents' mail, and into a running Claude Code turn at once. A dialog, or a
  line somebody is typing, keeps it queued for up to 10 minutes; then one `send-refused` line says so, and it is not typed.
  After a restart of stemd a send still waiting 15 minutes after it was accepted is not typed either, whether it reached that age before the restart
  or in the queue after it: one waking `send-lost` line keeps its text.
- **`STEM_EYE_PROTECTED_SESSIONS` may be empty.** Set but empty means no session of yours needs a prompt for each send, and the eye's writes are served. Unset, or
  with a name that is not valid, they stay closed, as before.
- **A question mirrored from another machine is not answered here.** The respond route says `409 asked-elsewhere` and names the machine; it used to close the question
  on this machine only, while whoever asked went on waiting. A dismissal of one is refused too: use it on the machine that asked.
- **A send the eye signed without a prompt can wait while the Conductor rotates**, like one in the eye's unlock window. An answer, a send to a protected session and
  a line that says a device is over its limit never wait.

### Security

- **A `grant-clearance` line wakes the Conductor.** It was quiet, as a routine fabric operation. Anyone who can append to the bus
  can write one that looks real, so each one wakes now, whatever its `source`, `origin` or session name.
- **A change of who may write is never hidden under the Conductor's own name.** stemd does not wake the Conductor for lines under its
  own session name, and any writer can put that name on a line. Grant, clearance, answer key, eye device, deploy key, peer and join
  changes filed there now wake it at once, in stemd and in `stem-events --wait`. Other lines under that name are skipped as before.
  During a rotation all but `key-revoke-failed` and `key-orphan` wait, unread, for at most ten minutes, and then wake it. Each gets its
  own line in the digest. `brainstem/schema/events.md` lists the kinds.
- **`gb peer-token accept-device --scope eye-act` checks the device's digest.** It refuses a clearance that does not carry the digest of the
  token being accepted, so a clearance signed for one device's token cannot admit another. **Action needed:** a clearance cut before this
  version has no digest; cut a new one with `stem-grant check --digest`.
- **Text typed in a colour is never taken for a suggestion.** The 2 in a colour code such as `38;5;2` or `38;2;r;g;b` was read as
  "faint", so somebody's line in such a colour looked like an empty composer and a send could be typed onto it. Now it holds the send.
- **A personal session list that is named but missing refuses.** With `STEM_PERSONAL_SESSIONS` set to a file that does not exist, stemd
  read the list as empty, so your own sessions could be typed into from another machine or through the eye's unlock window. It now
  counts as unreadable, and so does a list with an entry that names no session, such as `{"sessions": ["mine"]}`: every remote send is refused, every eye send needs its own presence check, and the first eye send writes one
  waking `eye-protected-list` line with reason `missing`. A dangling symlink is refused by remote send too. With the variable unset, no file still
  means nobody extra.
- **The ssh door never types into your own sessions.** `stem-door`'s `type` did not look at the personal session list. It now reads the
  list itself on every call and refuses a session on it, stemd running or not. **Action needed:** add `"personal_sessions"` to
  `door-callers.json`, the absolute path of the list (an empty list file if you have none). Until you do, and whenever the list is missing or
  cannot be trusted, `type` refuses every session. The read verbs are unchanged. See `brainstem/docs/DOOR.md`.
- **One reader and one match rule for the personal session list.** Remote send compared names by exact letter case while the eye and the
  door did not, and a name with a space after it matched nothing anywhere. Now every path compares the whole name, letter case aside, and
  a list that is nested too deep, names one key twice, or holds a name with a space around it or an invisible character is unreadable.
- **`stem-pin` runs no command a pin's or repository's `core.fsmonitor` names, and writes no index while it looks.** `git status` in a
  pin ran that command, and rewrote the pin's index. Every git call `stem-pin` makes now empties the setting and takes no optional lock.
- **An answer from the eye no longer carries your name.** Both of its lines had your own `board:<login>`, so a reader that looked only there took a click on a
  paired device for your signed answer. They now say `eye:<device>`. **Action needed:** an answer a device recorded before this version no longer verifies with
  `stem-ask --verify`; ask again.
- **The limit on failed prompts no longer tells whether a question exists.** Past 30 failures a minute every prompted eye answer is refused before its question is looked up.
- **The eye does not answer board decisions.** Its click would have read as your ruling, and that record has nowhere to say it is input only.

### Fixed

- **`stem-ask --verify` finds the eye's Hello key.** It looked for that key in the wrong set, so an answer given with a Hello read as not verified.
  An ordinary question answered that way now verifies, marked `grant: "no"`; a gated one still never does.
- **An empty composer showing only a faint suggestion is idle.** Read with its colours, such a pane is `prompt-idle`; it was `unknown`, so
  `stem-send --clear-first` waited for a fresh prompt until it gave up. A pane read without colours still says `unknown`, and so does one
  with anything under the mode line, such as a shell prompt below a frame Claude Code left behind. The classifier
  file changed, so a watcher job started with `--expect-classifier` needs the new sha256.
- **`stem-pin` works where git has no `user.name` or `user.email`.** `plan` and `install` stopped with `git-error` there. The commits are now
  made as `stem-pin <stem-pin@localhost.invalid>`, for whichever of author and committer git cannot name. A configured identity always wins, and
  a picked commit keeps its own author.
- **`stem-pin` finds a pin made by hand under a longer name.** A pin directory with 8 to 40 digits of the commit was refused as
  `onto-pin-missing`, and its prefix was not read. When nothing has the 7-digit name, the one clean pin of the same commit stands in; two of
  them are refused with the new reason `onto-pin-ambiguous`. It must be your own worktree of the same repository; no git runs in any other
  directory. New pins still get 7 digits.

## 0.2.1 (2026-12-24)

Everything in 0.2.0, plus security fixes. No new command, flag or event. **0.2.0 was tagged but never released:** the release
workflow failed on the tag, on its own tarball check and on a test that fails by chance, so no files were published for it. Coming
from 0.1.0, read the 0.2.0 section below too.

### Security

- **A remote send's text is removed as soon as the target answers.** The sender's kept copy stayed in
  `remote-send-texts/` until a sweep 600 s later. stemd now overwrites and removes it when the target's answer arrives or
  the request is declared lost; one nobody claimed goes at 420 s. An answer from any other host removes nothing.
  `brainstem/docs/REMOTE-SEND.md` says what overwriting does not guarantee, and to leave that directory out of backups.
- **A question loses its hidden characters before anyone reads or copies it.** Its text, option labels and spec fields drop
  control and format characters: bidirectional overrides, zero-width characters and soft hyphens, among others. Two
  labels that would then read the same are not offered as a choice. An answer is still checked exactly as it was signed.
  **After the upgrade, an answer already given to a question that held such characters no longer verifies and has to be
  given again.** An emoji made of joined parts is shown as its separate parts.
- **stemd does not press Enter on a pane it cannot read.** If the read after typing into an idle pane came back empty, Enter
  was pressed anyway. Now the text stays in the composer, Enter is withheld, and an ask is raised; so it is when no composer is
  on the screen, since an unrecognised menu would have taken the Enter. The front page said
  Galaxy Brain never types into a permission dialog; it now says what is checked, and the small gap that remains.
- **`stem-send` typed onto a half-typed line when its second look at the pane failed.** Typing by itself, it looks twice before the
  first key; no answer to the second look counted as "nobody is typing there". Now both must answer, or nothing is typed.
- **`stem-send` checks the screen before Enter when it types by itself, and `--force` no longer types into a dialog it recognises.** Without
  stemd, or with `--no-daemon`, `--clear-first` or `--force`, it pressed Enter without looking again. Now it holds Enter, opens an ask
  and exits 3 when a dialog came up, the pane cannot be read or, without `--force`, the composer holds anything but the text.
  **`--force` was documented as typing over an open dialog; it now refuses one it recognises (exit 2). Answer the dialog in its own pane.**
- **A deeply nested request body is refused before it is parsed.** How deep a body Python parses depends on its version and
  on the thread's stack, and some combinations crash the process; on `/api/unlock` that could be reached before sign-in.
  stemd's POST routes, its eye door and control socket,
  and the ops broker now refuse more than 64 levels as they refuse other bad JSON. Brackets inside a string do not count.

### Fixed

- `brainstem/docs/STEM-OPS.md` names every file the ops broker needs, and its startup check covers them all.
  `_stem_flock.py` was missing, so a broker installed from that list could not start.
- `tools/release.py shipped` and `reproducible` work in a checkout that already carries the version's own tag, which is how the
  release workflow runs them, and the job id test no longer depends on chance. These two stopped 0.2.0.

## 0.2.0 (2026-12-24)

Work since 0.1.0: jobs that a runner checks before it runs them, lanes and projects declared in files, a ledger for keys
and secrets, declared links between machines, and an operator's card that can be dismissed with a signature. **Most of it
is off until you configure it**, and each entry says so. Names in parentheses are branches or items in the maintainers'
private history.

### Upgrading from 0.1.0

- **Upgrade every machine together.** Runners now refuse unsigned job lines, so a 0.2.0 runner takes no work from a 0.1.0
  conductor. A 0.1.0 runner still runs what it is handed without checking. Different MINOR versions do not federate.
- **`fab` and `eye` need an ssh name for each remote node.** They no longer ssh to a runner's API address. Add an
  `ssh=<alias or user@host>` label to its `runners` line, or an ssh alias under the node's name.
- **More routine events are quiet**, so an orchestrator on the default filter wakes less often.
- **On Python 3.8**, brainstem needs `tzdata` and `backports.zoneinfo` for reset times that name a zone
  (`brainstem/docs/INSTALL.md`, "Python 3.8").

### Added

**Operator surface**
- **Dismiss on every card.** Each question ends with a reserved "Dismiss / not needed", signed like any answer
  (`stem-answer-sign <id> --dismiss`). It is never read as a yes. An unsigned dismissal is advisory: the card stays open.
- **[`brainstem/docs/OPERATOR-SURFACE.md`](brainstem/docs/OPERATOR-SURFACE.md)** describes what any board or viewer must do
  to show questions and return signed answers, and a test runs the loop with no outside surface.
- **stemd's eye door, off by default.** `stemd --eye-door` (`--eye-door-port`, default 7441) adds a second listener on
  `127.0.0.1` with an allowlist of read routes and no streams. Refusals are coalesced into `eye-door-refused`, and a lost
  bind is `eye-door-down`. `health` reports `eye_door`.
- **Signed writes through that door, off until you name the protected sessions** (`$STEM_EYE_PROTECTED_SESSIONS`). A device
  key can answer a question or queue a send; every write carries its own signature
  ([`brainstem/docs/EYE-WRITES.md`](brainstem/docs/EYE-WRITES.md)). Events: `eye-act`, `eye-act-refused`,
  `eye-protected-list`, `answer-rate-exceeded`.
- **Device credentials for a viewer.** `gb peer-token accept-device DEVICE digest` with `--scope` and `--rotate`, and
  `gb peer-token revoke` takes a device. Events, with the payload key `dev`: `device-accepted`, `device-rotated`,
  `device-scope-granted`, `device-revoked`, `eye-auth-refused`, `eye-device-changed`, `eye-device-first-use` and
  `eye-device-store-unavailable`.
- **`stem-keys`** (`brainstem/bin/stem-keys`) enrols or removes a device's answer key by hand, and writes
  `answer-key-changed` or `answer-key-removed`.
- **Two read-only stemd routes, published and not stable:** `/api/sessions-index` (every session stemd knows, with its
  records) and `/api/focus` (where the operator last pointed the mirror).

**Messages and status**
- **`stem-send --kind`: one structured message envelope**, with `--re`, `--sha`, `--sha-of` (resolved in `--repo`),
  `--verdict`, `--evidence`, `--ask-ids`, `--doing`, `--next` and `--blocked`.
- **Remote send, off by default.** The conductor can queue a message for a session on a paired runner. The text travels on
  its own route (`/api/remote-send-text/<rid>` on gbd) and never on the bus. `stem-status --remote-send` says whether this
  machine takes them.
- **Per-lane context rotation**, off unless a lane is named.
- **A worker VM that cannot be read is one event**, `host-not-read` then `host-read-again`, in place of one per pane.
- `board-feed-dropped` counts what a board feed left out for privacy.

**Lanes, `push: none` only**
- **`gb lane up|down|hold|unhold|holds|list|show|inventory|import-protect|record`** for sessions of `kind: lane` in
  `.fabric.yml`, placed by the operator's `lane-policy.json`. `down` has no force flag: it stops on a hold or an unsafe copy.
- **`stem-lane report` and `stem-lane inventory`** (`brainstem/bin/stem-lane`; `--fab`, `--json`, `--placed-dir`,
  `--protect`) list idle lanes and disagreements. They close nothing. `fab lanes` shows what runners observe.
- **`gb session end --node`** asks another node to end a session, with a signed request. A runner can refuse new jobs below
  a disk floor (`disk-floor`) and archive old ones daily (`gbd --jobs-keep-days`).
- Events, on subjects under `lane/`: `lane-observed`, `lane-requested`, `lane-up`, `lane-up-failed`, `lane-hold`,
  `lane-held`, `lane-unhold`, `lane-drift`, `lane-reap-candidate`, `lane-reaped`, `lane-down-requested`, `lane-down-failed`,
  `session-end-requested`, `session-end-refused`.

**Projects**
- **A registry and lifecycle on the conductor.** `gb project register|list|show|state|open|evict|evictable`. A copy is
  evicted only when the safety checks find nothing that would be lost, and there is no force option. No project is
  registered until you register one. `fab projects` has more columns, and `stem-project` gains `export`.
- Events, on subjects under `project/`: `project-registered`, `project-state-changed`, `project-open-requested`,
  `project-opened`, `project-open-refused`, `project-evict-requested`, `project-evicted`, `project-evict-refused`.

**Keys, secrets and grants, each off until its own setup step**
- **`gb secret put|list|rm|expose|drift|mirror`** keeps private files written from stdin only. There is no `get`, and jobs
  do not receive stored secrets yet.
- **`gb keys`** requests, adds, revokes, audits and lists deploy keys against a ledger on the bus, and compares GitHub
  rulesets with the ones you want (it applies nothing). See [`docs/KEYS.md`](docs/KEYS.md). Events, on subjects under
  `key/`: `key-requested`, `key-added`, `key-in-use`, `key-revoked`, `key-revoke-pending`, `key-revoke-failed`, `key-orphan`.
- **`stem-grant check`** tests an actor, a capability and a target against the signed grants (`--at`, `--json`). `--emit-clearance` writes
  a single-use `grant-clearance` that lasts at most an hour (`--ttl`).

**Links between machines, off until configured**
- **`gb link`** declares a link to a peer and runs an ssh tunnel for it, with its own key and pinned `known_hosts`.
  `gb link watch` emits `link-down`, `link-stale` and `link-up`, on subjects under `link/`. These are hints about liveness,
  not proof of who answers.
- **`stem-door`** (`brainstem/bin/stem-door`) is a forced ssh command that offers another node four verbs and never a shell.
  `stem-door-call` (`brainstem/bin/stem-door-call`) is its client. See [`brainstem/docs/DOOR.md`](brainstem/docs/DOOR.md).
- **`stem-hook --check`** reports missing Claude Code hooks; `--emit` puts `hooks-absent` or `hooks-present` on the bus.
  `--settings` can be repeated.

**Hosts**
- **A Docker lane provider for `gb cloud`, off by default.** Command lanes only, and not yet proven on a real host.
- **`stemd --loopback-only`** keeps stemd on `127.0.0.1` even when a LAN token exists.
- **`stem-pin --selftests-verified-at`** (`plan` and `install`) accepts a named, already verified selftest run.
- `stem-place --exempt`, `--list-exempt` and `--unexempt` shipped in 0.1.0 and were not recorded; now they are.

**How the new `gb` verbs work.** `gb project`, `lane`, `link`, `keys`, `secret`, `invite` and `join` each pass the rest of
their words to their own module.

**Reserved names for work that is not built.** `gb invite` and `gb join` say so and exit 2. Nothing emits
`join-invited`, `join-accepted`, `join-refused`, `tell-requested`, `tell-relayed`, `tell-refused` or
`lane-grant-instantiated` yet.

### Changed

- **A running `gbd` re-reads its pairing files before each pass**, so most pairing changes need no restart. A mirror that
  had no usable peer at start still does, and so do changed runner labels.
- **stemd holds one lock per state home**, so two can never run on the same state.
- **stemd polls less when idle.**
- **The cockpit names no outside board.** Question cards there are read-only, and its Inbox leads with the last 24 hours.
- **A dialog that is still open after a stemd restart keeps its question** in place of getting a second one.
- **`stem-sweep` no longer judges another node's disk pin against the local disk.**
- **CI runs on every push to `main` and every pull request on the public repository.** Every hosted job is gated, and
  `tools/workflow_gate_test.py` holds the gate.

### Fixed

- `stem-pin plan` and `install` work with git 2.38 and 2.39.
- On Linux, brainstem no longer counts a zombie process as running.
- A job left behind when `gbd` died just after starting it is found and settled.
- The board feed no longer drops lanes whose names end in a short number.

### Security

- **A runner verifies who sent a job.** The conductor signs job dispatches, cancels and session requests. A runner checks
  the signature against the conductor key it pinned before it runs anything, and refuses an unsigned line, another signer
  or a stale one. In 0.1.0, a server that answered at the conductor's address could hand a runner jobs.
- **A reply with no peer fingerprint, or the wrong one, is refused.**
- **Mirrored bus lines carry only an allowlist of keys**, and no agent's prose crosses machines on the bus.
- **An authentication refusal records the method, path and client, and never the credential.**
- **`fab` and `eye` never use a runner's API address as an ssh target.** Behind a tunnel that address is this machine, so
  they could open a local session under a remote one's name.
- **`fab` and `eye` refuse a remote session name that is not a plain name**, and print none that a terminal would act on.
- **Still open: a machine sends its credential before it has authenticated the server.** Pinned TLS is designed and not
  built. Carry links over an ssh tunnel ([SECURITY.md](SECURITY.md)).

### Windows

Windows stays experimental.
- The stack supervisor opens no console window, will not start a second stack, and binds to loopback unless told `-Bind lan`.
- `install-windows-stack.ps1 -Elevated` does the administrator steps in one pass. `-LogonType S4U` suits a box run over ssh.
- brainstem's `install.ps1` installs the Claude Code hooks; `-NoHooks` leaves `settings.json` alone.
- `stem-send`, `stem-stop` and stemd refuse to type into a psmux session that is attached or cannot be checked, unless
  `psmux-attached-ok` is in the state home.
- Projects work on a Windows node, and `fab` without curses says how to install it.
- **Measured on one Windows Server 2022 box (2026-12-22):** results matched the previous main, and that is not all green.
  34 of 79 brainstem suites fail there, and galaxy-brain's suite crashes in the PowerShell ACL helper.

## 0.1.0 (2026-12-07)

The first public release of the stack. The branch names and short commit ids in parentheses point
into the private history from before the public snapshot, so they do not resolve in this repository
(see "History starts here" in the README); they are kept so each line stays traceable for the maintainers.

### Added

- **`gb-actions`: GitHub Actions jobs for private repos on your own machines.** A runner helper per host
  (`helper install|check|register|remove`), the laptop path (`laptop [--remove]`), one-job runners and registered
  runners whose job-completed hook wipes the work directory and the runner user's home. Private, allowlisted,
  fork-disabled repos only, each registered runner in its repo's own slot (own account, explicit uid, 0700 home
  and runner dir, a unit drop-in scoped to them; up to `helper.max_slots` per host, a Docker repo alone on its
  host); `galaxy-brain` and `katra` refused by name; a code only ever on
  stdin; units under `ProtectSystem=strict`, off the LAN, capped, and holding the host's heavy-job lock per job.
  Path A: `mint`, `queue` and `poll` on the one machine that holds the token (Windows or root-owned), one-job
  runners only, the token's file and the config refused unless private to the holder.
  Off by default, and needs a security review before first use (`galaxy-brain/docs/ACTIONS-RUNNERS.md`).
  (`feat/actions-runners`.)
- **`GET /api/jobs` pages, and finished jobs can be archived.** `?limit=` (default 100, max
  1000), a `?before=<job_id>` cursor and `next`; a page opens only its own rows (one listing, no
  per-job read for the rest). `gb jobs archive --older-than AGE [--dry-run]` moves finished jobs'
  records into `jobs-archive/` (a sibling of `jobs/`) with a manifest line each, and `gb jobs unarchive <id>|--all` puts
  them back; `/api/jobs/<id>` and its `/log` fall back to the archive. Off by default.
  (`fix/jobs-paging`.)
- **One repository.** galaxy-brain, brainstem and minds-eye are three layers of one repository,
  and this release is published as a single snapshot commit; one roadmap (`katra/`, every artifact tagged `layer:<name>`); one CI matrix (Python
  3.8, 3.12 and 3.14 on Ubuntu, every layer in every cell; the macOS cells were
  trimmed for cost); one release path (`VERSION`,
  this file, `tools/release.py`, a checksummed source tarball per tag).
- **The event schema marker.** Every bus line a stack component writes carries top-level `schema`,
  the version of that line's shape for its kind (the grant lines are 2, every other kind 1, missing
  means 1). It is added at the write point, and no generic reader refuses a number above 1.
  (`oss/c4-schema-marker` 7d5a3d0, `oss/c4-schema-per-kind` 14a6ece.)
- **The surface gate.** `tools/stability.py` generates `docs/SURFACE.json` from the code: entry
  points, argparse trees, the gbd and stemd routes, event states and keys, and input-document
  versions. CI fails on a stale file, and `compare` applies STABILITY.md's release rules against the
  last tag. (`oss/stability-surface` cfd6c8b and c132ef5, `oss/surface-events` 5586c00,
  `oss/surface-compare` 0e83ccb, `oss/stability-marks` e2d9b6d.)
- **Docs:** `docs/SECURITY-MODEL.md`, the auth for every gbd and stemd route with file:line
  citations (`oss/security-model` 1152b90); `docs/OPERATOR-KEYSTROKES.md`, measured steps and keys
  for the everyday tasks and the time until a permission prompt shows (`oss/b2-keystrokes` 1dd6f24,
  `oss/h3-dialog-latency` 0bc713e; on a fresh install with the legacy token off, on a two-address loopback rig
  (two simulated machines on one host, a painted prompt), the second machine shows a permission prompt as
  waiting in a median of 5.3 s on the bus and 6.1 s in the federation view, 10 of 10 runs, `oss/h3-fresh-install`
  8bcea1a; a real two-host number is not measured yet); brainstem concept pages for liveness, placement, the ledger and
  leases, and loops (`oss/concepts` a7b37f3); a worked client for stemd's stable routes,
  `brainstem/examples/client`, run in CI (f117ff4).
- **Checks a stranger can rerun:** the install and uninstall round trip
  (`tools/stack_install_check.sh`, `oss/a6-install-hygiene` 37bd718); no fleet terms in install,
  preflight and `--help` output (`tools/stack_output_check.sh`, `oss/a5-no-fleet-jargon` 4ebee08);
  package-manager hints per platform (`tools/pkg_hint_check.sh`, `oss/a4-prerequisites` cd0be7a);
  the README's one-machine commands run as written (`tools/readme_quickstart_check.sh`,
  `oss/a2-readme-runs` 8e9748c); the timed first-run kit (`tools/timed_a3a.sh`,
  `oss/w1-timed-kit` 082fbb3); the keystroke and dialog-latency rig (`tools/keystrokes.py`).
- **A test that gbd's `/api/health` reports the root `VERSION`** (`oss/c2-health-version` 761370e).

### Changed

- **Neutral defaults.** Media hosts are empty unless `STEM_MEDIA_HOSTS` sets them; launchd labels
  are `org.galaxybrain.*`, and an upgrade finds and unloads the old label; `MANIFEST.json` names
  the MIT licence (`oss/w1-live-defaults` 67c41b3). Preflight names a leftover legacy service unit
  (`oss/w1-preflight-legacy-unit` 479742b). The Windows supervisor takes its paths and runner name
  from the environment, or from the checkout and the computer name (`oss/w1-windows-defaults`
  3af02e8).
- **Install hygiene.** `install.sh` prints every file it changes outside the repository, with its
  backup path, and the documented uninstall puts them back as they were before the first install, so
  later edits to them are lost, with a few things left to remove by hand (`docs/INSTALL.md`, Uninstall)
  (`oss/a6-install-hygiene` 37bd718). Every prerequisite is documented or checked, with the distribution's package manager
  named on Linux (`oss/a4-prerequisites` cd0be7a).
- **One machine is a supported setup.** Preflight reports missing peer files as a NOTE when no LAN
  is declared (`oss/a2-readme-runs` 8e9748c).
- **`eye` enters its workspace from inside tmux on tmux 3.4.** It resolves the client's tty
  instead of the pane's (`oss/eye-enter-tmux34` c025fff). The hop list counts a pane whose own
  process is the agent (`oss/b1-hop-live-only` 0581aa3).
- **The boundary gate checks a repository-owned, hash-pinned `docs/BOUNDARIES.md`**, not a private
  snapshot, and every cross-layer edge is classified (a450b1e, 8d1b511).
- **Docs corrected against the code:** gbd's bind rule (loopback, or inside a CIDR declared in
  `trusted-networks`), the `version` field, and a removed installer (`oss/d2-stale-docs` cb2bfff).

### Security

- **No private infrastructure ships.** `tools/f3_gate.py` checks every tracked file in CI against
  a ratchet baseline that only goes down (78583be, 1a2104f, 70fd089, 58f6221). Names, hosts and
  home paths are scrubbed from code and docs (2d647a8, 4d7904c, 23cf1e8; `oss/tests-residue`
  ca89e99, `oss/tests-residue-2` 7a9b370, `oss/docs-residue-1` efac1d7, `oss/docs-residue-2`
  8f719fd, `oss/bs-docs-residue-1` d5b897a).
- **Recorded fixtures carry no real session content.** Bus samples are scrubbed, and transcripts and
  pane captures are synthetic, keeping the shapes the tests replay (`oss/fixture-scrub` a329a1a,
  `oss/synthetic-transcript` 1a964e0, `oss/fixtures-residue` 68499bf).
- **The security model is written down** (`docs/SECURITY-MODEL.md`, above), including what is not
  claimed: no sandbox, a global unlock throttle, cleartext `lan-http`.

### Removed

- **The four `windows-bootstrap*.ps1` scripts.** They carried a fixed bootstrap key and had been
  superseded (f430a1b).
- **The vendored boundary-map snapshot**, replaced by `docs/BOUNDARIES.md` (a450b1e).
