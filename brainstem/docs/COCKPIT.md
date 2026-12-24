# The cockpit

The cockpit is stemd's main page, at **`http://127.0.0.1:7431/`** (or your stemd's address). It shows every session on
this machine and the other machines stemd can see, the conductor's conversation, one session's thread, and what is
waiting on you. From another machine it asks for the LAN token once and keeps a session cookie; **lock**, in the top
bar, ends that browser session.

![The cockpit on a neutral fixture: the rail, a session's thread and the Inbox](img/cockpit-doc-desktop-dark.png)

*Every screenshot here is a scratch stemd with invented sessions (alpha to foxtrot) and invented asks, never a real
fleet.*

The [operator console](CONSOLE.md) (`/ui/console.html`) is a separate, smaller page over the same routes.

## The screen

**The top bar**, left to right:
- the mark and `Galaxy Brain` with a `cockpit` chip;
- the **jump box**. Press `/`, type, and it lists the sessions and open asks the page already holds; ↑ and ↓ move,
  Enter opens, Escape clears;
- the **tally**: sessions, how many are working here, how many are waiting on you, how many are silent;
- **panes** `1 2 3`;
- **Asks · N open**, which opens and closes the Inbox;
- the clock (dropped under 1320px);
- the **theme** button (`◐ dark` / `◑ light`);
- **lock**.

Under 1600px the `⌘J` and `esc` hints and the `in <session>` chip drop, so the tally keeps its room.

**The rail**, on the left, lists the sessions (below). **The panes** take the rest: the conductor, the open session
and the Inbox.

## The rail

This machine's sessions come first, under a head that says how many are live of the panes listed (`5 live of 6
panes`), in **one order**:

1. **Pinned**: the sessions listed in `$CC_COCKPIT_STATE/cockpit-pinned`, in their own group above the rest. A `[header]`
   line in that file starts the next group (say, one group of lanes above another): groups show in file order, and
   inside a group the rail's own order applies (needs you, working, then the newest turn).
2. **Needs you**: an open ask names the session, or a dialog is on screen.
3. **Working.**
4. **Everything else**, newest turn first. A name only breaks a tie; it is never alphabetical.
5. **Parked**, in one folded group at the bottom: a snoozed project's sessions, and sessions idle with nothing in
   flight for over 24 hours. A parked session with an open ask is still *needs you*, and a pinned one is never parked.

Each row has two lines: the name, then its state and how recent it is (`working · active 3m ago`, `no work · idle
2d`). A shape leads the row, so colour is never the only cue: `●` working, `○` idle, `◆` a dialog, `–` silent or ended.
An accent badge counts the session's open asks. The `+` beside a row opens that session in a pane next to the
conversation.

Rows that are idle with work already on deck fold behind **`+ N quiet`**. Sessions with no agent left (dead,
never-started), and a runner's sessions it reports not live, fold behind **`show ended (N)`**. That choice is
remembered in this browser.

**Other machines** follow, one group each: a runner (its sessions from its gbd and bus, `N live · M listed · bus
state`), or a host read by stem-sweep's pane adapter (`… · observed, read-only`). Each gives its address where it
has one. The rail's foot shows the cloud machines, then the bus (how many lines are unconsumed and how far behind).

**Cloud** (read from `GET /api/cloud`): each cloud machine by its host label, what it has cost so far (a dash when the
cost is unknown, never `$0.00`) and the time left before its deadline. **Stop** asks for that machine to be stopped,
and only after you type `stop <name>`. It is a request: stemd writes one file that your own reaper acts on, and calls
no cloud API itself ([API.md](API.md#post-apicloudstop)).

## Panes

The panes present are the conductor (always), the session you opened, and the Inbox when it is open. **`1 2 3`** shows
the last one, two or three of them, so one pane is whatever you opened last. The choice is remembered in this browser.
The focused pane carries an accent line along its top.

**The Inbox** is open on a desktop while there are open asks, and closed when there are none, re-checked whenever the
asks are read. On a phone it starts closed. Opening or closing it yourself (the Asks button or its `×`) holds for the
rest of this page load. It is not remembered, so a closed Inbox never hides tomorrow's asks.

## A session

Click a row, its `+`, a jump box match, or press `⌘J` / `Ctrl+J`: a dialog first, then a silent session, then a
working one. The session's pane shows:

- crumbs (`fleet / <machine>`), its name, and one line of state;
- the **autonomy** select (`watch`, `confirm`, `dispatch`): the plan file's grant to the conductor for this session;
- `stop: stem-stop <name>`, the command to stop its turn in a terminal (the page does not stop turns);
- `×` to close the pane.

Three tabs follow:
- **Thread**: the transcript.
- **Pane**: the raw screen, on a dark terminal ground in both themes, because the pane keeps its own colours.
- **Context**: its plan (goal, on_deck, autonomy); PEERS, which says no route gives peer channels yet; RUNNER, with
  its labels and the line to attach in a terminal.

The tabs take the keyboard (←, →, Home, End). On Thread and Pane, the WORK line (its katra, or why there is none) and
the open asks for the session sit above the content; on Context they come last.

A session on another machine has **Pane** and **Context** only: its screen as its runner renders it, read-only, and
no composer, because a runner accepts no input over the network.

**The thread** draws:
- a day line where the date changes;
- your turns on the right, with `you · HH:MM` under them;
- the agent's turns with its initial and `name · HH:MM`;
- a run of tool calls folded into one `N tool calls` line;
- for a job the session asked for, one line per state change:
  `HH:MM:SS job-claimed …<last 8 of the id> on <runner> <seconds since its last line> <message>` (`on <runner>` only
  where the line names one);
- an **ask card**, read-only, after the turn that names the ask: its id, its state, its question and its options.
  The options are not buttons: **this page cannot answer an ask.** An open ask's card shows the terminal command
  that answers it, `stem-answer-sign <id> <choice>`, and **copy command**, which copies it up to the choice for you
  to type. [The example client](../examples/client/README.md) answers too. A closed ask's card says so.

Click any `ask:<id>` to open the Inbox at that ask's card.

![A session's thread with job lines and an ask card](img/cockpit-doc-thread.png)

## Sending

Both composers queue. Nothing is typed over you: stemd's one queue types a message only when the session's composer
is free. The line under the box says what the queue will do now:

| line | means |
|---|---|
| `gate: send · composer free` | it will be typed when the composer is free |
| `gate: hold · turn running` | it waits in the queue until the turn ends |
| `gate: refuse · dialog on screen` | the queue refuses text into a dialog: answer it at a terminal |
| `gate: refuse · no agent in this pane` | the pane is a shell, which would run the text, so it refuses |

On a keyboard, Enter sends and Shift+Enter is a new line. **Ctrl+Enter** or **⌘+Enter** sends on every device; on a
phone, Enter is a new line. Dropping or pasting a file into a composer uploads it (up to 25 MB) for that session and
puts its path in the message.

## The Inbox

Four sections:
- **waiting on you**: each session with a dialog on screen, with **look at it** to open it, then the open asks
  (stem-ask), each an ask card, with **full text** on a long one;
- **board**: decisions and pins. A decision's options are buttons, and clicking one records your answer;
- **out of work**: idle sessions with nothing on deck, each with **open it**;
- **queue**: on_deck across every plan, in order, with what each session's autonomy will do with it.

**Find an ask**, above the asks: a search over the id, the question, the session and the options, and four chips
(`open` and `snoozed` on by default, `answered today`, `this session`). What you searched for is kept in the URL, so
a reload or a shared link shows the same list. Each ask card has **copy link**, a link to this page with
`#ask=<id>`; opening it, or changing the address to it, opens the Inbox at that card. Where the browser will not
copy, the link is shown selected, to copy by hand.

## Keys

| key | does |
|---|---|
| `/` | focus the jump box (on a phone, the conductor's composer) |
| `⌘J` / `Ctrl+J` | open what needs you most: a dialog, then a silent session, then a working one |
| `j` / `k` | move focus down / up the rail's visible rows; focus survives the rail's refresh |
| Enter | open the focused row; in a composer, send |
| Shift+Enter | a new line in a composer |
| `Ctrl+Enter` / `⌘+Enter` | send, on every device |
| ←, →, Home, End | move between a session's tabs |
| Escape | close the phone drawer, else go back from a session |

## On a phone

At 760px and below:
- the top bar is 48px high;
- the sessions open as a full-screen **drawer** from the `☰` button. Focus moves to its first row, and Escape, its `×`,
  the browser's back or opening a row closes it. Focus returns to the button unless you opened a session;
- the view tabs are **conductor** and **inbox**;
- the tally takes a line of its own;
- the composer text is 16px, so the phone does not zoom.

![The phone drawer](img/cockpit-doc-phone-drawer.png)

## Themes

Dark is the default. The theme button switches to light and back, and the choice is remembered in this browser; the
page does not follow the OS preference. Every text colour is at least 4.5:1 against what it is drawn on in both themes,
and the focus ring at least 3:1, checked by `tools/console_a11y_check.py`.

![The light theme](img/cockpit-doc-desktop-light.png)

## What it writes, and what it cannot do

The page makes exactly six kinds of request that change anything, and `tools/console_check.py` fails the build on any
other:

| write | from |
|---|---|
| `POST /api/send` | a composer (queued, through the gate above) |
| `POST /api/board/answer` | an option on a board decision |
| `POST /api/plan/<session>` | the autonomy select |
| `POST /api/upload` | a file dropped or pasted into a composer |
| `POST /api/cloud/stop` | a cloud machine's **Stop**, after you type `stop <name>` |
| `POST /api/logout` | lock |

It cannot answer an ask (an answer is a signed respond: `stem-answer-sign` or the example client), stop a turn, or type raw keys into a
pane. Everything else it shows comes from the documented GET routes in [API.md](API.md).
