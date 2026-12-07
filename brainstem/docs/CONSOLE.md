# The operator console

A browser page served by stemd beside the main UI: **`http://127.0.0.1:7431/ui/console.html`** (or your stemd's
address). It shows the whole fleet on one screen, lists what is waiting on you, can show one session's screen or
transcript (read-only, each off until you tick its box), and has exactly one write: a box that queues a message to a
session on the machine stemd runs on.

The page reads only the documented stemd routes ([API.md](API.md)); [a client that does the same from a program](../examples/client/README.md) is a few lines of standard-library Python.

![The console on invented sample data](img/console-demo.png)

*The sample data above is invented (`?demo=1`). It is what the live page looks like, with your sessions in it.*

## Open it

1. Start stemd (`stemd`, or the service the installer set up). On the same machine open
   `/ui/console.html`; nothing else is needed. From another machine you need the LAN token, entered once in the
   [main UI, the cockpit](COCKPIT.md), which gives the browser a session cookie the console then uses.
2. To look around without a fleet, add **`?demo=1`**: invented sessions, hosts and asks, and a banner saying so.
   Nothing is requested from the daemon and nothing can be sent in demo mode.
3. If a panel says **locked**, the browser has no session: open the main UI, enter the token, come back.

On a phone-width screen (under 40rem) the panels stack in one column and the agent tree starts collapsed: a manager with
its agents is a native disclosure that says how many are inside (`2 agents`), opened with one tap or the keyboard, and
your own open or closed stays as you left it when the page refreshes. There is no horizontal scroll at 320 px, with
real names or with a 300-character unbroken one in every panel (measured in a real browser, at 320, 360, 390 and 768).

![The same page, narrow, tree collapsed](img/console-demo-narrow.png)
![The same page, narrow, one manager opened](img/console-demo-narrow-open.png)

The light theme follows the OS preference (the same page, narrow):

![The same page, narrow, light theme](img/console-demo-narrow-light.png)

## Read it

**The top bar** counts what needs your eye: agents *working*, agents that *need you* (stopped on a permission
prompt), agents that are *silent*, *open asks*, and how many runners answered.

**The glyphs** are the fleet's own (see [the brand notes](../branding/BRAND.md)):

| glyph | meaning |
|---|---|
| blue `●` | working |
| red `◌` *needs you* | stopped on a permission prompt: only a person can answer it |
| amber `◌` | idle, sitting at a prompt |
| green `✓` | done |
| red `◌` *silent* | dead, stalled or never started: nothing is happening there |
| grey `○` | unknown: a pane class this console does not recognise |

**Agents** is a tree: the director on top, the managers under it, each manager's agents under that, and anything
that fits nowhere under *unplaced*. Each row shows the session's kind (`claude` or `codex`) and its state. The tree
is built by a rule, not read from a registry, so it can misplace a session: see "How the tree is decided" below.

**Fleet map** lists every runner stemd knows. A runner it could not reach stays on the list, in red, with the
reason (`bearer not granted`, `HTTP 401`, a timeout), so an absent machine is never mistaken for an idle one.

**Job lifecycle** follows each job from `queued` through `claimed` and `running` to `done`, `failed`,
`cancelled`, `unassigned` or `refused`, newest first. It starts empty and fills as events arrive; a job that
finished before you opened the page is not in it.

