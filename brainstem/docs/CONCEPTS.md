# Concepts

The vocabulary, and which layer owns each word. If a term is the fabric's, Brainstem
uses it and does not redefine it.

## Whose word is whose

| word | owner | meaning |
|---|---|---|
| session, job, runner, node | **fabric** | the mechanism. Brainstem reads these and never invents them |
| federation, origin, peer | **fabric** | how a bus line crosses a host |
| **director** | Brainstem | the one top-level agent. Interprets the operator, delegates, arbitrates across projects |
| **conductor** | Brainstem | what the cockpit and the READMEs call the director: director = the conductor role's charter name |
| **manager** | Brainstem | one per project. Owns that project's roadmap. Never speaks for another project |
| **ask** | Brainstem | something only a human's hands can settle |
| **plan** | Brainstem | what a session is *for*, and the only place autonomy is granted |
| **envelope** | Brainstem | what a manager may do without asking |
| **charter** | Brainstem | a role's contract, as prose |

## The fleet primitives

Four concepts have pages of their own, because each is a rule the code enforces rather than one
fleet's habit:

- [Liveness](concepts/liveness.md): a session's class, and the one stuck rule every collector shares.
- [Ownership and placement](concepts/placement.md): who a session belongs to (`stem-place`), and why
  that routes pages but grants nothing.
- [The ledger and leases](concepts/ledger.md): owned work with a clock (`stem-task`), claims on scarce
  machines, and moving old work in (`stem-import`).
- [Loops](concepts/loops.md): unattended sessions, the beat that ends a lap, and installs that revert
  themselves (`stem-pin`).

## Ask

Something only the operator can settle: a decision, a credential, a physical act, a
dialog on screen.

An ask is **minted once** through `stem-ask`, which returns `[ask:<id>]`, and
every layer above refers to it **by that id and never by paraphrase**. A
restated ask is a lost ask with better manners.

Its state is a **fold** over `ask-opened` / `ask-acked` / `ask-resolved` on the
append-only bus — never a mutable field. That buys compare-and-set for free,
survives a restart, keeps a permanent audit trail, and leaves one store rather
than two that disagree. `resolved` is absorbing: an ask never reopens, because
otherwise "what is waiting on the operator" would depend on arrival order rather than
on what happened.

**The rule that makes extra layers survivable:** an ask never travels *through*
a layer. A manager cannot paraphrase one and a router cannot dismiss one. Both
may lose conversation — annoying, recoverable. Neither may lose an ask.

## Plan

`plans/<session>.yml`. Goal, `on_deck`, notes, and `autonomy`.

**A missing plan means `watch`.** That is a meaning, not a gap — nothing in Brainstem
may treat a missing authority file as permission.

> Today this is charter-only: no send path reads it. See
> [ENFORCEMENT](ENFORCEMENT.md).

## Envelope

`policy/<project>.yml`. What a manager may do without a human: capabilities as
a closed allow-list, a budget, and a `never` list that is checked afterwards so
it can only ever subtract.

Admitted by **code**, not by a model deciding a proposal looks reasonable.
Outside the envelope is not a refusal — it becomes an ask.

> Today none of that runs. The schema exists at `schema/envelope.schema.json` and
> nothing reads it: no send path opens a policy file, so nothing converts an
> out-of-envelope action into an ask on anyone's behalf. See
> [ENFORCEMENT](ENFORCEMENT.md), which lists it under "designed, not built".
>
> The paragraph above is the design and is written in the present tense; this
> note is here because the section on **Plan** already carries the same caveat
> and this one did not, so the file was honest about one unbuilt thing and
> asserted the other as operating. A manager reading it would believe its own
> care was somebody else's job — which is the failure `charters/manager.md`
> carried until 2026-08-25 in almost the same words.

## Charter

A role's contract as prose: what it owns, what it may never do, the shape of
its answers.

