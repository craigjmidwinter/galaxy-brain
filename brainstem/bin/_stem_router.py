"""_stem_router — the bus-conversation router's decision layer. PURE.

The third leg after the deterministic filter and the ask inbox. A cheap model
reads what the filter could not decide, tags urgency, and drafts a digest so
the Director wakes less often. Everything in this file is pure: the model call
lives in `stem-router`, so every rule below is testable without spending a
token.

THE VOCABULARY MAKES CLOSING AN ASK IMPOSSIBLE, which is the point rather than
a precaution. There are exactly three verdicts and none of them means resolved,
handled, or not-blocking:

    noise           counted, never shown
    informational   batched into a digest
    escalate        reaches the Director

There is no fourth. A router that could say "this is handled" would be a router
that could lose an ask, and asks move only through `stem-ask`. This module
imports nothing that can write one.

THE MODEL CAN RAISE A VERDICT AND CAN NEVER LOWER ONE. Rules compute a floor
first; the model's answer is merged with `max` over RANK. So the worst a wrong
model answer can do is cost a wakeup, and no model output — no prompt
injection, no hallucination, no malformed reply — can suppress something the
rules already decided matters. That asymmetry is the whole safety argument and
it is enforced in `merge`, not in a prompt.

THE MEASURED ASYMMETRY, which is why the bias is what it is: a missed
`needs_me` costs the operator one of about two a day, and a false escalation costs one
wakeup out of about twelve. Those are not the same mistake. Every ambiguity
here resolves toward escalate: an unparseable reply, an unknown state, an
event the rules have never seen, prose that merely looks like an ask.

WHAT THE SHADOW REPLAY MEASURED, 2026-08-18, and it is not what the design
expected. Held the ask-shaped rule out and asked Haiku to find those cases by
reading, which is the only question whose answer is not 1.0 by construction:

    27 ask-shaped events the model had to find alone
     9 it escalated              -> RECALL 0.333
    15 it called `informational`
     3 it called `noise` outright

Eighteen misses, on prose containing the literal words "Waiting on the operator",
"decision needed", "your call" and "needs your hands". This is a measurement of
the model at this task and it is a failing grade — a 1-in-3 judge is not a
judge. Against the measured base rate of ~2 `needs_me` a day, giving this
escalation authority would lose better than one real ask a day.

AND THE PRECISION SIDE IS NO BETTER. The same run over the whole 652-event
residual, verdict distribution against what the rules alone produce:

                    noise   informational   escalate
    rules only        444              64        144
    rules + Haiku      97             361        194

Of the 444 events the rules left alone, the model promoted 297 to
`informational` and 50 to `escalate`, leaving 97 quiet. Nine of those 50 were
the real ask-shaped cases, so 41 were not — the model's own additions run about
one in five. It simultaneously misses two thirds of what matters and promotes
two thirds of what does not, which is the worst of both directions rather than
a tuning question: a judge biased toward escalation would at least have caught
the 27.

SO THE RULES DO THE ESCALATING AND THE MODEL DOES NOT. That was already the
design; the number says it is load-bearing rather than belt-and-braces. Shipped
recall is 1.0 because `rule_verdict` decides ask-shaped before any model runs
and `merge` forbids lowering it — not because the model is good. Nobody should
read the shipped 1.0 as evidence about the model, and this paragraph exists so
that nobody does.

WHAT IS LEFT FOR IT, HONESTLY. Batching and the digest — and `digest()` below
does that deterministically, for free, with no token and no failure mode. On
this evidence the model earns no part of the escalation path, and the part it
could still earn is the part that does not need it. That finding belongs to
whoever decides whether this ships; the code is built, measured and NOT wired
to anything.

THE FILTER RUNS FIRST, AND THIS ENFORCES IT. `route()` refuses an event the
deterministic filter would have suppressed, so the router can never be handed
the churn it exists downstream of — and can never be quietly promoted into a
replacement for it.
"""
import re

import _stem as C
import _stem_envelope as E

