# Brand

## The name

**Brainstem.** Lowercase `brainstem` for the repo, the command prefix and the
session name; capitalised **Brainstem** in prose.

It is the part that keeps breathing and swallowing without being thought about.
That is the claim the software makes: the fleet's involuntary layer — pipes
attached, panes classified, messages queued and gated — running underneath
whatever anyone is actually thinking about.

### Names it is not

- **`sett`** — this repo until 2026-08-21. A sett is a badger's burrow; the
  tagline was "the threading plan that defines the weave", which belonged to a
  different idea.
- **`cc-cockpit`** — before that. The `~/.cockpit` state home and the
  `cc-cockpit` markers in installed rc files still carry it, deliberately:
  those are an installed-file format, and renaming them would orphan every
  machine that has run the installer. Do not "tidy" them.

Old names survive in exactly two places on purpose — the rename note in
`README.md`, and provenance strings in `fixtures/MANIFEST.json`, which record
what a capture was taken from and are evidence rather than configuration.

## Command naming

Every command is `stem-<verb>`: `stem-status`, `stem-send`, `stem-open`. The
daemon is `stemd`. The one thing that looks like a command and is not is
`stem-event: drain` — that is the literal line the daemon types into a
composer, and there is no program by that name.

Pre-rename names survive as symlinks in `bin/` so live fleets keep resolving.
They are shims, not aliases to document; `docs/CLI.md` lists the real ones.

## Voice

The house style, in the code and the docs both:

- **Say what was measured, not what is believed.** A comment that records the
  date, the numbers and what was ruled out is worth more than one that explains
  the obvious.
- **Be unflattering where that is the honest reading.** `docs/ENFORCEMENT.md`
  leads with how much is *not* enforced; `READINESS-REPORT.md` has a section on
  what is not proven. A document that only lists strengths is an advertisement.
- **Name the incident.** Fixes here are written with the failure attached —
  what broke, what it cost, and why the obvious fix was wrong if it was.
- **No exclamation marks, no emoji, no "simply".** If something is simple the
  reader will notice without being told.

## Colour and marks

There is no logo. The one visual vocabulary is the fleet status glyph set,
which is functional rather than decorative and should not be restyled without
changing what it means:

| glyph | state |
|---|---|
| blue `●` | working |
| red `◌` | needs you |
| amber `◌` | idle |
| green `✓` | done |
| red `⚑N` | N sessions waiting on you |

The TUI uses a Tokyo Night palette, set in the `~/.tmux.conf` block the
installer writes.

## Using the name

MIT licensed, so the code is yours to fork. Please do not use the name
**Brainstem** for a fork in a way that implies it is this project, and do not
imply endorsement by the author.