**Asks waiting on you** are the open questions, with the project, the kind (`choose` or `answer`), how many options,
how long ago it was asked, and the text. They are read only here, and in the [cockpit](COCKPIT.md) too: answer one through the board's signed answer route
(`POST /api/requests/<id>/respond`, [INTERACTION-REQUESTS](INTERACTION-REQUESTS.md#answering-from-the-board-2026-10-23-review-items-a1-a9-and-r1)) or with `stem-ask --resolve`.

## Send a message

Pick a session, write the message, press **Send**. It is queued for that session and typed when the session is
free, exactly as `stem-send` does it: it waits while a turn is running or the composer already has text, and it
is refused outright when the session is stopped on a permission prompt (the prompt must be answered first; the
console marks such a session *blocked*). Below the box you see what is still waiting. Only sessions on this
machine are listed: a session on another runner takes no input from here.

What the status line can say, and what it means:

| it says | what happened |
|---|---|
| `queued for <session> (message <id>); it is typed when the session is free` | accepted; it will be typed when the session is free |
| `refused by a gate (403): ...` | the daemon refused the request itself (see below); nothing was queued |
| `locked: unlock in the main UI first` | the browser has no session |
| `refused: this host name is not allowed (421)` | you reached stemd by a name it does not accept |
| `refused: the message is too large (413)` or `wrong content type (415)` | not something this page produces; a proxy in between altered the request |
| `refused: slow down (429)` | the daemon's rate limit; wait, then send again |
| `not sent: <reason>`, e.g. `not sent: no such session` | anything else the daemon said; `no such session` means it ended while you were typing |

A refused message stays in the box, so nothing you typed is lost. One message goes at a time, and nothing is ever
sent by a key press or on a timer.

## How the tree is decided

Nothing the daemon publishes says who manages whom, so the tree comes from one rule (`buildTree` in
`web/ui/console-model.js`): the director is the session named `conductor`; a manager is a session named for a project
that has an open ask; an agent belongs to the manager whose project name starts its own session name
(`project-x-reviewer` under `project-x`); everything else is *unplaced*. A fleet that names sessions differently will
see more of them unplaced. When the design says where the hierarchy lives, replace that function; the page and its
tests do not change.

## What it cannot do yet

- Answer an ask or press a key: later slices, each reviewed on its own. (A session's screen and its transcript can be
  read, read-only and off by default: [screen](#read-a-sessions-screen-slice-d), [transcript](#read-a-sessions-transcript-slice-e).)
- Show jobs that finished before the page opened, or a runner's own job list: the daemon's job route needs a
  credential a browser does not hold, so the feed reads the same events off the bus stream.
- Guarantee another machine appears in the fleet map on a fresh install: that depends on stemd presenting per-node
  credentials to that runner (#4b). Where it does not, the runner is listed as unreachable, with the reason
  (`HTTP 401` measured before #4b), and its sessions are absent from the map.

## The message box, as built (slice B)

One write, on a button press, never on a timer or a key: `POST /api/send` with `{session, text, source: "console"}`,
`Content-Type: application/json` and `X-Stem-Client: console`, from the page's own origin with its session cookie.
The daemon's gates decide, and the console adds none of its own to relax: the Host check (421), authentication
(401), a cross-site `Origin` or `Sec-Fetch-Site` (403), a missing `X-Stem-Client` (403), a content type that is not
JSON (415), a body over 64 KiB (413), a body that is not an object (400), and then the send queue's own rules: a
message is refused on a permission prompt and held while a turn runs or the composer holds text. Only sessions of
this machine are offered, since a session on another runner takes no input from here. The console limits a message
to 2000 characters (the daemon allows 16000 bytes), says which gate refused a send, keeps a refused message in the
box, and allows one send in flight. A message is queued, not typed on the spot: `GET /api/queue` shows it waiting.

Not in this slice: answering an ask, raw keys, reading a pane or transcript (reading came later, in slices D and E, as
reads only; answers and keys are still not built).

## Read a session's screen (slice D)

The **Screen (read-only)** panel shows one session's visible screen, and it is **off by default**: until you tick
*read one session's screen*, the page makes no screen request at all. Ticked, with a session chosen, it reads
`GET /api/screen/<session>` ([API.md](API.md), a read-only route) on each refresh, for that one session only; untick
it and the panel is cleared and the reads stop. It never types into the session, answers it or sends it a key, and
the demo page (`?demo=1`) never reads a screen.

The picker lists this machine's sessions and then each reachable runner's as *name on runner*; picking one reads
`GET /api/screen/<name>@<runner>`, which stemd proxies to that runner, read-only, under the runner's `bearer=` grant
([API.md](API.md)). A runner that is down is listed as an entry that cannot be picked and says why (*host-c:
unreachable (bearer not granted)*), and a read the runner refuses shows the runner and its reason (*runner host-a:
... (bearer not granted)*) in the panel's status line: the rest of the page, and its next refresh, are unaffected.

It shows **text and nothing else**. stemd already filters a screen (SGR colour kept, every other escape and control
removed); the page then removes the colour codes too, and anything else that got through (an escape, a C0 or C1
control, a bidi override), keeping tabs and newlines (`screenText` in `web/ui/console-model.js`), and puts the result
in a `<pre>` by `textContent` only, so screen content can never become markup. The escaping fixture in
`tools/console_model_test.js` feeds it HTML, a window-title and a hyperlink sequence, a screen clear, C1 and a bidi
override, and checks what is left is inert text with no element created from it. A wide pane scrolls inside the
panel, never the page.

## Read a session's transcript (slice E)

The **Transcript (read-only)** panel shows the recent conversation of one session on this machine, and it is **off
by default** like the screen panel: until you tick *read one session's transcript*, the page makes no transcript
request at all. Ticked, with a session chosen, it reads `GET /api/transcript/<session>?limit=40` ([API.md](API.md),
read-only) on each refresh; untick it and the panel is cleared and the reads stop; the demo page never reads one.

It shows each part as its role, its kind and its text (`transcriptView` in `web/ui/console-model.js`): what was
said, a tool call as `tool <name>: <what it did>`, a tool's result (capped, and marked when it was an error).
**It never shows** the transcript's file path (it names this machine's home), and never a thinking part. Every
string goes through the same filter as a screen and reaches the page by `textContent` only; long lines wrap inside
the panel. The escaping fixture in `tools/console_model_test.js` covers HTML, escape sequences, a thinking part and
the path. Only this machine's sessions are offered: the route reads local transcripts.

## Kept to one write by a test

`tools/console_check.py` reads the four files and fails the build on any write but the pinned one (exactly one
`method:`, `POST`, on `/api/send`, with `X-Stem-Client` and a JSON content type, in a function called from nowhere
but the button's click handler), a `PUT`/`PATCH`/`DELETE`, an `innerHTML`, `eval`, an external URL, a route that is not
a documented `GET`, or a CSS token it does not define. A path the page builds at run time (`"/api/screen/" +` a session
name, likewise `/api/transcript/`) passes only as a documented prefix plus exactly one parameter
(`/api/screen/<x>`); nothing else widens.
`tools/console_model_test.js` (node) tests every rule above and renders the demo mode; `tools/console_live_check.sh`
runs a throwaway stemd and a private tmux session and checks, against the real daemon, that the page renders a real ask,
that its send works, and that each gate above refuses its case: a cross-origin POST, a cross-site fetch, no
`X-Stem-Client`, a `text/plain` body, a foreign Host, an unknown session, an array body and an oversized body are
refused with the right status, and none of their text is ever typed into the pane or left in the queue. Answers and
keys sent are later slices, and each is a review of its own.

The same check reads the cockpit (`index.html` and every `app*.js` beside it), which has more than one write by
design, so its writes are pinned to a list instead of to one: a `POST` to anything but `/api/send`,
`/api/board/answer`, `/api/plan/<x>`, `/api/upload` and `/api/logout` fails, as do any other method, a `method:` the
check cannot tie to an `api()` call, and a `fetch` outside the one `api()` helper (the helper adds `X-Stem-Client` to
every write). `innerHTML` is counted, and the build fails if the count rises above its recorded ceiling (`COCKPIT_INNERHTML_MAX`,
0 since the cockpit's Content-Security-Policy; see [SECURITY.md](../SECURITY.md#the-cockpits-content-security-policy),
which also lists what the check enforces about that policy and the future signing call). Every `GET` and stream the cockpit opens must be a documented route, and a path
built at run time counts as `<x>` in its place.

## When something is empty or broken

Every panel tells a real zero from a failure. A source that answers with nothing shows its plain empty line (`no agent
sessions`, `no other runners configured`, `nothing is waiting on you`, `no job events since this page opened`). A source
that fails shows its own error in its own panel and nowhere else: `/api/x answered 500`, `locked: unlock in the main UI
first` for a 401, or `stemd is not answering (...)` when the request itself fails. A runner whose gbd cannot be reached
stays in the fleet map as unreachable, with the reason. The top bar shows `?` and `(unavailable)` for a number whose
source failed, never a false zero; the chat list says `fleet unavailable: ...` instead of `no sessions on this machine`;
a dropped `/events` stream says so in the job panel (the jobs already seen stay) and the note goes when it reconnects.
`tools/console_model_test.js` carries a fixture for each of these on a fake page.

## Keyboard, screen readers and themes

Everything the page does with the keyboard is native: Tab reaches the skip link first, then the message box's
session list, text and button, then the screen panel's box and session list, then the transcript panel's, then the
footer link, in page order (no positive `tabindex`). Each panel is a named
region (its heading), the header, main and footer are landmarks, and the status glyphs are `aria-hidden`: a runner row
says `reachable`/`unreachable` and an ask says `needs you:` in words. Focus is a 2px ring, `--focus`, that is at least
3:1 against both backgrounds.

There are two themes. Dark is the default; light follows the OS preference, or `data-theme="light"` forces it and
`data-theme="dark"` pins dark. `tools/console_a11y_check.py` computes the WCAG contrast of every text colour on each
background it is drawn on (the page, a panel, the banner, a button) in both themes and fails under 4.5:1 (the focus ring
under 3:1), and checks the landmarks, accessible names, focus rule and hidden glyphs. The first measurement found
`--muted` at 2.8:1 and `--silent` at 4.2:1 in the dark theme; both are fixed, and the numbers are the check's, not
a guess. The same tool measures the cockpit's `app.css`: every `color:` against the background its rule paints (or
against the page, panel and raised surfaces when the rule paints none), and the focus ring. Once `app.css` declares a
light theme, both copies (the OS preference and `data-theme="light"`) must be present and identical, and every
colour is measured in it as well.

The measured ratios (a snapshot at gb 52d48270, 2026-11-29; `python3 tools/console_a11y_check.py --table` prints them
from the live stylesheet, and the check itself, run in CI, is the authority if they ever differ):

| text | on | dark | light | needs |
|---|---|---|---|---|
| `--ink` | `--bg` | 10.59:1 | 13.65:1 | 4.5:1 |
| `--ink-2` | `--bg` | 8.10:1 | 13.65:1 | 4.5:1 |
| `--muted` | `--bg` | 5.79:1 | 6.06:1 | 4.5:1 |
| `--working` | `--bg` | 6.79:1 | 6.27:1 | 4.5:1 |
| `--needs` | `--bg` | 6.46:1 | 5.78:1 | 4.5:1 |
| `--idle` | `--bg` | 8.55:1 | 6.32:1 | 4.5:1 |
| `--done` | `--bg` | 9.35:1 | 6.42:1 | 4.5:1 |
| `--silent` | `--bg` | 5.66:1 | 6.00:1 | 4.5:1 |
| `--unknown` | `--bg` | 5.79:1 | 6.06:1 | 4.5:1 |
| `--ink` | `--panel` | 11.14:1 | 15.55:1 | 4.5:1 |
| `--ink-2` | `--panel` | 8.52:1 | 15.55:1 | 4.5:1 |
| `--muted` | `--panel` | 6.09:1 | 6.91:1 | 4.5:1 |
| `--working` | `--panel` | 7.14:1 | 7.15:1 | 4.5:1 |
| `--needs` | `--panel` | 6.80:1 | 6.58:1 | 4.5:1 |
| `--idle` | `--panel` | 8.99:1 | 7.20:1 | 4.5:1 |
| `--done` | `--panel` | 9.84:1 | 7.31:1 | 4.5:1 |
| `--silent` | `--panel` | 5.96:1 | 6.83:1 | 4.5:1 |
| `--unknown` | `--panel` | 6.09:1 | 6.91:1 | 4.5:1 |
| `--idle` | `--banner` | 7.47:1 | 5.81:1 | 4.5:1 |
| `--ink` | `--banner` | 9.25:1 | 12.56:1 | 4.5:1 |
| `--ink` | `--line` | 8.32:1 | 10.95:1 | 4.5:1 |
| focus ring `--focus` | `--bg` | 9.96:1 | 6.27:1 | 3.0:1 |
| focus ring `--focus` | `--panel` | 10.48:1 | 7.15:1 | 3.0:1 |

The lowest text ratios are 5.66:1 (`--silent` on the page, dark) and 5.78:1 (`--needs` on the page, light).

## Checking it on Windows

`tools/console_win_check.py` runs the console against a throwaway `stemd` on any OS, read-only and with no tmux at
all: it fetches the four `/ui/console*` files, every route `console.js` requests (the list is read from the script,
so a new route is fetched the day it is added), `/events` by its headers, then `tools/console_check.py` and, when node
is installed, the model test. A route built at run time (the screen's and the transcript's) is fetched with a session
name no one has and with a hostile one (`<script>`, `../`, `@`), and each must answer a JSON error, never 200, a 5xx
or HTML; and the served page must carry the screen and transcript panels with both boxes **unchecked**. It makes no
POST. On the Windows runner it is wrapped by `tools/win_job_console.ps1`, a
gb command job that keeps everything in one temp directory and clears the variables that could reach a live session.
Run on a real Windows machine at gb 5a601b3, before slices D and E: 13 of 13 (today's check has 19 steps, the
screen and transcript probes added, and has not yet run there). A scratch `stemd` came up on loopback with no tmux, the four `/ui/console*` files were served with the right types, the four routes the page reads answered 200 with JSON, `/events` answered as an event stream, and `tools/console_check.py` and the node model test passed. The live `stemd` on that machine kept the same process before and after, untouched. So the operator console works on real Windows.