# Characters a lane's mail must not carry to the Conductor's screen: C0/C1
# controls (ESC included), zero-width, bidi overrides and isolates, and the
# line/paragraph separators. The same set as stemd's _CLAIM_INVISIBLE.
_MAIL_INVISIBLE = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e"
                             "\u2060-\u2064\u2066-\u2069\ufeff]")
NOISE, INFO, ESCALATE = "noise", "informational", "escalate"
VERDICTS = (NOISE, INFO, ESCALATE)
RANK = {NOISE: 0, INFO: 1, ESCALATE: 2}

# States that escalate on their own evidence, with no model involved. Two
# families: something stopped and only a human can restart it, and something
# the Director itself asked for did not happen.
FLOOR_STATES = frozenset((
    # a session stopped in a way no hook can report. `stalled` is NOT here —
    # it is decided by age in rule_verdict, for the reason written there.
    "dead", "never-started",
    # it is asking, and only the operator can answer
    "needs_me", "ask-opened",
    # the Director's own dispatch failed
    "send-lost", "send-refused", "send-stuck", "send-unsubmitted", "press-refused",
    # a text to the operator was given up half-delivered (stem-notify, a reviewer's F2 on
    # b684590): the Conductor owes them the ask in chat
    "sms-abandoned",
    # the Conductor's board has not published for hours (stem-board-feed): it
    # sat stale 8.5 days in October with every snapshot refused and nobody told
    "board-feed-refused",
    # a stop was refused. Same family as `send-refused` and for a sharper
    # reason: the caller believed work in flight was being halted and it was
    # not, so whatever the stop was for is still running.
    "stop-refused",
    # the fabric could not place or finish work
    "job-failed", "job-refused", "job-unassigned", "session-refused",
    "session-unassigned", "federation-reset",
    # the ground moved under everything
    "bus-rewritten", "ask-audit-fail",
    # the sweep re-checked an open ask or pin and the condition it quotes is
    # measurably gone, or it has been rotting for a day. A DECISION THE
    # DIRECTOR OWES, which is exactly why these escalate rather than joining
    # the digest's counted remainder: the sweep flags and never resolves, so a
    # flag folded into "(noise) 3 events" is a flag nobody acts on, and the ask
    # goes on sitting there — the failure this whole feature exists to end.
    C.GROOM_ASK_STALE, C.GROOM_ASK_AGING, C.GROOM_PIN_STALE,
    # the groomer's memory was unreadable and is gone (a security reviewer's C1 on 9bdbb64):
    # session sightings are lost, so a gone session can hide behind it. Said
    # once per pass that finds it so; the Director owes a look at the file.
    C.GROOM_MEMORY_LOST,
    # the operator clicked an option. It escalated already, as `unknown-state`, which
    # is the right answer arrived at by accident — a ruling is the one thing on
    # this bus they have actually said, and it deserves to be here by name.
    C.BOARD_ANSWER_STATE,
    # mail to the Conductor from a lane on another machine (stem-send on a
    # runner): a plain send, so a decision or a reply it owes a look at.
    C.MAIL_STATE,
    # a lane's rotation was abandoned three times in a row (stemd's per-lane
    # rotation, envelope spec Part 2): its context is still large and nothing
    # will fix that by itself. The other lane-rotate-* lines are quiet.
    "lane-rotate-stuck",
))