You cannot compile a charter, and an agent that ignores one fails silently. But
you *can* check whether the copy it is obeying is the copy you shipped — so
charters ship as **templates** and installing *renders* them, recording a
checksum. `stem-install --drift` diffs instance against template. That does
not make anyone obey it; it means "is it running the charter we think?" has an
answer.

A fleet's own rules go in `charter-local.md` in the state home. Installing adds them after the shipped text, marked as
local ([INSTALL](INSTALL.md#your-own-rules-the-local-charter)).

## The bus

`~/.cockpit/events.jsonl`, append-only, one JSON object per line, ten base keys.
The fabric appends to it directly; Brainstem folds it.

**Append-only is a contract, not a preference.** The drain nudge is defined as
bus-size-minus-cursor, so a rewrite silently resets every cursor to zero and
replays history as new — which happened, and cost twelve days of false replay.
stemd fingerprints the file (inode, size, head sha256) and emits
`bus-rewritten` when the contract breaks.

`events.cursor` belongs to the director and to nothing else. A process that
advances it is marking mail read on behalf of the one reader.

## The filter, and the digest

76% of the bus is three literal state values ticking, and over half of it is one
session watching itself. The **deterministic filter** is a deny-list — an
unclassified kind is *shown*, because a false keep costs a line of reading and a
false drop costs an ask nobody ever sees. Measured: 366/day to 49/day, no model.

The **digest** groups what is left: every decision on its own line with its own
words, the routine grouped, the remainder counted. A cheap-model router was
ratified for this job and measured missing two thirds of real asks; see
`history/AMENDMENT-ROUTER.md`.

## The one gate

Four things once typed into panes and three carried their own copy of the guard.
Now everything enqueues and one drain loop decides, through one `gate()` that
answers **three** ways, because "not now" and "not ever" are different:

- **refuse** — a dialog is on screen (the Enter would answer it), no agent is
  running in the pane (the text would be *run* by a shell), or the pane is `dead`.
  A dispatch passes `allow_dead`, because typing into a dead pane's live composer
  is the restart; the drain nudge does not, because nobody is reading a dead pane.
- **hold** — a turn is running, the pane cannot be read, or the composer holds
  text a human typed.
- **send** — a live composer with nothing on it.

A held message is **never** force-delivered. Past a threshold it is *reported*
stuck and keeps waiting. Typing over a human is the expensive failure; latency
is the cheap one.

The human-key channel is separate **in code, not by convention**, and asks the
opposite question — *is there a dialog for this keypress to answer?* It takes a
token from a closed whitelist and has no parameter that can carry text, so it
is structurally incapable of dispatching work.

## Stop

A send **queues**. That is right for an instruction and wrong for a ruling
against work already in flight: the message waits for the pane to come free,
which is to say it is read after the thing it was meant to stop has finished.

So a stop is not a higher-priority message. `stem-stop` presses `esc` — the
interrupt a human presses — over the human-key channel above, and it stops
**work**: it never touches a session's files or its git state, and it rolls
nothing back.

**Its scope is a SESSION's turn. A subagent cannot be stopped, and that is
unavailable rather than unimplemented.** A subagent has no pane, and panes are
stem's entire surface, so the only interrupt within reach is the pane of the
session that spawned it — which stops that session's own turn too. That is a
stop-everything primitive wearing a smaller name, and shipping it as the other
thing would be worse than shipping nothing. It follows that **a manager which
dispatches a long subagent has committed to it**, which is an argument for
smaller and more frequent delegation rather than a note about a missing flag.

**The dialog refusal belongs to `stem-stop` and not to the gate**, which is the
sort of thing worth stating because the opposite is so easy to assume. Measured
against `fixtures/panes/dialog-*.txt`: `key_gate(rows, "esc")` answers `press`
on a dialog pane — correctly, because a human looking at a permission prompt may
cancel it. Automation may not: `esc` into a dialog *answers* the dialog. So
"never bypass `key_gate`" is necessary and **not sufficient** here, and
`stem-stop` refuses on `dialog` itself, before it asks the gate anything. There
is no `--force`.
