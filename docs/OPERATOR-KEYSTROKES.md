# Operator keystrokes, measured

How many steps and keys the operator's five everyday tasks take: see the fleet, hop to a session, send it
an instruction, answer an ask, and spot a stall. Every number on this page was **measured** by typing into a
real tmux client, one key at a time, and checking the result on the screen or the bus. Nothing is estimated.
Where something could not be measured, the page says so and why.

## How it was measured

`tools/keystrokes.py RUNDIR` builds an isolated rig, types each flow, verifies it, and deletes the rig:

- an inner tmux server with three fake agents. Each is a process named `claude` printing one of brainstem's
  recorded pane fixtures, so the classifier reads them as `prompt-idle` (alpha), `stalled` (beta: a working
  footer that never repaints) and `dialog` (gamma);
- a scratch stemd on loopback, with its state, the gb state and HOME all inside RUNDIR;
- a host tmux server whose one pane is a real tmux client of the inner server. Keys go to that client, so
  they pass through its key tables exactly as a person's would.

Every process starts from an empty environment, so the rig never sees a real fleet. A count is the keys
actually sent: one per character, plus one for Enter. Run it yourself:

```
python3 tools/keystrokes.py "$XDG_RUNTIME_DIR/keystrokes"
```

## The CLI

Measured on Ubuntu 24.04, tmux 3.4, Python 3.12, at the commit that adds this page. Every row was
verified.

| task | steps | keys | what is typed | verified by |
|---|---|---|---|---|
| see every session | 1 | 12 | `stem-status` | a row per session with its class |
| spot a stall | 1 | 12 | `stem-status` | beta reads `stalled`, with "no output for …" |
| read one session | 1 | 21 | `stem-peek alpha -n 5` | the last lines of alpha's pane |
| send an instruction | 1 | 32 | `stem-send alpha "run the tests"` | a `sent` line for alpha on the bus |
| answer an ask | 2 | 51 | `stem-ask --list`, then `stem-ask --resolve <id>` | an `ask-resolved` line on the bus |
| hop to a session | 1 | 29 | `tmux switch-client -t =alpha` | the client now shows alpha |

How the counts scale:

- **send** is 19 keys plus the session name plus the text. The text here is 13 characters and the session
  name 5.
- **answer an ask** is 16 keys to list, plus 19 and the 15-character ask id to resolve. Copying the id is
  not counted, because a terminal's copy is not a keystroke the rig can send.
- **see** and **spot a stall** are the same command: one `stem-status` shows every class at once, including
  `stalled` and `dialog`.
- **A dialog also turns into an ask.** In the same rig, stemd minted an ask by itself after gamma had shown
  a dialog for 2 minutes, so `stem-ask --list` (16 keys) surfaces dialogs too.

## eye

Measured the same way, by typing into a real client of the inner server.

| task | keys | result |
|---|---|---|
| open the workspace | 4 (`eye`, Enter) | the workspace is **built**; entering it from inside tmux 3.4 failed when this was measured and is fixed (see the finding below) |
| enter it, by hand | 27 (`tmux switch-client -t =eye`, Enter) | the navigator appears, listing every session |

**Finding, FIXED after this page was measured: on tmux 3.4, `eye` run inside tmux built the workspace and could not enter it.** It printed
`can't find client: /dev/pts/N`. `cli._enter` passed `_own_tty()`, the tty of the pane `eye` runs in, to
`switch-client -c`. tmux 3.4 accepts only a client's tty there, and a pane's tty is never one. Reproduced by
hand in the rig: `tmux switch-client -c $(tty) -t =eye` failed the same way, while `tmux list-clients` showed
the client on a different pts. **Fixed in 830299ee3a (2026-11-28):** `_enter` now asks tmux for the client's tty
(`#{client_tty}`) and uses it only when `list-clients` lists it (`minds-eye/mindseye/cli.py`, `_client_tty`); when no
client can be named it attaches in a fresh environment instead of moving someone else's terminal. The test
`minds-eye/tests/test_enter_from_tmux.py` drives a real scratch tmux server with a real attached client on a pty and
checks the client ends up on the target session (it passes on tmux 3.4). The "open the workspace" count above was
measured before the fix and has not been re-measured.

**Not measured, and why:**

- **hop, pick and attach inside eye.** `<prefix> j` showed no picker, and Enter on a navigator row did not
  move the client. The rig cannot tell whether that is because the workspace was entered by hand (past the
  bug above) or because the picker lists only agents and the navigator showed the fake agents as `shell`.
  These need a run on a real agent fleet.
- **spot a stall and a dialog in eye.** The navigator's STATE column showed the fake agents as `running`, not
  `stalled` or `dialog`. Its agent detection does not recognise the rig's fake `claude`, so the rig cannot
  measure this.
- **send and answer an ask in eye.** Once a session is in a panel, sending is typing into it: the text plus
  Enter, with no command around it. eye has no ask surface; asks are answered with `stem-ask` or from the
  board.

## Time until a permission prompt shows as waiting