# States that are real news but not a decision anybody owes. The digest's job.
INFO_STATES = frozenset((
    "open", "clear", "keyboard", "upload", "recovered",
    "runner-online", "runner-offline", "peer-admitted",
    "job-queued", "job-claimed", "job-running", "job-done", "job-cancelled",
    "session-requested", "session-started", "session-ended",
    # THE INBOX CLOSING, added 2026-08-25 after measuring what actually drives
    # this router's false escalations. `ask-opened` is a FLOOR state and must
    # stay one; an ask being ACKNOWLEDGED or RESOLVED is the opposite event and
    # was escalating only because nobody had classified it — 46 of them in one
    # 2441-event replay, each putting "an ask closed" in front of the Director
    # as though it were a decision owed.
    #
    # Recall is unharmed by construction: `ask_shaped` runs BEFORE this set in
    # rule_verdict, so a resolution whose prose still reads as a question keeps
    # escalating on the prose. What drops to informational is a close with
    # nothing left to ask.
    "ask-acked", "ask-resolved",
    # A turn was interrupted. Real news — it is the most consequential thing
    # anything in this fleet can do to a session — but not a decision anybody
    # owes: whoever pressed it had already decided. It carries `actor` when
    # anything could say who.
    "stopped",
    # The Conductor's rotation (fix A, 2026-11-11): stemd asking it to write
    # its brief, and the /clear that followed. Its own bookkeeping, under its
    # own name. A rotation that failed or was abandoned is NOT here: it
    # escalates, so the next digest says the context is still large.
    "rotate-asked", "rotate-cleared",
    # Which transcript the Conductor is in, named by stemd once per change
    # (a maintainer's ask 20261112-d40c7a): a record for reviewers, not news.
    "conductor-transcript",
    # the operator snoozed an ask on Overview (CONTRACT-ask-snooze.md): their action,
    # recorded; the ask is still open and comes back on its own.
    "ask-snoozed",
))


def prose_of(ev):
    """Where a session's own words live. `last_msg` first because that is the
    turn's closing prose; `msg` is often the hook's boilerplate."""
    return ((ev.get("last_msg") or "") + " " + (ev.get("msg") or "")).strip()


def stall_verdict(ev):
    """(verdict, why) for a `stalled` event, decided by how long the silence has
    lasted. None for anything else.

    WHY THIS ONE STATE IS NOT A FLAT FLOOR. `stalled` sat in FLOOR_STATES and
    escalated on sight, so a silence of eleven seconds and a silence of forty
    minutes reached the Director as the same claim. Measured across the whole
    bus on 2026-08-27: of 205 `stalled` events, 117 were retracted by their own
    `recovered` — 57% false, and the reader had begun discounting the signal,
    which is worse than no signal because it costs attention and buys nothing.

    A DETECTOR THAT CANNOT BE WRONG QUIETLY IS THE POINT. The reading still
    reaches the bus at ten seconds; what changes is that it is INFORMATIONAL
    there, and becomes a decision owed once the silence has outlived the window
    almost every false one lives in. See `_stem.STALL_ESCALATE` for the numbers
    and for why no value of it is clean.

    A MISSING `quiet_for` ESCALATES. It means the event came from a detector
    that has no byte clock — `stem-sweep` decides a stall by capturing a pane
    three times — or from before this field existed, which is every one of the
    205 already on this bus. Absent is not small; reading it as small would
    silently downgrade the entire back catalogue and the other detector with
    it."""
    if ev.get("state") != "stalled":
        return None
    if C.quiet_info(ev):
        # E-3: this host's stuck rule owns the pane now (C.QUIET_SUPERSEDED)
        return INFO, "stalled:superseded by session-state on its host"
    q = ev.get("quiet_for")
    if not isinstance(q, (int, float)):
        return ESCALATE, "stalled:no quiet_for — cannot weigh it, so it escalates"
    if q >= C.STALL_ESCALATE:
        return ESCALATE, "stalled:%gs — past %gs" % (q, C.STALL_ESCALATE)
    return INFO, "stalled:%gs — under %gs, a reading not a decision" % (
        q, C.STALL_ESCALATE)


def names_session(text, session):
    """True when `session` appears in `text` as a whole name (not inside a longer one)."""
    if not session or not text:
        return False
    return re.search(r"(?<![A-Za-z0-9._-])%s(?![A-Za-z0-9_-])" % re.escape(session), text, re.I) is not None


def envelope_verdict(ev, reader=None):
    """(verdict, why) for an envelope line (_stem_envelope.envelope_of), None for anything else.

    The envelope spec's tiers, in its words: ESCALATE for an envelope with a non-empty
    `blocked` or `ask_ids`, a FAIL or HOLD verdict, or a handoff whose `next` names the
    reader's session; INFORMATIONAL for the PASS verdicts and status and relay envelopes;
    NOISE for an ack, counted. One more escalation, the module's standing bias: an envelope
    whose fields read as an ask (C.ask_shaped) escalates whatever its kind, so no kind can
    carry a question past the reader."""
    env = E.envelope_of(ev)
    if env is None:
        return None
    word, _scope = E.verdict_word(env)
    if env.get("blocked") or env.get("ask_ids"):
        return ESCALATE, "envelope:blocked-or-asks"
    if word in ("FAIL", "HOLD"):
        return ESCALATE, "envelope:%s" % word
    if env["kind"] == "handoff" and names_session(env.get("next"), reader):
        return ESCALATE, "envelope:handoff-to-reader"
    if env["kind"] == "handoff":
        # A handoff to someone else is in no tier the spec lists; the stricter reading files it
        # where nothing can be lost: its own line, never grouped.
        return ESCALATE, "envelope:handoff"
    hit = C.ask_shaped(" ".join(env.get(k) or "" for k in ("re", "doing", "next")))
    if hit:
        return ESCALATE, "envelope:ask-shaped:%r" % hit
    if env["kind"] == "ack":
        return NOISE, "envelope:ack"
    return INFO, "envelope:%s" % env["kind"]


def rule_verdict(ev, asks=None, reader=None):
    """(verdict, why) from evidence alone — no model, no ambiguity.

    This is a FLOOR, not an answer. The model may raise any of these and may
    lower none of them. `asks` is the reader's own fold_asks result, when it
    has one: a groom finding about an ask that fold has resolved is moot.
    `reader` is the reading session's name, which only an envelope's handoff
    rule consults (envelope_verdict)."""
    if C.never_skip_own(ev):
        # WHO MAY WRITE, UNDER THE CONDUCTOR'S OWN NAME: it woke the reader, so it gets a line of its
        # own, never a place in a count (peer-admitted is information under any other name). FIRST, because
        # the writer controls every other field and could otherwise pick one that a quieter rule takes.
        return ESCALATE, "who-may-write:%s" % ev.get("state")
    envv = envelope_verdict(ev, reader)
    if envv is not None:
        return envv
    state = ev.get("state")
    moot = C.moot_groom(ev, asks)
    if moot:
        return NOISE, "moot:ask %s is resolved" % moot
    stall = stall_verdict(ev)
    if stall is not None:
        return stall
    # A SWEEP FINDING ABOUT A SNOOZED PROJECT is informational: it is still on
    # the bus, and the wake brings it back. Only the sweep's own groom findings
    # carry the marker (`snoozed`), and never for a safety item (_stem_project.
    # is_safety); every other floor state escalates whatever project it is in.
    if state in C.GROOM_STATES and ev.get("snoozed"):
        return INFO, "snoozed:%s" % ev["snoozed"]
    if state in FLOOR_STATES:
        return ESCALATE, "state:%s" % state
    hit = C.ask_shaped(prose_of(ev))
    if hit:
        # ASK-SHAPED IS `escalate` BY CONSTRUCTION, whatever a model thinks of
        # it. The manual's own notification-worthy patterns decide this, and no
        # cheaper judge gets a vote on whether a question is a question.
        return ESCALATE, "ask-shaped:%r" % hit
    quiet = C.quiet_info(ev)
    if quiet:
        # QUIET INFORMATION (fix B, 2026-11-11): the same table stemd's nudge
        # gate uses, so "should this wake the Director" and "how does the
        # digest file it" stay one answer. These were reaching the digest as
        # unknown-state escalations (artifact-published, daemon-start,
        # pipe-restored, job cancels) or as job lines.
        return INFO, "quiet:%s" % quiet
    if state in INFO_STATES:
        return INFO, "state:%s" % state
    if state in ("done", "working", "idle"):
        # A fleet turn ticking. THIS is the population the model exists for:
        # done-clean is noise, needs-fix and blocked-on-human are not, and the
        # difference is only in the prose.
        #
        # `working` and `idle` joined `done` here on 2026-08-25 for the same
        # reason and with the same evidence. They are the other two lifecycle
        # ticks, they reach this function only when the filter kept them — which
        # it does exactly when they carry prose — and until now they fell
        # through to the unknown-state branch and ESCALATED. That was 47 of the
        # 99 false escalations in a 2441-event replay: a turn starting, put in
        # front of the Director as a decision owed, because the rule set knew
        # about one third of a lifecycle it was written for.
        #
        # Same recall argument as the inbox states above: `ask_shaped` has
        # already run, so a tick whose prose asks something still escalates on
        # the prose. What lands here is a tick with words but no question.
        return NOISE, "undecided:%s" % state
    # An event kind nobody has classified. Fails toward the human, exactly as
    # the deterministic filter does one layer down.
    return ESCALATE, "unknown-state:%s" % state