How long a session that stops on a permission prompt takes to read as waiting, measured with
`tools/keystrokes.py RUNDIR --dialog-latency 10` in the same rig. Each run starts a fresh fake agent. It paints
an idle pane, waits 4 s, then clears the pane, paints brainstem's recorded permission-prompt fixture
(`dialog-trust-folder.txt`, the screen stemd's readers parse as a dialog), and records the time it painted it.
The clock stops at the first `stem-status` (polled every 0.1 s) whose row for that session reads `dialog`.

Ubuntu 24.04, tmux 3.4, Python 3.12, 10 runs:

| | seconds |
|---|---|
| fastest | 0.62 |
| median | 1.14 |
| slowest | 1.90 |

All 10 runs read `dialog`. The spread is about one stemd survey pass: stemd classifies every pane every 2 s
(`SURVEY_EVERY`, `brainstem/bin/stemd:261`), so a prompt painted just after a pass waits for the next one.

**The bus says nothing within 15 s.** No run produced a bus line about the session in the 15 s after the paint.
The waiting state is visible through `stem-status` and stemd's own views, not as an event. The first bus line
the rig saw for a dialog was the ask stemd mints by itself after the dialog has stood for 2 minutes (see the CLI
section). That timing was seen once, not measured over runs.

**Not measured here:** a real Claude Code session raising a real permission prompt. That half needs a live
agent and comes later.

## Time until ANOTHER machine shows it

H3's remote half: the same permission prompt, painted on machine B, timed until machine A shows the
session as waiting. `tools/keystrokes.py RUNDIR --remote-dialog-latency 10 --window 60` builds two machines on
two loopback addresses (A the conductor on 127.0.0.1, B a runner on 127.0.0.2; a `gbd` and a `stemd` each, A
mirroring B, the per-node credentials of `galaxy-brain/README.md` step 4). A asks B for a gb session whose pane
paints the same fixture; from the paint, four views are polled every 0.5 s. Ubuntu 24.04, tmux 3.4, 10 runs,
seconds from the paint.

**These are fresh-install numbers.** The rig's setup notes say it: B has no shared token and the legacy switch is
off, so A's stemd can only present the per-node credential (`gb peer-token`, #4b in
[`brainstem/docs/MIGRATION-federation-bearer.md`](../brainstem/docs/MIGRATION-federation-bearer.md)). A's
`runners` line carries `bearer=lan-http`; the run without it is the second table. Measured at `e8c471599`, which
includes the dialog hold described after the tables.

Run: `tools/keystrokes.py RUNDIR --remote-dialog-latency 10 --window 60 --legacy off --bearer-label on`.

| view | seen | fastest | median | slowest |
|---|---|---|---|---|
| B's own `stem-status` (control: the classifier reads the pane on B) | 10 of 10 | 0.05 | 0.45 | 4.97 |
| A's `stem-status` | **0 of 10** | | | |
| A's `/api/federation` row for the session exists | 10 of 10 | 0.05 | 0.29 | 0.45 |
| A's bus: `session-state ... new -> dialog` | 10 of 10 | 3.05 | 5.28 | 8.33 |
| A's `/api/federation` row carries that state | 10 of 10 | 4.87 | 6.13 | 8.33 |

**Plainly: A shows the prompt as waiting after about 5 to 6 s (slowest 8.3 s), on every run, with no legacy token.**
The wait is no longer the 30 s hold: B's own bus carries the line at 0.05 to 3.3 s (median 2.5 s) and mirroring
adds the rest. For comparison the older numbers, taken before the hold change and with the legacy token on, were a
median of 32.4 s on A's bus and 33.3 s in the federation view.

**Why it is not 30 s any more:** stemd announces a class change only after the pane has held it (the anti-flap
hold, `HOLD_S` in `brainstem/bin/_stem_hostrecords.py`, there because a flapping pane once paid 113 retractions).
That hold used to apply to a dialog too, which put the median at about 32 s. A dialog now needs 2 surveys and no
30 s floor; every other class change keeps the full hold.

**Control, README step 4 as written** (`--bearer-label off`, 3 runs, window 25 s):

| view | seen |
|---|---|
| A's `/api/federation` row exists / carries the state | **0 of 3** (`runner bnode not reachable: bearer not granted`) |
| A's bus: `session-state ... new -> dialog` | 3 of 3 (2.4, 3.8, 5.1 s) |

**What a fresh install shows today:**

- A's `runners` line for B must carry `bearer=lan-http`. **The line README step 4 writes does not, yet**, and
  `/api/federation` then answers `bearer not granted` and lists nothing, while the mirrored bus still works.
- With the label, the stemd-to-gbd federation view works on per-node credentials alone; do not switch the legacy
  token on to get it.

`stem-status` on A never lists B's session (10 of 10), since it reads A's own tmux. The only remote views are the
federation row and the mirrored bus.

**Not measured:** a real Claude Code prompt (this is a painted fixture), a real LAN (one host, two loopback
addresses), and B's stemd sharing a host with A's (each uses its own `--port`).

## Related

- [`brainstem/docs/CLI.md`](../brainstem/docs/CLI.md): every command above, with its flags.
- [`minds-eye/README.md`](../minds-eye/README.md): the workspace and its keys.