def merge(rule, model):
    """The model may RAISE and may never LOWER. One line, and the whole safety
    argument rests on it.

    An unrecognised model verdict is not a lowering and not an error — it is an
    ambiguity, and ambiguity escalates.

    "NOT AN ERROR" HAD ONE EXCEPTION AND IT WAS UNHASHABLE. `model not in RANK`
    raises TypeError for a list or a dict, so a caller handing this a parsed
    JSON fragment instead of a string crashed the one component that decides
    whether the reader hears about an event at all. A crash there is strictly
    worse than an escalation: it takes the whole routing pass down rather than
    surfacing one uncertain line. Found 2026-08-25 by a fixture written for the
    missing escalate-on-garbage assertion, which handed it `[]` on the way
    past."""
    try:
        known = model in RANK
    except TypeError:              # unhashable is as unrecognised as it gets
        known = False
    if not known:
        return ESCALATE
    return rule if RANK[rule] >= RANK[model] else model


def route(ev, model_verdict=None):
    """(verdict, why) for one event.

    Raises if handed something the deterministic filter would suppress: the
    filter runs FIRST, always, and a router quietly re-deciding filtered churn
    would be a second classifier for one fact."""
    suppressed = C.event_noise(ev)
    if suppressed is not None:
        raise ValueError("the filter suppressed this as %r — the router never "
                         "sees filtered events" % suppressed)
    rule, why = rule_verdict(ev)
    if model_verdict is None:
        return rule, why
    final = merge(rule, model_verdict)
    if final != rule:
        return final, "%s + model:%s" % (why, model_verdict)
    return final, why


def undecided(events):
    """The events worth spending a model on: the ones rules leave at `noise`.

    Everything already escalating is decided and must never be re-asked — that
    would be handing the model a veto it is not allowed to have."""
    return [e for e in events if rule_verdict(e)[0] == NOISE]


_LINE = re.compile(r"^\s*(\d+)\s*[:.)]\s*(noise|informational|escalate)\b",
                   re.I | re.M)


def parse_reply(text, count):
    """`{index: verdict}` from a model reply. Anything unreadable escalates.

    Deliberately forgiving about FORM and unforgiving about MEANING: a reply
    that numbers its lines oddly still parses, and a reply that says anything
    other than the three verdicts does not get a vote. Every index the model
    failed to answer for is absent from the result, and the caller treats
    absence as escalate."""
    out = {}
    for m in _LINE.finditer(text or ""):
        i = int(m.group(1))
        if 1 <= i <= count:
            out[i - 1] = m.group(2).lower()
    return out


FYI_WIDTH = 400   # an FYI's words are its whole content; --pretty has the rest
ENV_FIELD_MIN = 8  # an envelope field is never shortened below this many characters of its value


def _verdict_shown(env):
    """`PASS-WITH-NITS(public)`: the verdict with its scope, without the space."""
    word, scope = E.verdict_word(env)
    return word + ("(%s)" % scope if scope else "")


def envelope_body(env, width=76, origin=None):
    """An escalated envelope's text after the session and kind columns, at most `width`.

    THE ORDER IS THE SPEC'S: the verdict, `re`, then `blocked`, `next` and `ev` (the evidence
    path, without its hash), with `asks` (the ask ids) after `blocked`, where an envelope that
    escalates only for its ask ids still says why. Too long: the fields are shortened from the
    last one back (the evidence path keeps its tail, `…/REPORT.md`; the rest keep their head),
    none below ENV_FIELD_MIN characters; only when every field is at that floor and it still
    does not fit is the last field dropped, and the rest are tried again at full length. A
    field is never merged into another and the verdict is never shortened."""
    parts = []
    if env.get("verdict"):
        parts.append(["", _verdict_shown(env), None])            # never shortened
    parts.append(["re ", env["re"], False])
    for label, key in (("blocked: ", "blocked"), ("asks: ", "ask_ids"), ("next: ", "next")):
        if env.get(key):
            parts.append([label, env[key], False])
    if env.get("evidence"):
        # FROM ANOTHER MACHINE the path cannot be read here, so the label says so: `ev@ORIGIN(unverified): `.
        label = ("ev@%s(unverified): " % _MAIL_INVISIBLE.sub("", str(origin))[:24]) if origin else "ev: "
        parts.append([label, env["evidence"].rsplit(" sha256:", 1)[0], True])

    def joined(ps):
        return "  ".join(lab + val for lab, val, _l in ps)
    for n in range(len(parts), 0, -1):
        cur = [list(p) for p in parts[:n]]
        for i in range(n - 1, -1, -1):
            over = len(joined(cur)) - width
            if over <= 0:
                break
            lab, val, left = cur[i]
            if left is None or len(val) <= ENV_FIELD_MIN:
                continue
            keep = max(ENV_FIELD_MIN - 1, len(val) - over - 1)
            cur[i][1] = ("…" + val[-keep:]) if left else (val[:keep] + "…")
        if len(joined(cur)) <= width:
            return joined(cur)
    text = joined(parts[:1])
    return text[:width] + "…" if len(text) > width else text


def envelope_item(env):
    """One envelope in its sender's group line: `PASS re ux-z`, or the kind (`status`)."""
    if env["kind"] == "verdict":
        return "%s re %s" % (_verdict_shown(env), env["re"])
    return env["kind"]


def digest(decided, width=76, reader=None):
    """The unread residual as a few lines a human reads in one glance.

    SHIPPED, AND DETERMINISTIC. The ratified architecture named a Haiku router
    here; the shadow replay measured that model missing two thirds of real asks
    while promoting two thirds of routine ones, so this does the job with no
    model, no token and no failure mode. See the measurement at the top of this
    module — the amendment is recorded rather than the design quietly ignored.

    ESCALATIONS ARE NEVER COLLAPSED. Each gets its own line with its own words,
    because "orchard 3× done" in place of three separate decisions is exactly
    the ledger bug this project already fixed once: a count where an ask should
    be. Only the informational tier groups, because that is what a digest is
    for, and noise is a number.
    """
    esc, fyi, info, noise = [], [], {}, 0
    env_esc, env_info, env_acks = [], {}, 0
    for ev, verdict, _why in decided:
        env = E.envelope_of(ev)
        if env is not None and reader and env["from"] == reader and not ev.get("origin"):
            continue              # the reader's OWN envelope: it knows what it sent
        if env is not None:
            # AN ENVELOPE renders in the envelope spec's three tiers (envelope_line, the group
            # line, the ack count), after everything else. An event without one never comes
            # here, so the lines below are byte-for-byte what they were before envelopes.
            if verdict == ESCALATE:
                env_esc.append((env, ev.get("origin")))
            elif verdict == INFO:
                env_info.setdefault(env["from"] + ("@%s" % _MAIL_INVISIBLE.sub("", str(ev["origin"]))
                                                   if ev.get("origin") else ""), []).append(env)
            else:
                env_acks += 1
            continue
        if verdict == ESCALATE:
            esc.append(ev)
        elif verdict == INFO and ev.get("state") == C.FYI_STATE:
            fyi.append(ev)        # FYI mail: its words ARE the news, so a line each
        elif verdict == INFO:
            info.setdefault(ev.get("session") or "?", []).append(ev)
        else:
            noise += 1
    out = []
    for ev in esc:
        text = prose_of(ev).replace("\n", " ").strip()
        who = ev.get("session") or "?"
        if ev.get("state") == C.MAIL_STATE:
            # MAIL: the lane's own words, and who sent it from where. The name
            # is shown only when the RUNNER's stemd attributed it by socket
            # peer, exactly as for FYI mail; never a claimed name.
            # UNTRUSTED DATA, like FYI mail (the Conductor's rule, 2026-11-21):
            # shown inert, as a quoted string with control, bidi and zero-width
            # characters removed, so no terminal escape, reordering or hidden
            # text in a lane's words reaches the Conductor's screen as anything
            # but characters. Nothing here acts on the text.
            text = '"%s"' % _MAIL_INVISIBLE.sub(" ", ev.get("last_msg") or "").strip()
            if "env" in ev and ev.get("origin"):
                # AN ENVELOPE FROM ANOTHER MACHINE whose fields did not cross (the federation
                # allow-list carries none): said as such, in fixed words, never guessed at.
                text = "(an envelope; its fields stay on %s: read it there)" % _MAIL_INVISIBLE.sub(
                    "", str(ev["origin"]))[:24]
            who = ev.get("session") if ev.get("sender_how") == "peer" else ""
            who = _MAIL_INVISIBLE.sub("", who or "")
            who = (who or "(unattributed)") + ("@%s" % ev["origin"] if ev.get("origin") else "")
        out.append("! %-16s %-14s %s"
                   % (who[:24] if ev.get("state") == C.MAIL_STATE else who[:16],
                      ev.get("state") or "?",
                      (text[:width] + "…") if len(text) > width else text))
    for env, origin in env_esc:
        who = env["from"] + ("@%s" % _MAIL_INVISIBLE.sub("", str(origin)) if origin else "")
        out.append("! %-16s %-14s %s" % (who[:24] if origin else who[:16], env["kind"],
                                         envelope_body(env, width, origin)))
    for ev in fyi:
        text = (ev.get("last_msg") or "").replace("\n", " ").strip()
        # The sender is named only when stemd attributed it by socket peer;
        # anything else is shown as unattributed, never as a claimed name.
        who = ev.get("session") if ev.get("sender_how") == "peer" else ""
        out.append("  %-16s %-14s %s"
                   % ((who or "(unattributed)")[:16], "fyi",
                      (text[:FYI_WIDTH] + "…") if len(text) > FYI_WIDTH else text))
    for session, evs in sorted(info.items()):
        states = sorted({e.get("state") for e in evs})
        out.append("  %-16s %-14s %s"
                   % (session[:16], "%d event%s" % (len(evs),
                                                    "" if len(evs) == 1 else "s"),
                      ", ".join(states)))
    for sender, envs in sorted(env_info.items()):
        items = "; ".join(envelope_item(e) for e in envs)
        out.append("  %-16s %-14s %s"
                   % (sender[:16], "%d envelope%s" % (len(envs), "" if len(envs) == 1 else "s"),
                      (items[:width] + "…") if len(items) > width else items))
    if env_acks:
        out.append("  %-16s %d ack%s" % ("(noise)", env_acks, "" if env_acks == 1 else "s"))
    if noise:
        # STATED, NEVER SILENT. A digest that hides its own remainder is
        # indistinguishable from a quiet fleet.
        out.append("  %-16s %d turn%s ended clean" % ("(noise)", noise,
                                                      "" if noise == 1 else "s"))
    return out


def score(decided, truth):
    """Precision and recall of ESCALATION against a known ground truth.

    RECALL IS THE ONE THAT MUST BE 1.0. Precision below 1.0 costs wakeups;
    recall below 1.0 costs the thing the operator built this system to stop losing,
    and no precision number buys that back."""
    esc = {i for i, (_e, v, _w) in enumerate(decided) if v == ESCALATE}
    hit = esc & truth
    return {"escalated": len(esc), "truth": len(truth), "hit": len(hit),
            "missed": sorted(truth - esc),
            "precision": (len(hit) / len(esc)) if esc else 1.0,
            "recall": (len(hit) / len(truth)) if truth else 1.0}
