"""Read federation (PLAN D-12): the mirror that makes a remote runner's bus visible here.

Each machine appends only to its OWN `events.jsonl`. Nothing writes to a peer's bus, ever.
The conductor becomes able to see a runner's events by *pulling* them and appending a stamped
copy to its own bus — one direction, one writer per file, no broker (PROPOSALS §3).

THE FOUR PROPERTIES THIS FILE EXISTS TO HOLD
--------------------------------------------
1. **A mirrored line is verbatim plus exactly two keys.** `origin` (the peer's name) and
   `origin_offset` (the byte offset of that line's first byte in the origin's file). Nothing
   else changes — not `ts`, not `source` — except that only allow-listed keys cross
   (`foreign_line`, below): ids, states, enums, times, counts and names; `last_msg` arrives
   empty and `msg` empty outside this package's own templates. **Identity is the pair
   `(origin, origin_offset)`**, and local byte offset is not identity: the same event lands at
   a different offset here than it had there.

2. **Loop prevention is by construction, not by a filter.** `mirrored_line()` REFUSES to
   stamp a line that already carries `origin`. There is no "skip if looping" branch bolted on
   at the end of the mirror that a future refactor can reorder past; the only function that
   can build a mirrored line cannot build one from a mirrored line. Feed this module its own
   output and it produces nothing.

3. **Dedup is an integer comparison, not a set.** The cursor record carries
   `last_mirrored_offset`; a line is refused unless its `origin_offset` is *strictly greater*.
   Because a bus is append-only, origin offsets are monotone, so exactly-once costs one
   compare — no in-memory set to bound, and **no tail-scan of the local bus on startup**. That
   is what makes a restart cheap, and cheap is what makes it get done.
   `bus.write_cursor(path, offset, extra)` exists for this: the fetch offset,
   `last_mirrored_offset` and `origin_size` land in **one atomic record**, because two separate
   writes with a crash between them would invent a shrink that never happened.

4. **A shrunken origin STOPS this origin's mirror and says so on the bus.** This is the sharp
   edge, and it is why CONTRACT §16.3 exists. `bus.read_from()` silently resets to 0 when the
   file has shrunk below the cursor — correct for a local UI reader recovering from a rotated
   file, and catastrophic here: a rotated source re-presents byte offsets that were already
   mirrored under *different content*, property 3 would then refuse **every** post-rotation
   line, and the whole of the origin's future would vanish in silence. So the cursor record
   carries the origin's size at cursor time, an observed shrink emits `federation-reset`
   naming the origin, and mirroring of that origin **stops**. There is deliberately **no
   automatic recovery**: after a rotation the identity `(origin, origin_offset)` collides with
   pre-rotation lines, so re-mirroring from 0 would duplicate events under identities that
   already mean something else, and skipping ahead would drop events. Neither is a machine's
   call. A human reads the event and decides.

WHAT THIS FILE TRUSTS THE FAR END FOR, STATED PLAINLY — AND WHERE IT REFUSES TO
-------------------------------------------------------------------------------
`transport.fetch_bytes_since()` returns a `BusBytes`: the batch as **raw bytes**, the offset
the far end says those bytes start at, and — the key field — **whether the far end said it at
all**. `X-Fabric-Bus-Offset` is a MUST for `/api/bus` (CONTRACT §16.3) because it is the only
signal by which a far-end shrink is visible from here: a server stating an offset **below** the
one we asked for has reset past EOF, i.e. its file shrank.

So this module **fails closed** (CONTRACT §16.9): a batch whose offset was not stated raises
`PeerNotReplicable` and **nothing is mirrored**. `fetch_since`'s `(text, new_offset)` could not
express the difference between "the server confirmed my offset" and "the server sent no
header", and against a silent server that gap is not cosmetic — a truncation upstream would be
undetectable, and the mirror would stamp *replayed* content with *fresh* offsets, which is
exactly the silent loss §16.3 exists to prevent. A peer that will not say where its bytes start
cannot be replicated safely, and declining is the honest outcome. It is a loud, named refusal
rather than a quiet "0 mirrored" precisely because a quiet one is indistinguishable from an
idle poll, forever.

Bytes, not text, for the same reason `bus.read_from` was corrected to trim and count in raw
bytes on 2026-08-17: `errors="replace"` turns one invalid byte into a three-byte U+FFFD, so a
cursor built from a re-encoded length drifts past the bytes really consumed — and past EOF,
which trips `read_from`'s reset and replays the whole bus forever. Every offset in this module
is a count of bytes actually received.

`Unreachable` IS NOT AN ERROR HERE. The laptop sleeps and roams by design and the first proof
requires the lid closed mid-run (PLAN T6.4). An unreachable peer means we learned nothing:
no cursor movement, no bus event, no state change at all — poll, back off, carry on. Emitting
anything fault-shaped for an absence would train the operator to ignore the one event in this module
that matters.

WHO RUNS THIS, AND ON WHICH MACHINE (CONTRACT §16.28)
------------------------------------------------------
Until 2026-08-17 the answer was **nobody**: `mirror_once`/`mirror_loop` were complete, tested
and called from nothing outside the test suite, so no conductor mirrored any runner and a
remote job's events never arrived. `mirror_plan`/`start_mirror` at the bottom of this file are
that missing caller, and `bin/gbd` starts it.

The gate is the convention `preflight.check_conductor` already reads: **a machine with no
`state_home()/conductor.json` IS the conductor, and only a conductor mirrors.** It mirrors
every machine in the `runners` inventory except itself — excluded by *fingerprint*, never by
name, because a name is typed by a human twice and a collision would have the conductor
mirroring its own bus into itself under a second identity. A runner mirrors nothing: it
already tails the conductor by cursor for dispatch, and mirroring back would put the same
lines on two buses.

THE SEAM THIS FILE DOES NOT CROSS (PROPOSALS §3.3)
--------------------------------------------------
A **mirror** is verbatim and origin-stamped. A **relay** — a new *local* event that merely
*cites* an original's identity — is what the conductor will need when sessions become
requesters and a result must travel toward a requester on a third machine. It collides with
property 2 head-on and it is **not built here, not half-built here, and not stubbed here**:
OPEN-QUESTIONS #4 and #5 gate it. There is no `relay()` in this module and no parameter that
would become one. Whoever un-gates OQ5 writes it then, with the decision in hand.

Scope, deliberately: **every parseable un-mirrored line of the origin's bus is mirrored**, not
only the fabric vocabulary. A mirror reproduces what the peer recorded; deciding that some of
a peer's events are not worth carrying is a *policy*, and policy belongs to the consumer
(`events.is_fabric_event` is the consumer's cheap filter). Fleet rows come from a tmux survey
rather than from the bus, so a mirrored line cannot manufacture a phantom session row.
"""
from __future__ import annotations

import os
import re
import threading
import time

from . import ensure_federation_dir, federation_dir
from . import addresses as addresses_mod
from . import bus
from . import events
from . import labels as labels_mod
from . import transport

#: `source` on the events this module appends. The subject of a `federation-reset` is the
#: runner; the actor is the conductor, because the conductor is the machine that stopped
#: mirroring (docs/EVENTS.md §7).
SOURCE = "conductor"

#: Cursor record keys. They ride in the SAME atomic record as `offset` — see property 3.
CURSOR_LAST_MIRRORED = "last_mirrored_offset"
CURSOR_ORIGIN_SIZE = "origin_size"
CURSOR_MIRRORING = "mirroring"
CURSOR_REASON = "reason"
CURSOR_OBSERVED_SIZE = "observed_size"
#: The origin's generation as of this cursor. `""` means "this peer has never stated one",
#: which is what every peer older than the field looks like — not an error, and not a change.
CURSOR_ORIGIN_GENERATION = "origin_generation"
CURSOR_OBSERVED_GENERATION = "observed_generation"

MIRRORING_STOPPED = "stopped"

#: The reasons a mirror stops itself. Constants because each appears in the bus event, in the
#: cursor record, and in the exception, and those three must agree.
RESET_REASON = "origin bus shrank"

#: The origin's bus file was REPLACED — a different generation, whatever the sizes say. This
#: is the case the size comparison provably cannot see: a bus deleted, recreated and regrown
#: past its old size between two polls shrinks nothing, so `observed < prior_size` is false,
#: the far end states an offset at or above ours, and every new line then loses to
#: `origin_offset <= last` and is skipped as an already-mirrored duplicate. The origin's whole
#: future disappears with nothing on the bus saying so. Same STOP semantics as a shrink and
#: for the same reason: after a rotation `(origin, origin_offset)` collides with lines already
#: mirrored under different content, so neither re-mirroring from 0 nor skipping ahead is a
#: machine's call.
ROTATION_REASON = "origin bus was replaced (generation changed)"

#: The one reason a mirror refuses to start on a peer at all (CONTRACT §16.9). A constant
#: because it appears in the exception and in `mirror_loop`'s summary, and those must agree.
NOT_REPLICABLE_REASON = "peer did not state %s" % (transport.OFFSET_HEADER,)

#: A peer name becomes a filename (`federation/<peer>.cursor`) and a bus `session`
#: (`runner/<peer>`), so it is validated before either use. `../` in a peer name would be a
#: path traversal out of the state directory, which is a good reason not to be permissive.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

#: An unreachable or refusing peer is retried with a growing delay, capped. Five minutes
#: rather than an hour because a closed lid opens without warning and a mirror that is asleep
#: when it reopens looks exactly like a mirror that is broken.
BACKOFF_MAX_S = 300.0

#: How often the conductor's mirror thread polls each peer. Five seconds is the same order as
#: the runner's own tail: the mirror is what makes a remote job's result visible at all
#: (CONTRACT §16.28), so a slower poll is felt directly as "the job finished and nothing said
#: so". `BACKOFF_MAX_S` is what keeps a sleeping laptop from costing anything.
POLL_INTERVAL_S = 5.0

#: Label keys an address is read out of, in order. The `runners` inventory is
#: `<fingerprint> <name> <k=v,k=v>` and carries no address column (D-20), so the conductor
#: learns where a runner *is* from the same line that says what it is — see `inventory_peers`.
ADDRESS_LABELS = ("url", "host", "addr", "address")
PORT_LABEL = "port"

#: The conditions `mirror_pass` reports to an operator, on the pass they BEGIN and not on
#: every poll. `unreachable` is deliberately absent: an absence is not a condition
#: (see the module docstring), and a line per closed lid is how a log stops being read.
CONDITION_RESET = "reset"                    # the origin shrank; this origin has stopped
CONDITION_NOT_REPLICABLE = "not_replicable"  # WE refuse THEM: no X-Fabric-Bus-Offset (§16.9)
CONDITION_REFUSING = "refusing"              # THEY refuse US, ONCE so far: still retrying
CONDITION_REFUSED = "refused"                # THEY refuse US and keep doing it: needs a human
CONDITION_ERROR = "error"                    # any other transport failure, or a bad record
CONDITION_RECOVERED = "recovered"            # a flagged peer mirrored normally again

#: How many CONSECUTIVE 401s a peer gets before `refusing` latches into `refused`.
#:
#: WHY THIS IS NOT 1, WHICH IS WHAT IT EFFECTIVELY WAS. On 2026-09-26 the fleet's shared bearer
#: token was rotated, and `fabricd` logged `MIRROR UNAUTHORIZED ... (HTTP 401)` in the **same
#: second** the token file was rewritten — the reader and the writer crossing, not a broken
#: credential. The exact URL that failed returned HTTP 200 on a later probe with the same
#: file's contents. But the operator advice on that condition says "retrying will not fix it",
#: and the mirror had not picked up 1,080 new bytes three minutes later; a daemon restart
#: cleared it and the cursor advanced 2553398 -> 2554260 -> 2555340. So a transient,
#: self-healing condition latched a component whose own diagnostic says it will not self-heal.
#: The message was right about the usual cause of a 401 (a bad `admitted-peers`, a token that
#: does not match) and wrong about this one, and a rotation window is a legitimate reason for a
#: 401.
#:
#: FOUR, from the backoff arithmetic rather than from taste. `_grow` doubles from `interval`,
#: so at the default 5s poll the attempts fall at roughly t=0, 5, 15 and 35 seconds. A
#: credential swap is two file writes; 35 seconds of patience covers it with room to spare,
#: while still reaching a human inside a minute when the cause really is a mismatched token.
#: Raising it much further would trade the one thing the latch is for — telling an operator
#: that this needs hands — for patience nothing needs.
REFUSED_RETRY_LIMIT = 4


# Test seams, replaced by tests rather than passed in as parameters — the same convention
# `transport.local_addresses` uses, and for the same reason: a production caller must not be
# able to pass a different clock.
sleep = time.sleep
monotonic = time.monotonic


class FederationError(Exception):
    """Base for this module's own failures, so a caller can catch the family deliberately."""


class FederationReset(FederationError):
    """The origin's bus shrank, so mirroring that origin has STOPPED (property 4).

    Raised, not returned, because it is the one outcome a polling loop must not be able to
    ignore by forgetting to look at a field. It is raised *after* the `federation-reset` event
    is on the bus and the cursor says `stopped`, so catching it and continuing with other
    peers is correct and loses nothing.

    Carries the numbers the human needs: `peer`, `cursor_offset`, `origin_size_at_cursor`,
    `observed_size`.
    """

    def __init__(self, message, peer=None, cursor_offset=0,
                 origin_size_at_cursor=0, observed_size=0,
                 reason=RESET_REASON, generation_at_cursor="", observed_generation=""):
        FederationError.__init__(self, message)
        self.peer = peer
        self.cursor_offset = cursor_offset
        self.origin_size_at_cursor = origin_size_at_cursor
        self.observed_size = observed_size
        #: Which of the two stop conditions this was. Defaulted to the shrink reason so any
        #: existing construction site and any caller reading `.reason` keeps working.
        self.reason = reason
        self.generation_at_cursor = generation_at_cursor
        self.observed_generation = observed_generation


class PeerNotReplicable(FederationError):
    """This peer's `/api/bus` did not state where its bytes start, so we will not mirror it.

    CONTRACT §16.9's fail-closed rule. `X-Fabric-Bus-Offset` is a MUST (§16.3) and it is the
    ONLY signal by which a far-end truncation is visible from here; without it, a replay of
    already-mirrored bytes is indistinguishable from new content and would be stamped with
    fresh `origin_offset` values. So the batch is dropped whole.

    **Raised, not returned as a count of zero.** "0 mirrored" against a quiet runner and
    "I refuse to replicate this peer" look identical in a counter, and the second one needs a
    human to upgrade a daemon. A polling loop that forgot to check a field would poll a
    non-compliant peer forever while reporting nothing.

    Distinct from `FederationReset` in three ways that matter operationally: nothing is written
    to the cursor (we learned nothing — not even a size), no `federation-reset` goes on the bus
    (the origin did not shrink, and §3.3 fixes the bus vocabulary), and it is **not sticky** —
    the moment the peer serves the header, the next pass mirrors normally. It is a refusal to
    proceed on this evidence, not a decision that this origin is finished.

    Carries `peer`, `cursor_offset` and `reason`.
    """

    def __init__(self, message, peer=None, cursor_offset=0,
                 reason=NOT_REPLICABLE_REASON):
        FederationError.__init__(self, message)
        self.peer = peer
        self.cursor_offset = cursor_offset
        self.reason = reason


class MirrorResult(object):
    """What one `mirror_once` pass did. A plain object, per CONTRACT §0.8 (keep it dumb).

    Counts are separated by *reason* rather than summed into "skipped", because the three
    reasons mean completely different things to whoever is debugging: `skipped_mirrored` is
    loop prevention working, `skipped_duplicate` is exactly-once working, and
    `skipped_unparseable` is a corrupt line at the origin, which is the only one of the three
    that anybody should look into.
    """

    def __init__(self, peer, offset, served_offset=None, mirrored=0, skipped_mirrored=0,
                 skipped_duplicate=0, skipped_unparseable=0, last_mirrored_offset=-1,
                 origin_size=0, unreachable=False, stopped=False, reason="",
                 append_failed=False, skipped_switched_off=0, skipped_exec=0):
        self.peer = peer
        self.skipped_exec = skipped_exec                    # command lines a runner's bus held: never imported
        self.skipped_switched_off = skipped_switched_off    # remote-send lines dropped because the fleet switch is off
        self.offset = offset                      # cursor position after this pass
        self.served_offset = served_offset        # where the far end said the bytes started
        self.mirrored = mirrored
        self.skipped_mirrored = skipped_mirrored
        self.skipped_duplicate = skipped_duplicate
        self.skipped_unparseable = skipped_unparseable
        self.last_mirrored_offset = last_mirrored_offset
        self.origin_size = origin_size
        self.unreachable = unreachable
        self.stopped = stopped
        self.reason = reason
        self.append_failed = append_failed

    def to_dict(self):
        return {
            "peer": self.peer,
            "offset": self.offset,
            "served_offset": self.served_offset,
            "mirrored": self.mirrored,
            "skipped_mirrored": self.skipped_mirrored,
            "skipped_duplicate": self.skipped_duplicate,
            "skipped_unparseable": self.skipped_unparseable,
            **({"skipped_switched_off": self.skipped_switched_off} if self.skipped_switched_off else {}),
            **({"skipped_exec": self.skipped_exec} if self.skipped_exec else {}),
            CURSOR_LAST_MIRRORED: self.last_mirrored_offset,
            CURSOR_ORIGIN_SIZE: self.origin_size,
            "unreachable": self.unreachable,
            "stopped": self.stopped,
            "reason": self.reason,
            "append_failed": self.append_failed,
        }

    def __repr__(self):
        return "MirrorResult(%r, mirrored=%d, offset=%d%s%s)" % (
            self.peer, self.mirrored, self.offset,
            ", unreachable" if self.unreachable else "",
            ", stopped" if self.stopped else "")


# ----- the mirrored line ----------------------------------------------------

def peer_name(peer):
    """The validated name out of a peer record (or a bare name string).

    Peer records are `{"name","host","port","token","fingerprint"}` (CONTRACT §16.4). The name
    is the only key this module needs; `transport.fetch_since` owns the rest.
    """
    name = peer.get("name") if isinstance(peer, dict) else peer
    name = (name or "")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(
            "not a peer name: %r — expected a short [A-Za-z0-9._-] machine name. It becomes "
            "both a cursor filename and a bus `session` value, so it is checked before "
            "either." % (name,))
    return name


def cursor_path(peer):
    """`state_home()/federation/<peer>.cursor` — this mirror's position in one origin's bus.

    One of three unrelated cursor families, and they never share a file (docs/EVENTS.md §3):
    a runner's own position in the conductor's bus lives under `peers/`, and
    `~/.cockpit/events.cursor` belongs to the conductor and **the fabric never writes it** —
    advancing it would silently switch off the operator's unread-event detection.

    Computed, never created (CONTRACT §16.27): `read_state()` and `is_stopped()` go through
    here, and a mirror that conjures `federation/` merely by being asked whether it is
    running makes the directory's existence useless as evidence of a configured mirror. The
    write side needs no help — `bus.write_cursor` makes the parent directory itself, which is
    the only place a cursor file is ever created.
    """
    return os.path.join(federation_dir(), "%s.cursor" % peer_name(peer))


def is_mirrored(ev):
    """True when this line came from somewhere else — i.e. it already carries `origin`.

    The whole of loop detection, and a consumer can read it the same way. A line carrying
    `origin_offset` without `origin` is malformed rather than local, so it counts as mirrored:
    the safe direction for a loop check is to refuse.
    """
    if not isinstance(ev, dict):
        return False
    return "origin" in ev or "origin_offset" in ev


#: The remote-send kinds (brainstem/schema/events.md, "Remote send"). A narrow, fixed list, matched by name and never by
#: pattern: adding a kind here is a decision, not a side effect. The runner's intake takes in only these.
REMOTE_SEND_KINDS = ("send-requested", "send-request-accepted", "send-request-refused", "send-request-outcome")
#: Lines that make a runner RUN or stop something. The conductor writes them; a runner never does. So the mirror never imports
#: one from a runner's bus (FIX-SCOPE-gb-federation-auth item 3): a line there claiming to be one is a forgery or a mistake, and
#: once mirrored it would sit on the conductor's bus where every runner tails. (Runners also refuse any not signed by the
#: conductor; this keeps them off the conductor's bus at all.)
EXEC_KINDS_NEVER_MIRRORED = ("job-queued", "session-requested", "job-cancel-requested", "session-end-requested",
                             "project-open-requested", "project-evict-requested")
#: THE FLEET KILL SWITCH for remote send (the H1 review's condition 6; the default-on ruling of 2026-12-08, section 5): remote
#: send is ON unless `remote-send-off` is in the CONDUCTOR's state dir. While it is there this mirror carries none of the four
#: kinds, the conductor's stemd signs and records nothing, and its `/api/bus` answers say `off`, which every runner records so
#: its target refuses too. Creating that one file stops remote typing fleet-wide.
REMOTE_SEND_OFF = "remote-send-off"


def remote_send_on(state=None):
    """False while the operator's off file is there (anything at that name: refusing is the safe reading). Read on every
    call: turning it off takes effect on the next line, with no restart."""
    from . import remotesig
    if state is not None:
        return not os.path.lexists(os.path.join(state, REMOTE_SEND_OFF))
    return not remotesig.off_here()      # this machine: galaxy-brain's state dir OR brainstem's (finding F3 on 8f23ba31)


def mirrored_line(raw, origin, origin_offset):
    """The source line, verbatim, plus `origin` and `origin_offset`. Nothing else.

    `raw` is a JSON line (str/bytes) or an already-parsed dict. The two keys are appended
    last, so a mirrored line reads the way docs/EVENTS.md §8's worked example prints it.
    Only allow-listed keys cross (`foreign_line`): every mirrored line is a foreign line.

    **This function is where loop prevention lives** (property 2 of the module docstring). It
    raises `ValueError` when the line already carries `origin`/`origin_offset`, so no caller
    can produce a doubly-mirrored line even by trying. That is a stronger guarantee than a
    filter in the caller, which is one refactor away from running in the wrong order.

    A line that is not a JSON object is also a `ValueError`: a mirror that stamped half a
    corrupt line into the local bus would leave it there forever.
    """
    name = _check_origin(origin)
    try:
        offset = int(origin_offset)
    except (TypeError, ValueError):
        raise ValueError("origin_offset must be an int byte offset, got %r" % (origin_offset,))
    if offset < 0:
        raise ValueError("origin_offset must not be negative, got %r" % (origin_offset,))

    if isinstance(raw, dict):
        source_ev = raw
    else:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        source_ev = bus.parse(raw)
    if source_ev is None:
        raise ValueError("not a JSON object, refusing to mirror: %r" % (raw,))
    if is_mirrored(source_ev):
        raise ValueError(
            "refusing to mirror an already-mirrored line (origin=%r origin_offset=%r): a line "
            "that carries `origin` is never mirrored again — loop prevention is by "
            "construction (PROPOSALS §3.2)."
            % (source_ev.get("origin"), source_ev.get("origin_offset")))

    line = foreign_line(source_ev)
    line["origin"] = name
    line["origin_offset"] = offset
    return line


def _check_origin(origin):
    if not isinstance(origin, str) or not _NAME_RE.match(origin or ""):
        raise ValueError("not an origin name: %r" % (origin,))
    return origin


# ----- only named fields cross: the foreign-line allow-list -------------------
#
# The one exception to property 1. A peer's bus carries agent prose (a hook's `last_msg`, up to
# 2000 chars; a `msg` that is a notification's or a pane's own words; a delegate's `what`; an
# ask's `text`, a groom flag's `evidence`, a steward note's `take`, a failed job's `detail`), and
# the floor "no pane or dialog text crosses machines; last_msg does not cross on the bus" (the
# remote-send default-on ruling of 2026-12-08, section 4) holds on every path. So a mirrored line
# carries ONLY the keys named below, at every depth: ids, states, enums, timestamps, counts,
# hashes and names. A key nobody named is dropped, so a field a writer adds tomorrow stays home
# until somebody decides it may travel (the security review after the mirror-no-prose PASS: an
# allow-list, not a deny-list). Applied HERE, inside the only function that builds a mirrored
# line, for the same reason loop prevention is: a filter in the caller is one refactor away from
# running in the wrong order. A local line is never built here, so it is untouched. Lines already
# on a bus are not rewritten (append-only).
#
# The list is derived from what the conductor's readers take from a MIRRORED line: the session
# folds (brainstem `_stem_sessions`, `stem-sessions`), the ask/task/placement/liveness folds, the
# wake gate and digest (`_stem.quiet_info`, `stem-events`), and this package's TUI fold, shard
# reader and placement health reader (`tui/busfold`, `shard`, `dispatch`); the forgery-notice and
# retry marks (`recorded`, `signature`, `retryable`) that `events.is_terminal_job_event` and
# `events.is_final_session_refusal` read on a mirrored line cross for that reason. Measured against the
# keys mirrored lines actually carried on the fleet's conductor bus (91 kinds, 2026-12-09).
#
# WHAT A SPEC IS. `S`: a scalar (str, int, float, bool, None) or a flat list of scalars; anything
# deeper is dropped. A `_Tok`: the same, but a string must FULLY match its pattern (an id, an
# enum, a slug) or the key is dropped. A dict: an object whose keys are again allow-listed (None
# passes as None). `_Map(spec)`: an open map (labels, selectors, agents) whose keys must be short
# slugs and whose values follow `spec`. A `_Raw`: a string kept byte for byte (no cleaning) only
# when it fully matches its pattern: the remote-send signature, which must verify on arrival.
#
# EVERY KEPT VALUE IS BOUNDED (the review's C2 on 6d56101b): a string loses its C0 and C1 control
# characters (an ANSI escape is ESC plus printable bytes: without the ESC it renders as text), the
# Unicode line and paragraph separators, and the bidi and zero-width format characters, then is cut to STR_MAX characters; a list keeps at
# most LIST_MAX items and a map at most MAP_MAX keys. The invisible set (`_UNSAFE_CHARS`) also takes the other
# characters that render as nothing or reorder what is shown (the reviewer's nit on 7df423ff): the TAG block
# U+E0000-E007F (an invisible copy of ASCII), the word joiner and invisible operators U+2060-2064, the Arabic
# letter mark U+061C, the Mongolian vowel separator U+180E and the interlinear annotation marks U+FFF9-FFFB. A `_Tok` string is never cleaned into
# shape: it matches as it arrived or it does not cross.

S = None
STR_MAX = 256
LIST_MAX = 64
MAP_MAX = 32
_UNSAFE_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2064"
                           "\u2066-\u2069\ufeff\ufff9-\ufffb\U000e0000-\U000e007f]")


class _Tok(object):
    """A string that must fully match `pattern` (and at most STR_MAX long). `scalars`: a bool or a
    number passes too (a label value); otherwise only a string or None."""
    __slots__ = ("rx", "scalars")

    def __init__(self, pattern, scalars=False):
        self.rx = re.compile(r"(?:%s)\Z" % pattern)
        self.scalars = scalars


class _Raw(object):
    """A string kept exactly as it arrived, only when it fully matches `pattern`."""
    __slots__ = ("rx",)

    def __init__(self, pattern):
        self.rx = re.compile(r"(?:%s)\Z" % pattern)


class _Map(object):
    """An open map: at most MAP_MAX keys, every key a short slug, every value allowed by `spec`."""
    __slots__ = ("spec",)

    def __init__(self, spec=S):
        self.spec = spec


_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
#: Label and selector values (labels.LABEL_VALUE_RE's shape, bounded): `linux`, `x86_64`, `true`.
_LABEL_VALUE = _Tok(r"[A-Za-z0-9_.:@/+=-]{0,128}", scalars=True)
LABELS = _Map(_LABEL_VALUE)
#: A subagent type or an agent kind (`Explore`, `general-purpose`, `claude`): the strongest free-text
#: channel a model writes, so a short identifier or nothing.
_AGENT = _Tok(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")
#: An enum-shaped word: `peer`, `session-state`, `clean-stop`, `sent`.
_ENUM = _Tok(r"[a-z][a-z0-9_.:-]{0,63}")
#: stem-codex-hook WAITING_TOKENS, the closed set the hook writes (a token not listed is dropped).
WAITING_TOKENS = ("watching", "monitoring", "polling", "background", "when-done", "check-back",
                  "notified", "resume-when", "waiting-on")
#: Checked top-level keys; every other top-level key in TOP_LEVEL_KEYS is a plain `S`. A base key
#: (events.BASE_KEYS) that fails its check arrives as "" rather than absent, so readers and
#: events.validate still find it.
TOP_LEVEL_SPECS = {
    "state": _ENUM,
    "agent": _AGENT,
    "tool": _AGENT,
    "harness": _Tok(r"[a-z][a-z0-9_-]{0,31}"),
    "waiting": _Tok("|".join(WAITING_TOKENS)),
    "ntype": _Tok(r"(?:[A-Za-z0-9][A-Za-z0-9_.:-]{0,63})?"),
    "source": _Tok(r"(?:[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,127})?"),
    "sender_how": _ENUM,
    "superseded_by": _ENUM,
    "after": _ENUM,
    "outcome": _ENUM,
    "window": _Tok(r"(?:[@%$]?[A-Za-z0-9_.:-]{1,63})?"),
    "mid": _Tok(r"(?:[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,127})?"),
    "rid": _Tok(r"[0-9a-f]{12,32}"),
}


def _obj(*keys, **nested):
    out = dict.fromkeys(keys, S)
    out.update(nested)
    return out


_ASSIGNEE = _obj("name", "fingerprint")
_AUTH = _obj("present", "expires_at", "refresh_expires_at", "subscription", "state", "source")
_PLACE_TO = _obj("project", "kind")

#: Payload objects that may cross, each with the keys inside it that may. Deliberately NOT named,
#: so dropped: every `reason`, `why`, `detail`, `error`, `text`, `note`, `what`, `evidence` (a pane
#: quote), `title`, `next`, `take`, `recommendation`, `label`, `prompt`, `command`, `requires`
#: (probe commands), `spec`, `claimed` (a peer's unchecked string), an auth `path`, and the whole
#: of `integrity`, `resurface` and every payload this table does not name.
PAYLOAD_SPECS = {
    # galaxy-brain's own vocabulary (events.PAYLOAD_KEYS)
    "job": _obj("job_id", "ref", "artifact", "artifact_sha256", "artifact_bytes", "pid", "pid_start",
                "spec_sha256", "worktree", "checked_out", "outcome", "exit_code", "duration_s", "log",
                "kill_stage", "kill_signal", "killed_pids", "eligible", "considered", "requested_by",
                "requester", "timeout_s", "needs", "credential", "signature", "recorded",
                "refused_unverified", "folded", "retryable", "signed_ts", "refused_stale",
                agent=_AGENT, assignee=_ASSIGNEE, selectors=LABELS, command_ref=_obj("sha256", "bytes"),
                evidence=_obj("pid", "pid_start", "observed_start", "adopted", "kill_stage", "pid_source")),
    "sess": _obj("runner", "name", "kind", "backend", "tmux", "workspace", "stream", "observer", "mode",
                 "offset", "duration_s", "outcome", "spec_sha256", "needs", "requested_by", "credential",
                 "signature", "recorded", "refused_unverified", "folded", "retryable", "signed_ts",
                 "refused_stale", "req_id",
                 labels=LABELS, selectors=LABELS, assignee=_ASSIGNEE, rule=_ENUM),
    "fab": _obj("runner", "fingerprint", "jobs_running", "load1", "disk_free_bytes", "cpus",
                "mem_available_bytes", "version", "bind", "port", "python", "last_seen", "addresses",
                "job_bodies", "source_ip", "suppressed", "rotated", "role", "by", "name", "peer_tokens",
                "admitted", "runners", "peer_creds", "orphaned_jobs", "forced", "on", "via",
                "cursor_offset", "origin_size_at_cursor", "observed_size", "mirroring", "old", "new",
                "seen_from", "cause",
                labels=LABELS, agent_auth=_AUTH, agents=_Map(_obj("present", auth=_AUTH))),
    # not `operation`: on a refusal it is the caller's unmatched argv (submit._refuse)
    "env": _obj("project", "job_id", "auth_sha256", "targets", "requester", "rule"),
    # the projects, lanes, links and keys families (events.PROJECT_STATES, LANE_STATES, LINK_STATES, KEY_STATES);
    # closed codes ride `rule`, `step`, `reason` and `class` as `_ENUM`
    "proj": _obj("id", "name", "from", "to", "by", "req_id", "clearance_id", "file_sha256", "remote", "sha",
                 "created", "path", "rules", "freed_bytes", "branch", "dry", "repo_config", rule=_ENUM),
    "lane": _obj("lane", "project", "name", "node", "role", "push", "isolation", "template", "spec_sha8",
                 "ttl_until", "idle_reap_s", "on_merged", "worktree_owner", "by", "req_id", "clearance_id",
                 "session", "path", "sha", "hold_id", "until", "freed_bytes", "evicted", "rules", "session_live",
                 "last_commit_ts", "stream_mtime", "bytes", "key_state",
                 step=_ENUM, rule=_ENUM, reason=_ENUM, **{"class": _ENUM}),
    # `invite` is the invitation's id, never its token or any secret: mirrors copy it to every peer
    "link": _obj("peer", "mode", "fails", "since", "name", "invite", "by", "expires_at", "source_ip",
                 reason=_ENUM),
    "key": _obj("key_id", "repo", "node", "lane", "template", "spec_sha8", "title", "fingerprint", "forge_id",
                "write", "by"),
    # brainstem's (brainstem/schema/events.md)
    "liveness": _obj("id", "host", "session", "logical", "project", "harness", "instance", "state",
                     "prev", "since", "observed_at", "source", "records", "classifier", "stuck",
                     "age_s", "flag", "last_flag"),
    "place": _obj("host", "session", "project", "logical", "kind", "by"),
    "place_change": _obj("host", "session", "source", "by", **{"from": _PLACE_TO, "to": _PLACE_TO}),
    "task": _obj("id", "owner", "project", "kind", "steward", "to", "blocker", "rung", "to_host",
                 "to_owner", "beat_every", "due", "line_offset", "outcome", "episode", "since",
                 "seq", "host", "links"),
    "lease": _obj("box", "task", "mode", "holder", "until", "id", "seq", "renews", "rung"),
    "ask": _obj("id", "project", "by", "kind", "until", "src_offset"),
    "groom": _obj("id", "target", "rule"),
    "channel_projection": _obj("consumer", "generation"),
    "chan": _obj("adapter", "record_id", "project_id", "manager_id", "manager_name", "target_session",
                 "message_id", "kind", "stable_id", "action_digest", "route_state", "delivery_state",
                 "discord_message_id", "consumer", "key", "lifecycle", "claim_id", "claim_generation"),
    "sweep": _obj("skill_findings", "bus_splits", "pid"),
    "skill": _obj("scope", "scope_key", "name", "hash", "actor", "role", "harness", "host", "target",
                  "kind", "path"),
    "board": _obj("id", "choice"),
    "answer": _obj("id", "project", "confidence", "priority_claim"),
    "note": _obj("project", "steward"),
    "bus": _obj("lost_bytes",
                was=_obj("ino", "size", "head_len", "head", "first_ts"),
                now=_obj("ino", "size", "head_len", "head", "first_ts")),
    "sms": _obj("ask", "parts", "sent"),
    "unwatched": _obj("token", "idle_secs", "turn_ts"),
    "project": _obj("id", "by", "origin", "wire_action", "sessions", "open_asks", "stale_at_snooze",
                    "trigger", "slept"),
    "board_feed": _obj("result", "since", "hours", "status", "rules"),
    "op": _obj("panel", "capability", "request_id", "dry_run", "status", "ids"),
    "reply": _obj("panel", "request_id", "at"),
    "mismatch": _obj("panel", "request_ids", "kind"),
    # not `clearance`: a clearance never crosses machines
    "lanereap": _obj("lane", "node", "idle_s", "ttl_expired"),
    "hooks": _obj("missing", "settings_index"),
    "tell": _obj("tid", "from", "to", "bytes", "sha256", "grant_id", "outcome", reason=_ENUM),
    "lanegrant": _obj("lane", "template", "template_sha8", "spec_sha8", "grant_id", "actor"),
}

#: Top-level keys that may cross besides the payload objects. `msg` and `last_msg` are base keys
#: (events.BASE_KEYS) kept present so readers and `events.validate` keep finding them; their
#: VALUES are decided in `foreign_line`. The rest are ids, names, enums, fixed tokens and numbers:
#: `waiting` is a closed token set (stem-codex-hook WAITING_TOKENS), `tool`/`agent` a delegate's
#: tool and subagent type (its `what` stays home), `harness`/`sender_how`/`superseded_by`/
#: `after`/`outcome` enums, `build`/`commit`/`classifier` hashes, `actor`/`sender`/`peer` names.
TOP_LEVEL_KEYS = frozenset(events.BASE_KEYS) | frozenset((
    events.SCHEMA_KEY, "harness", "waiting", "tool", "agent", "quiet_for", "superseded_by", "actor",
    "sender", "sender_how", "verified", "empty_between", "restored", "collision", "after", "build",
    "commit", "classifier", "age", "rid", "to_host", "from_host", "outcome", "days_left",
    "source_ingress_id", "source_message_id", "peer"))

#: `last_msg` is always emptied. `msg` is kept only when it FULLY matches one of its state's
#: templates below and is printable ASCII of at most MSG_MAX characters; otherwise it arrives as "".
#: The templates are the writers' own (runner.py, sessions.py, api.py, stemd's remote-send and
#: channel lines) over ids, numbers and the closed reason codes of `events.MSG_REASONS`, so a line
#: that merely has the right SHAPE (events.validate) cannot carry prose in its msg (the review's C1
#: on 6d56101b). A state with no template here (the conductor's own dispatch lines, a hook's,
#: stemd's) never keeps its msg.
PROSE_ALWAYS = ("last_msg",)
MSG_MAX = 300
_N = r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}"                 # a runner, session or job name
_I = r"-?[0-9]{1,18}"
_D = r"[0-9]{1,18}(?:\.[0-9]{1,9})?"                         # a duration
_ADDR = r"[A-Za-z0-9.:%_\[\]-]{1,64}"                        # an IP, `loopback`, a bind address
_TOKEN = r"(?:[A-Za-z0-9_.:@/+-]{1,64}|\?)"                  # labels.msg_token's output
_CRED = r"[A-Z][A-Z0-9_]{0,63}"                               # spec.NEEDS_RE
_R = "|".join(re.escape(r) for r in events.MSG_REASONS)
_V = "|".join(re.escape(r) for r in events.VERIFY_REASONS)


def _templates(*patterns):
    return tuple(re.compile(r"(?:%s)\Z" % p) for p in patterns)


FOREIGN_MSG_TEMPLATES = {
    "job-claimed": _templates(r"claimed by %s \(pid %s\)" % (_N, _I)),
    "job-running": _templates(r"running on %s \(pid %s\) in worktree" % (_N, _I)),
    "job-done": _templates(r"done on %s in %ss: (?:%s|\(no artifact\))" % (_N, _D, _TOKEN)),
    "job-failed": _templates(r"failed on %s: (?:%s|failed)(?: \(exit %s\))?" % (_N, _R, _I)),
    "job-refused": _templates(
        r"refused by %s: (?:%s|refused)(?:: %s)?" % (_N, _R, _CRED),
        r"refused by %s: unverified job-queued \((?:%s)\); %s more since the last line, nothing "
        r"recorded" % (_N, _V, _I)),
    "job-cancelled": _templates(r"cancelled on %s: (?:%s|cancelled)" % (_N, _R),
                                r"cancelled on %s after %ss" % (_N, _D)),
    "session-refused": _templates(r"session %s refused by %s: (?:%s|refused)(?:: %s)?"
                                  % (_N, _N, _R, _CRED)),
    "session-started": _templates(r"session %s started on %s" % (_N, _N)),
    "session-ended": _templates(r"session %s ended on %s" % (_N, _N)),
    "session-attached": _templates(r"%s attached read-only to %s" % (_ADDR, _N)),
    "session-detached": _templates(r"%s detached from %s" % (_ADDR, _N)),
    "runner-online": _templates(r"runner %s online on %s:%s" % (_N, _ADDR, _I)),
    "runner-health": _templates(r"runner %s healthy: %s job\(s\) running" % (_N, _I)),
    "runner-offline": _templates(r"runner %s offline: daemon stopped" % _N),
    "legacy-auth": _templates(r"the shared legacy token was used from %s" % _ADDR),
    "legacy-auth-refused": _templates(r"refused the shared legacy token from %s: the switch is off" % _ADDR),
    "auth-refused": _templates(r"refused (?:revoked|not-admitted) credential for (?:%s|\?) from %s" % (_N, _ADDR),
                               r"refused an unrecognised bearer from %s" % _ADDR),
    # brainstem's (schema/events.md): the channel projector's counts, which stemd's wake gate reads
    # from `msg` (`_stem.projection_counts`), and the remote-send protocol's fixed lines
    "channel-projection": _templates(r"gen [0-9]{1,18}: [0-9]{1,18} pending, [0-9]{1,18} settled "
                                     r"of [0-9]{1,18} offered"),
    "send-requested": _templates(r"send requested for %s on %s" % (_N, _N)),
    "send-request-accepted": _templates(r"remote send accepted: [a-z][a-z0-9-]{0,63}"),
    "send-request-refused": _templates(r"remote send refused: [a-z][a-z0-9-]{0,63}"),
    "send-request-outcome": _templates(r"remote send [0-9a-f]{12,32}: [a-z][a-z0-9-]{0,63}"),
}
#: The remote-send protocol (REMOTE_SEND_KINDS, above), carried only while its switch and a per-node
#: link allow (mirror_once), crosses on ITS OWN allow-list (the review's nit on 6d56101b: no longer
#: copied whole): the base keys, the request's ids, its signed fields, and the signature kept byte for
#: byte (it must verify on arrival: remotesig.signed_payload). The text is never on the line.
#: Exec kinds never reach here at all (EXEC_KINDS_NEVER_MIRRORED).
PROSE_KEPT_KINDS = REMOTE_SEND_KINDS
REMOTE_SEND_KEYS = frozenset(events.BASE_KEYS) | frozenset((
    events.SCHEMA_KEY, "rid", "to_host", "from_host", "text_sha256", "text_bytes", "sender", "sender_how",
    "actor", "signer", "sig", "sig_pub", "outcome", "verified", "reason"))
#: The names on a remote-send line are tokens too (the reviewer's nit on 7df423ff), so no free text rides them: `session`
#: (the base key, signed: brainstem _stem_remote_send.SESSION_RE's shape; one that fails arrives "" and the request then fails
#: its signature, closed), `sender` (the socket peer's tmux session, the same shape), `actor` (stemd's `fyi_actor` claim: one
#: name-shaped word, else dropped) and `signer` (signed: a gb fingerprint, `SHA256:` and 43 unpadded base64 characters, as
#: remotesig.pub_fingerprint prints it; a malformed one is dropped and the request fails verify, closed).
REMOTE_SEND_SESSION = _Tok(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
REMOTE_SEND_SPECS = {
    "session": REMOTE_SEND_SESSION,
    "sender": REMOTE_SEND_SESSION,
    "actor": _Tok(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}"),
    "signer": _Tok(r"SHA256:[A-Za-z0-9+/]{43}"),
    "sig": _Raw(r"-----BEGIN SSH SIGNATURE-----\n[A-Za-z0-9+/=\n]{1,4000}-----END SSH SIGNATURE-----\n?"),
    "sig_pub": _Raw(r"ssh-ed25519 [A-Za-z0-9+/]{60,80}={0,2}"),
    "text_sha256": _Tok(r"[0-9a-f]{64}"),
    "reason": _ENUM,
    "to_host": _Tok(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"),
    "from_host": _Tok(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"),
}


def _clean(text):
    return _UNSAFE_CHARS.sub("", text)[:STR_MAX]


def _scalar(value, spec):
    """`(True, kept)` or `(False, None)` for one scalar under `S`, a `_Tok` or a `_Raw`."""
    if isinstance(value, str):
        if isinstance(spec, _Raw):
            return (True, value) if spec.rx.match(value) else (False, None)
        if isinstance(spec, _Tok):
            return (True, value) if len(value) <= STR_MAX and spec.rx.match(value) else (False, None)
        return True, _clean(value)
    if value is None:
        return True, None
    if isinstance(value, (bool, int, float)):
        if isinstance(spec, (_Tok, _Raw)) and not getattr(spec, "scalars", False):
            return False, None
        return True, value
    return False, None


def _allowed(value, spec):
    """`(True, filtered)` when `value` may cross under `spec`, else `(False, None)`."""
    if spec is S or isinstance(spec, (_Tok, _Raw)):
        if isinstance(value, list):
            if not all(value_item is None or isinstance(value_item, (str, int, float, bool))
                       for value_item in value):
                return False, None
            out = []
            for item in value[:LIST_MAX]:
                ok, kept = _scalar(item, spec)
                if ok:
                    out.append(kept)
            return True, out
        return _scalar(value, spec)
    if value is None:
        return True, None
    if not isinstance(value, dict):
        return False, None
    out = {}
    if isinstance(spec, _Map):
        for key, item in value.items():
            if len(out) >= MAP_MAX:
                break
            if isinstance(key, str) and _SLUG.match(key):
                ok, kept = _allowed(item, spec.spec)
                if ok:
                    out[key] = kept
        return True, out
    for key, sub in spec.items():
        if key in value:
            ok, kept = _allowed(value[key], sub)
            if ok:
                out[key] = kept
    return True, out


def _printable_ascii(text):
    return all(" " <= ch <= "~" for ch in text)


def _foreign_msg(ev):
    msg = ev.get("msg")
    if not isinstance(msg, str) or len(msg) > MSG_MAX or not _printable_ascii(msg):
        return ""
    for template in FOREIGN_MSG_TEMPLATES.get(ev.get("state"), ()):
        if template.match(msg):
            return msg
    return ""


def foreign_line(ev):
    """A copy of `ev` holding only what may cross machines: the keys of TOP_LEVEL_KEYS and of
    PAYLOAD_SPECS (a remote-send line: REMOTE_SEND_KEYS), at every depth, each value bounded and
    checked, with `last_msg` "" and `msg` "" unless it matches its state's template. The caller's
    dict is never touched."""
    remote_send = ev.get("state") in PROSE_KEPT_KINDS
    line = {}
    for key, value in ev.items():
        if remote_send:
            if key not in REMOTE_SEND_KEYS:
                continue
            spec = REMOTE_SEND_SPECS.get(key, TOP_LEVEL_SPECS.get(key, S))
            ok, kept = _allowed(value, spec)
            if ok and isinstance(kept, list) and spec is not S:
                ok = False                         # a checked key is one value, never a list
        elif key in PAYLOAD_SPECS:
            ok, kept = _allowed(value, PAYLOAD_SPECS[key])
        elif key in TOP_LEVEL_KEYS:
            ok, kept = _allowed(value, TOP_LEVEL_SPECS.get(key, S))
            if ok and isinstance(kept, list) and key in TOP_LEVEL_SPECS:
                ok = False                         # a checked key is one value, never a list
        else:
            continue
        if ok:
            line[key] = kept
        elif key in events.BASE_KEYS:
            line[key] = ""                         # present, as readers and events.validate expect
    for key in PROSE_ALWAYS:
        if key in line:
            line[key] = ""
    if "msg" in line:
        line["msg"] = _foreign_msg(ev)
    return line


# ----- per-origin state -----------------------------------------------------

def read_state(peer):
    """The persisted state for one origin: the mirror's ENTIRE memory.

    Returns `{"peer", "offset", "last_mirrored_offset", "origin_size", "mirroring", "reason"}`.
    Nothing about a mirror lives in RAM between passes — which is exactly why a daemon restart
    mid-stream is a non-event, and why the restart case in the tests can throw the module away
    and rebuild it.

    `last_mirrored_offset` defaults to **-1**, not 0: offset 0 is a real line (the first line
    of a bus) and a default of 0 would refuse it forever.
    """
    name = peer_name(peer)
    offset, extra = bus.read_cursor(cursor_path(name))
    return {
        "peer": name,
        "offset": offset,
        CURSOR_LAST_MIRRORED: _as_int(extra.get(CURSOR_LAST_MIRRORED), -1),
        CURSOR_ORIGIN_SIZE: _as_int(extra.get(CURSOR_ORIGIN_SIZE), offset),
        CURSOR_ORIGIN_GENERATION: str(extra.get(CURSOR_ORIGIN_GENERATION) or ""),
        CURSOR_MIRRORING: extra.get(CURSOR_MIRRORING) or "",
        CURSOR_REASON: extra.get(CURSOR_REASON) or "",
    }


def is_stopped(peer):
    """True when this origin's mirror stopped itself and is waiting for a human (property 4)."""
    return read_state(peer)[CURSOR_MIRRORING] == MIRRORING_STOPPED


def _as_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ----- the mirror ------------------------------------------------------------

def mirror_once(peer, timeout_s=30):
    """Fetch one batch from `peer` and append a stamped copy of each new line locally.

    Returns a `MirrorResult`. Raises `FederationReset` when the origin shrank (and only then),
    and `PeerNotReplicable` when the far end did not state `X-Fabric-Bus-Offset` — the
    fail-closed rule of CONTRACT §16.9, checked before anything is read out of the batch.
    Propagates `transport.Unauthorized` and any other `transport.TransportError`, because a
    far-end *decision* is not something a mirror may absorb quietly. `transport.Unreachable` is
    caught and reported as a result field — it is an absence, not a failure, and it changes
    nothing on disk.

    The order of operations is the contract, and it is: read the cursor, fetch, check for a
    shrink, append every new line, **then** write the cursor. Ack last, always. A crash before
    the cursor write re-fetches the batch and re-mirrors at most the lines of that one batch;
    a crash after it loses nothing. The asymmetry is deliberate — re-reading is free because
    the monotone rule collapses it, and skipping is not recoverable at all.

    A far end that states an offset *above* the one we asked for is believed too, and the jump
    is visible in `MirrorResult.served_offset`: it means bytes exist at the origin that we were
    never served, which is the far end's statement about its own file and not something a
    mirror may quietly paper over by renumbering the lines it did receive.
    """
    name = peer_name(peer)
    path = cursor_path(name)
    state = read_state(name)
    offset = state["offset"]
    last = state[CURSOR_LAST_MIRRORED]
    prior_size = state[CURSOR_ORIGIN_SIZE]
    prior_generation = state[CURSOR_ORIGIN_GENERATION]

    if state[CURSOR_MIRRORING] == MIRRORING_STOPPED:
        # Stopped is sticky across restarts because it lives in the cursor, not in RAM. No
        # fetch, no event, no cursor write: the origin is waiting for a human, and a daemon
        # that quietly resumed would be the silent data loss this whole design avoids.
        return MirrorResult(name, offset, stopped=True,
                            reason=state[CURSOR_REASON] or RESET_REASON,
                            last_mirrored_offset=last, origin_size=prior_size)

    try:
        # Every address the conductor knows for this fingerprint, best first, with the one
        # that answers remembered (`addresses.py`) — a runner that moved to a dock's NIC is
        # found at its reported address rather than mirrored as absent forever.
        batch = addresses_mod.fetch_with_failover(peer, transport.fetch_bytes_since, offset,
                                                  timeout_s=timeout_s, remember=True)
    except transport.Unreachable as exc:
        # Never a bus event and never a cursor write. See the module docstring.
        return MirrorResult(name, offset, unreachable=True, reason=str(exc),
                            last_mirrored_offset=last, origin_size=prior_size)

    if not batch.stated:
        # FAIL CLOSED (CONTRACT §16.9). Before the shrink check, before any append, and before
        # any cursor write: an unstated offset means the one signal that detects a far-end
        # truncation is missing, so every number below would be our own arithmetic wearing the
        # far end's clothes. Nothing on disk changes and nothing goes on the bus.
        raise PeerNotReplicable(
            "refusing to mirror %s: its %s did not state %s, so this batch's true starting "
            "offset is unknown and a far-end truncation would be undetectable. A replay would "
            "be mirrored under fresh origin_offset values — the silent loss the header exists "
            "to prevent (CONTRACT §16.3/§16.9). Nothing was mirrored, the cursor is untouched "
            "at %d, and this peer will mirror normally as soon as its /api/bus sends the "
            "header." % (name, transport.BUS_ROUTE, transport.OFFSET_HEADER, offset),
            peer=name, cursor_offset=offset)

    # Every offset from here down is a count of BYTES ACTUALLY RECEIVED — `transport` returns
    # the batch undecoded for exactly this reason (§16.9), and `bus.read_from` counts the same
    # way since 2026-08-17.
    served = max(0, int(batch.served_offset))       # the far end's statement, not our `from=`
    observed = served + len(batch.data)

    # GENERATION FIRST, because it is the stronger statement and the two answers differ. A
    # changed generation says the file was REPLACED; a shrink says the file we have been
    # reading got smaller. When a rotation is big enough to also look like a shrink, "it was
    # replaced" is the more accurate thing to put in front of the human who has to decide.
    #
    # Both sides must have stated one. An empty `observed_generation` is a peer that does not
    # publish the header — every build older than this field — and an empty `prior_generation`
    # is a cursor written before we had ever seen one. Neither is a difference, and treating
    # absence as change would stop every mirror in a mixed fleet the moment one side upgraded.
    observed_generation = getattr(batch, "generation", "") or ""
    if prior_generation and observed_generation and observed_generation != prior_generation:
        _reset(name, path, offset, last, prior_size, observed,
               reason=ROTATION_REASON, prior_generation=prior_generation,
               observed_generation=observed_generation)          # never returns; raises

    if served < offset or observed < prior_size:
        _reset(name, path, offset, last, prior_size, observed,
               prior_generation=prior_generation,
               observed_generation=observed_generation)          # never returns; raises

    mirrored = skipped_mirrored = skipped_duplicate = skipped_unparseable = skipped_switched_off = skipped_exec = 0
    send_on = None                                 # the remote-send switch, read once per batch and only if a line needs it
    resume = observed
    append_failed = False

    for origin_offset, raw in _iter_origin_lines(batch.data, served):
        if not raw.strip():
            continue                               # a blank line is not a corrupt line
        ev = bus.parse(raw)
        if ev is None:
            skipped_unparseable += 1
            continue
        if is_mirrored(ev):
            skipped_mirrored += 1                  # property 2: never re-mirror
            continue
        if origin_offset <= last:
            skipped_duplicate += 1                 # property 3: one integer compare
            continue
        if ev.get("state") in EXEC_KINDS_NEVER_MIRRORED:
            skipped_exec += 1                      # a runner's bus is a source of results, never of commands
            continue
        if ev.get("state") in REMOTE_SEND_KINDS:
            if send_on is None:
                # the fleet switch (condition 6) AND a per-node link to this peer (condition 4): a peer reached with the
                # legacy shared token could be anyone holding it, so its remote-send lines are not carried
                fp = str(peer.get("fingerprint") or "").strip() if isinstance(peer, dict) else ""
                send_on = remote_send_on() and bool(fp and transport.read_peer_cred(fp))
            if not send_on:
                skipped_switched_off += 1          # off, or a legacy link: dropped, never carried later
                continue
        # stamp=False: a mirror is verbatim; the origin's own line keeps its own schema marker
        if not bus.append(mirrored_line(ev, name, origin_offset), stamp=False):
            # A full disk (bus.append never raises). Stop the batch AT this line and record a
            # cursor that resumes here, so the line is mirrored on the next pass rather than
            # skipped. Advancing past an event we failed to write is the one thing worse.
            resume = origin_offset
            append_failed = True
            break
        mirrored += 1
        last = origin_offset

    size_now = max(prior_size, observed)
    # First sighting is recorded, never treated as a change; a peer that stops stating one
    # keeps the generation we already know rather than having it erased, so a downgrade (or a
    # proxy that drops the header) cannot quietly disarm the check for later.
    generation_now = observed_generation or prior_generation
    if (resume != offset or mirrored or size_now != prior_size
            or generation_now != prior_generation):
        extra = {CURSOR_ORIGIN_SIZE: size_now}
        if generation_now:
            extra[CURSOR_ORIGIN_GENERATION] = generation_now
        if last >= 0:
            extra[CURSOR_LAST_MIRRORED] = last
        # ONE atomic record: position, dedup watermark and observed size move together or not
        # at all (bus.write_cursor is temp-file-plus-rename). `ensure_federation_dir()` is
        # called HERE and not in `cursor_path()` because CONTRACT §16.27's rule is that the
        # plain name computes and the `ensure_` name creates: this is the write site, so this
        # is where the directory is made — and made 0700, which `write_cursor`'s own
        # `makedirs` would leave to the umask.
        ensure_federation_dir()
        bus.write_cursor(path, resume, extra)

    return MirrorResult(name, resume, served_offset=served, mirrored=mirrored,
                        skipped_mirrored=skipped_mirrored,
                        skipped_duplicate=skipped_duplicate,
                        skipped_unparseable=skipped_unparseable,
                        last_mirrored_offset=last, origin_size=size_now,
                        append_failed=append_failed, skipped_switched_off=skipped_switched_off,
                        skipped_exec=skipped_exec)


def _reset(name, path, offset, last, prior_size, observed,
           reason=RESET_REASON, prior_generation="", observed_generation=""):
    """Record `federation-reset`, stop this origin, and raise. Never returns.

    **The event goes on the bus BEFORE the cursor is marked stopped.** If the process dies
    between the two, the next pass detects the same shrink and records it again — a duplicate
    event, which a human can read. The other order risks a stopped mirror with nothing on the
    bus explaining why, and a silent stop is indistinguishable from a working mirror on a
    quiet runner. That is the failure this whole mechanism exists to prevent, so it is the one
    that gets the safe side of the ordering.

    For the same reason a failed append (full disk) leaves the cursor untouched: better to
    re-detect on the next pass than to stop silently.
    """
    if reason == ROTATION_REASON:
        detail = ("origin bus was REPLACED: generation %s -> %s (sizes %d -> %d said nothing "
                  "was wrong)" % (prior_generation or "none", observed_generation or "none",
                                  prior_size, observed))
    else:
        detail = "origin bus shrank %d -> %d" % (prior_size, observed)
    msg = "federation from %s STOPPED: %s" % (name, detail)
    payload = {"reason": reason, "cursor_offset": offset,
               "origin_size_at_cursor": prior_size, "observed_size": observed,
               "mirroring": MIRRORING_STOPPED}
    # The two generation keys appear ONLY when there is generation information to report.
    # The bus is replayed forever and docs/EVENTS.md pins this payload's shape, so a shrink
    # detected against a peer that publishes no generation must emit exactly what it always
    # did — two permanently-empty keys on every such event would be noise that consumers have
    # to learn to ignore. Same rule the `harness` field follows: say nothing rather than say
    # "nothing".
    if prior_generation or observed_generation:
        payload["generation_at_cursor"] = prior_generation
        payload["observed_generation"] = observed_generation
    recorded = bus.append(events.fabric_event(
        "federation-reset", name, payload, msg, SOURCE))
    if recorded:
        extra = {CURSOR_ORIGIN_SIZE: prior_size, CURSOR_MIRRORING: MIRRORING_STOPPED,
                 CURSOR_REASON: reason, CURSOR_OBSERVED_SIZE: observed}
        if prior_generation or observed_generation:
            extra[CURSOR_ORIGIN_GENERATION] = prior_generation
            extra[CURSOR_OBSERVED_GENERATION] = observed_generation
        if last >= 0:
            extra[CURSOR_LAST_MIRRORED] = last
        ensure_federation_dir()            # the write site creates, §16.27 — see `mirror_once`
        bus.write_cursor(path, offset, extra)
    raise FederationReset(
        msg + (". Mirroring of %s has stopped and will not resume by itself: after a rotation "
               "(origin, origin_offset) collides with lines already mirrored, so re-mirroring "
               "from 0 would duplicate events under identities that already mean something "
               "else. A human decides (PROPOSALS §3.2)." % (name,)),
        peer=name, cursor_offset=offset, origin_size_at_cursor=prior_size,
        observed_size=observed, reason=reason,
        generation_at_cursor=prior_generation, observed_generation=observed_generation)


def _iter_origin_lines(data, base):
    """`(origin_offset, raw_line)` for each COMPLETE line of a RAW BYTE batch, offsets from `base`.

    `data` is bytes, straight off the wire and undecoded, and every offset yielded here is a
    count of those bytes. Two failures this shape rules out:

      * **Characters, not bytes.** `origin_offset` is a byte offset into the origin's file, so
        one non-ASCII character in one `msg` would shift every later offset if lines were
        counted in characters.
      * **Bytes of a re-encoded copy.** Decoding first with `errors="replace"` and measuring
        the result inflates each invalid byte to the three bytes of U+FFFD, so both the line
        offsets *after* it and the resume cursor would drift — and a cursor pushed past EOF
        trips `bus.read_from`'s reset and replays the origin's whole bus. That drift was
        removed from `bus.read_from` on 2026-08-17 and this function counts the same way
        (CONTRACT §16.9).

    Each line is decoded only to hand `bus.parse` a string, and only after its offset is
    already fixed. `transport.fetch_bytes_since` has already dropped any half-written trailing
    line, so the fragment after the last newline is discarded here too and picked up whole next
    pass.
    """
    pos = base
    for chunk in data.split(b"\n")[:-1]:
        yield pos, chunk.decode("utf-8", "replace")
        pos += len(chunk) + 1


# ----- the polling loop -----------------------------------------------------

def new_summary():
    """The empty summary `mirror_pass` accumulates into. One definition, three callers."""
    return {"passes": 0, "mirrored": 0, "unreachable": 0,
            "stopped": [], "resets": [], "refused": [], "not_replicable": [],
            "errors": []}


def mirror_pass(peers, summary, delay=None, due=None, flagged=None, stop=None,
                interval=POLL_INTERVAL_S, report=None, refusals=None):
    """ONE pass over every peer, accumulating into `summary`. Returns `summary`.

    Split out of `mirror_loop` so that a one-shot caller (`fabricd --once`) and the daemon's
    thread share the same dispatch. Duplicating this `except` ladder anywhere would be the
    classic way `not_replicable` quietly becomes "an error" in the second copy.

    `delay`/`due` carry the per-peer backoff, `flagged` carries the per-peer operator
    condition and `refusals` the per-peer count of CONSECUTIVE 401s, all ACROSS passes, so they
    are the caller's dicts rather than locals: a one-shot pass passes fresh ones and gets one
    line per condition; the loop passes the same ones every pass and gets one line per *change*.
    `refusals` is what makes the difference between "refused once, retrying" and "refused
    persistently, this needs a human" — see `REFUSED_RETRY_LIMIT`.
    """
    delay = {} if delay is None else delay
    due = {} if due is None else due
    flagged = {} if flagged is None else flagged
    refusals = {} if refusals is None else refusals
    now = monotonic()
    for peer in list(peers or ()):
        if _should_stop(stop):
            break
        try:
            name = peer_name(peer)
        except ValueError as exc:
            summary["errors"].append(str(exc))
            _tell(report, CONDITION_ERROR, "", str(exc))
            continue
        if due.get(name, 0.0) > now:
            continue
        try:
            result = mirror_once(peer)
        except FederationReset as exc:
            if name not in summary["resets"]:
                summary["resets"].append(name)
            summary["errors"].append(str(exc))
            _flag(report, flagged, CONDITION_RESET, name, str(exc))
            continue
        except PeerNotReplicable as exc:
            # Named in its OWN list, never folded into "mirrored 0". `refused` next door
            # means the far end refused *us* (401); this means *we* refused *it*, and the
            # two need opposite actions from a human — a token/admission fix there, a
            # daemon upgrade here. Backed off like `Unauthorized` because no amount of
            # retrying makes a non-compliant server compliant, but the peer is left in the
            # rotation so an upgraded daemon resumes on its own.
            if name not in summary["not_replicable"]:
                summary["not_replicable"].append(name)
            _grow(delay, due, name, interval)
            summary["errors"].append(str(exc))
            _flag(report, flagged, CONDITION_NOT_REPLICABLE, name, str(exc))
            continue
        except transport.Unauthorized as exc:
            # `summary["refused"]` is populated on the FIRST 401, before the latch. That counter
            # answers "was this peer refused during this run", which is true either way, and a
            # counter that waited for the latch would report a clean run while the mirror was
            # being refused. What the bound changes is the OPERATOR CONDITION, which is the part
            # that was wrong: one crossed read during a token swap announced "this needs a
            # human", and the human it needed was nobody.
            if name not in summary["refused"]:
                summary["refused"].append(name)
            streak = refusals.get(name, 0) + 1
            refusals[name] = streak
            wait = _grow(delay, due, name, interval)
            summary["errors"].append(str(exc))
            if streak >= REFUSED_RETRY_LIMIT:
                _flag(report, flagged, CONDITION_REFUSED, name,
                      "%s (refused %d times in a row, so this is no longer being treated as a "
                      "rotation window)" % (exc, streak))
            else:
                _flag(report, flagged, CONDITION_REFUSING, name,
                      "%s (attempt %d of %d; retrying in %.0fs in case a credential is "
                      "mid-rotation)" % (exc, streak, REFUSED_RETRY_LIMIT, wait))
            continue
        except transport.TransportError as exc:
            _grow(delay, due, name, interval)
            summary["errors"].append(str(exc))
            _flag(report, flagged, CONDITION_ERROR, name, str(exc))
            continue
        if result.unreachable:
            summary["unreachable"] += 1
            _grow(delay, due, name, interval)
            continue                       # SILENT, deliberately: an absence is not a fault
        if result.stopped:
            if name not in summary["stopped"]:
                summary["stopped"].append(name)
            # Already flagged on the pass it stopped, and already on the bus as
            # `federation-reset`. Re-announcing it every five seconds forever would bury the
            # one line that mattered.
            _flag(report, flagged, CONDITION_RESET, name, result.reason)
            continue
        summary["mirrored"] += result.mirrored
        delay.pop(name, None)
        due.pop(name, None)
        # Only a SUCCESSFUL mirror resets the streak. Deliberately not an unreachable peer: a
        # sleeping laptop tells us nothing about whether our credential is good, and letting an
        # absence zero the count would let a genuinely mismatched token alternate 401/absence
        # forever without ever reaching the latch that fetches a human.
        refusals.pop(name, None)
        _clear(report, flagged, name)
    return summary


def mirror_all(peers, report=None, interval=POLL_INTERVAL_S):
    """One pass over every peer, in `mirror_loop`'s summary shape. What `fabricd --once` runs.

    A one-shot mirror is the shape a cron or a manual poke wants, and it is also what makes the
    cursor discipline observable from a shell: run it twice against a quiet runner and the
    second run mirrors nothing.
    """
    summary = new_summary()
    summary["passes"] = 1
    return mirror_pass(peers, summary, report=report, interval=interval)


def mirror_loop(peers, stop=None, interval=5.0, report=None, summary=None, refresh=None):
    """Poll every peer forever (until `stop`), mirroring what is new. Returns a summary dict.

    `refresh`, when given, replaces `peers` before every pass, so a changed `runners` line or credential is what the
    next pass dials. A peer whose record changed starts without the old record's backoff. A refresh that raises
    mirrors nobody for that pass: stale pairing is never used.

    `stop` may be a `threading.Event`, any zero-argument callable, or None to run until the
    process ends. Peers are polled independently: one unreachable laptop must not delay a
    runner that is answering, and one stopped origin (property 4) must not stop the others.

    **An unreachable peer backs off and produces nothing** — no bus event, no cursor write.
    An `Unauthorized` peer backs off too, but it is counted separately in the summary: it is a
    decision by the far end that no amount of retrying changes (a removed `admitted-peers`
    line, a rotated token) and it needs a human, whereas a sleeping laptop needs patience.
    Neither becomes a bus event, because the bus has no vocabulary for "the mirror is sad" and
    inventing one would put a fault-shaped line on the bus for a laptop lid.

    A peer that does not state `X-Fabric-Bus-Offset` lands in `summary["not_replicable"]` with
    the refusal's full text in `summary["errors"]` — the operator-visible half of §16.9's
    fail-closed rule. It is a separate key from `refused` on purpose: `refused` is the far end
    rejecting our token, `not_replicable` is **us** declining to replicate the far end, and a
    counter that summed them would send the operator to check a token when the fix is a daemon upgrade.

    The summary is only readable when the loop RETURNS, which for a daemon is "never". So
    `report` is the same information as it happens: a `report(condition, peer, message)`
    callable, invoked when a peer ENTERS a condition and again when it recovers — never once
    per poll, and never for an absence. `fabricd` passes one that writes a line to stderr,
    which is where launchd and systemd --user both keep a daemon's voice.

    `summary` may be supplied so a caller holds the SAME dict the loop accumulates into — which
    is how `Mirror.summary` is readable while the loop is still running. A loop that published
    its counts only on return would, in a daemon, publish them never.
    """
    summary = new_summary() if summary is None else summary
    delay, due, flagged, refusals = {}, {}, {}, {}

    while not _should_stop(stop):
        summary["passes"] += 1
        if refresh is not None:
            try:
                fresh = list(refresh())
            except Exception as exc:                           # noqa: BLE001 -- the thread must outlive a bad file
                fresh = []
                _tell(report, CONDITION_ERROR, "", "cannot re-read the mirror's peers: %s" % type(exc).__name__)
            before = dict((p.get("name"), p) for p in peers or ())
            for p in fresh:
                if before.get(p.get("name")) != p:
                    for state in (delay, due, flagged, refusals):
                        state.pop(p.get("name"), None)
            peers = fresh
        mirror_pass(peers, summary, delay, due, flagged, stop=stop, interval=interval,
                    report=report, refusals=refusals)
        if _should_stop(stop):
            break
        _wait(stop, interval)
    return summary


def _wait(stop, interval):
    """Sleep between passes, but wake IMMEDIATELY when `stop` is an event that gets set.

    A daemon's shutdown must not have to wait out a poll interval, and a test's shutdown must
    not have to wait at all — `Event.wait` makes both deterministic rather than timing-shaped.
    A callable or None `stop` cannot be waited on, so those fall back to the `sleep` seam,
    which is also what keeps the fake-clock backoff tests driving the loop by hand.
    """
    waiter = getattr(stop, "wait", None)
    if callable(waiter) and callable(getattr(stop, "is_set", None)):
        waiter(interval)
        return
    sleep(interval)


def _tell(report, condition, name, message):
    """Hand one condition to the operator's reporter. A reporter must never take the mirror down.

    Broad `except` on purpose: `report` is supplied by the caller (a daemon's logger), and a
    mirror that stopped replicating because a log line failed to format would be the tail
    wagging the dog.
    """
    if report is None:
        return
    try:
        report(condition, name, message)
    except Exception:                                                   # noqa: BLE001
        pass


def _flag(report, flagged, condition, name, message):
    """Report a peer's condition once — on the pass it begins, not on every pass after."""
    if flagged.get(name) == condition:
        return
    flagged[name] = condition
    _tell(report, condition, name, message)


def _clear(report, flagged, name):
    """A peer that mirrored normally is no longer in a condition. Say so, once."""
    if flagged.pop(name, None) is not None:
        _tell(report, CONDITION_RECOVERED, name, "mirroring %s again" % (name,))


def _grow(delay, due, name, interval):
    """Double this peer's retry delay, capped. Absence is expected, so this is patience."""
    current = delay.get(name) or 0.0
    nxt = min(BACKOFF_MAX_S, max(float(interval), current * 2.0))
    delay[name] = nxt
    due[name] = monotonic() + nxt
    return nxt


def _should_stop(stop):
    """True when the caller wants out. Accepts an Event, a callable, or None."""
    if stop is None:
        return False
    is_set = getattr(stop, "is_set", None)
    if callable(is_set):
        return bool(is_set())
    if callable(stop):
        return bool(stop())
    return bool(stop)


# ----- who mirrors, and whom (CONTRACT §16.28) ------------------------------
#
# Everything above this line was built, tested and called by nothing. §16.28 found it during
# the docs lap — the diagram forced the question "who calls this?" that the unit tests never
# had to ask — and it is what blocks the first proof: with no mirror running, a remote job's
# events never reach the conductor, so a job that succeeded on host-a is indistinguishable
# from one that never started.
#
# THE GATE IS A CONVENTION THAT ALREADY EXISTS, not a new flag. `preflight.check_conductor`
# reads `state_home()/conductor.json` and calls its ABSENCE correct — "correct on the
# conductor's own machine, which pulls nobody". So: **a machine with no `conductor.json` IS
# the conductor, and only a conductor mirrors.** A runner mirrors nothing; it already tails
# the conductor by cursor for dispatch, and mirroring back would put the same lines on two
# buses under two identities, which is exactly the duplication `(origin, origin_offset)` was
# designed to make impossible.
#
# WHY SELF IS EXCLUDED BY FINGERPRINT AND NEVER BY NAME. The inventory is keyed by fingerprint
# (D-20) precisely because a name is a label a human types twice. A conductor that matched
# itself by name would, on a typo or a rename, fetch its own `/api/bus` and stamp its own
# lines with `origin=<itself>` — every local event duplicated under a second identity, forever,
# and `mirrored_line`'s loop guard would not stop it because the first copy is not mirrored.
# So the exclusion is the one identifier a machine cannot get wrong about itself, and when the
# fingerprint cannot be established at all the mirror declines to run rather than risk it.


def is_conductor(path=None):
    """True when THIS machine is the conductor: it has no `conductor.json` (§16.28).

    Presence, not contents — the same test `preflight.check_conductor` makes, so the daemon
    and the preflight line can never disagree about which machine this is. A record that is
    present but malformed still means "somebody pointed this machine at a conductor", which
    makes it a runner with a configuration problem, not a conductor.

    Inert: `os.path.exists` on a computed path creates nothing (CONTRACT §16.27).
    """
    return not os.path.exists(path or transport.conductor_path())


def local_fingerprint():
    """This machine's own fingerprint, or "" when it cannot be established.

    **This creates the identity if it does not exist** (`transport.ensure_identity` makes
    `peer/` 0700 and the keypair), which is why it is called from the mirror's start path and
    never from a read helper. Returning "" rather than raising is what lets `mirror_plan`
    refuse to mirror at all: without a fingerprint there is no safe way to exclude ourselves.
    """
    try:
        return str(transport.ensure_identity().get("fingerprint") or "")
    except (OSError, ValueError):
        return ""


def inventory_peers(inventory=None, exclude_fingerprint="", token=None, path=None):
    """`(peers, problems)` — a peer record per inventory entry, minus this machine.

    The `runners` file is `<fingerprint> <name> <k=v,k=v>` and has **no address column**: D-20
    designed it as the operator's verified claim about what a machine *is*, and INSTALL.md §10 leaves
    "how the conductor learns to reach a runner" to the daemon's configuration without saying
    where it lives. Rather than invent a second inventory that could disagree with the first,
    the address is read out of the labels on the same line — `host=` (or `addr=`/`address=`,
    or a whole `url=`) and an optional `port=`, defaulting to `transport.DEFAULT_PORT`. One
    file, one place a machine is described, one thing to keep correct.

    A peer with no address is **skipped with a named problem**, never guessed at: a runner
    whose address the conductor invented would be mirrored from whatever answers that address.

    `token`, when given, is used for every peer (tests). By default each peer gets its own
    credential: this machine's `peer-creds/<fingerprint>` for it, or — only while the legacy
    switch is on — the shared token (`transport.outbound_token`, auto-join R1). The inventory
    never carries one and must never be made to: `runners` is a file the operator prints, greps and
    pastes into an issue.
    """
    inv = labels_mod.read_inventory(path) if inventory is None else (inventory or {})
    peers, problems = [], []
    for fingerprint in sorted(inv):
        entry = inv.get(fingerprint) or {}
        if exclude_fingerprint and fingerprint == exclude_fingerprint:
            continue                       # this machine. The mirror never mirrors itself.
        try:
            name = peer_name(entry.get("name"))
        except ValueError as exc:
            problems.append("%s: %s" % (fingerprint, exc))
            continue
        entry_labels = entry.get("labels") or {}
        record = {"name": name, "fingerprint": fingerprint}
        address = ""
        for key in ADDRESS_LABELS:
            value = str(entry_labels.get(key) or "").strip()
            if value:
                record["url" if key == "url" else "host"] = value
                address = value
                break
        if not address:
            # No label, but the runner has reported where it is: its own report, keyed on
            # this fingerprint, is a better address than none (`addresses.py`).
            address = addresses_mod.preferred(fingerprint)
            if address:
                record["host"] = address
        if not address:
            problems.append(
                "%s (%s) has no address: add `host=<lan-addr>` (or `url=`) to its line in "
                "%s, or the conductor cannot mirror its bus and a job that finishes there will "
                "never be visible here (CONTRACT §16.28)"
                % (name, fingerprint, labels_mod.inventory_path(path)))
            continue
        try:
            record["port"] = int(entry_labels.get(PORT_LABEL) or transport.DEFAULT_PORT)
        except (TypeError, ValueError):
            problems.append("%s: port=%r is not an integer; the default is %d"
                            % (name, entry_labels.get(PORT_LABEL), transport.DEFAULT_PORT))
            continue
        bearer = token if token is not None else transport.outbound_token(record)
        if bearer:
            record["token"] = bearer
        peers.append(record)
    return peers, problems


def mirror_plan(inventory=None, path=None, conductor_path=None, token=None):
    """What this machine will mirror and why, decided before a thread exists.

    Returns `{"conductor", "fingerprint", "peers", "problems", "reason"}`. Separated from
    `start_mirror` so that the gate is a value a test can assert on and a daemon can print at
    startup — "mirroring nothing" and "mirroring host-a, sonata" are the two lines that
    tell the operator within one second which machine they are looking at.

    Three ways `peers` comes back empty, and they are NOT the same thing, which is why
    `reason` exists:

      * this machine is a runner (it has a `conductor.json`) — correct and silent;
      * this machine is the conductor but cannot establish its own fingerprint — it declines,
        because it could then mirror itself;
      * this machine is the conductor and the inventory names nobody else — correct on a
        one-machine fabric, and a `problems` entry when the entries exist but carry no address.
    """
    if not is_conductor(conductor_path):
        return {"conductor": False, "fingerprint": "", "peers": [], "problems": [],
                "reason": "this machine has a conductor record at %s, so it is a RUNNER: it "
                          "tails the conductor by cursor and mirrors nothing (§16.28)"
                          % (conductor_path or transport.conductor_path(),)}
    fingerprint = local_fingerprint()
    if not fingerprint:
        return {"conductor": True, "fingerprint": "", "peers": [], "problems": [
            "cannot read or create this machine's identity, so `self` cannot be excluded from "
            "the inventory by fingerprint; mirroring is declined rather than risk mirroring "
            "this machine's own bus into itself (§16.28)"],
            "reason": "conductor, but identity unavailable — mirroring nothing"}
    peers, problems = inventory_peers(inventory=inventory, exclude_fingerprint=fingerprint,
                                      token=token, path=path)
    if peers:
        reason = "conductor: mirroring %s" % ", ".join(p["name"] for p in peers)
    elif problems:
        # Distinguished from the empty case below because they need different actions: this
        # one is a file to fix, that one is a machine still to be admitted.
        reason = ("conductor, but no other machine in %s carries a usable address — mirroring "
                  "nothing" % (labels_mod.inventory_path(path),))
    else:
        reason = ("conductor: %s names no other machine, so there is nothing to mirror yet "
                  "(normal until a runner is admitted and given a line there)"
                  % (labels_mod.inventory_path(path),))
    plan = {"conductor": True, "fingerprint": fingerprint, "peers": peers,
            "problems": problems, "reason": reason}
    if inventory is None:
        # Read from the file, so it can be read again: the running mirror calls this before every pass.
        def replan():
            if not is_conductor(conductor_path):
                return []
            return inventory_peers(exclude_fingerprint=fingerprint, token=token, path=path)[0]
        plan["replan"] = replan
    return plan


class Mirror(object):
    """The conductor's mirror, as one background thread over `mirror_loop`.

    A plain object holding a thread, a stop event and the live summary — not a subclass of
    `Thread`, so that `summary` is readable while the loop is still running and the daemon can
    hand in the stop event it already owns (CONTRACT §0.8: keep it dumb).

    **It must never keep `fabricd` alive.** `daemon=True` covers the interpreter's exit and
    `stop` covers the orderly one; `mirror_loop` waits on the event itself (`_wait`), so a
    shutdown does not sit out a poll interval, and `join()` returns in test time rather than
    in wall-clock time.
    """

    def __init__(self, peers, stop=None, interval=POLL_INTERVAL_S, report=None, refresh=None):
        self.peers = list(peers or ())
        self.refresh = refresh
        self.stop = stop if stop is not None else threading.Event()
        self.interval = interval
        self.report = report
        self.summary = new_summary()
        self.thread = None

    def start(self):
        """Start the loop in a daemon thread. Returns self, so a caller can one-line it."""
        if self.thread is not None:
            return self
        # The cursor directory is made HERE, once, at the moment a mirror really is about to
        # run: `federation/` existing is then evidence that this machine mirrors somebody,
        # which is what §16.27 restored by taking the creation out of `cursor_path()`.
        ensure_federation_dir()
        self.thread = threading.Thread(target=self._run, name="fabric-mirror")
        self.thread.daemon = True
        self.thread.start()
        return self

    def _run(self):
        # The loop accumulates into OUR dict, so `mirror.summary` is live rather than a value
        # that only exists once the daemon has stopped — which for a daemon is never.
        mirror_loop(self.peers, stop=self.stop, interval=self.interval, report=self.report,
                    summary=self.summary, refresh=self.refresh)

    def shutdown(self, timeout=5.0):
        """Ask the loop to stop and wait for it. True when the thread is really gone."""
        try:
            self.stop.set()
        except AttributeError:
            pass
        if self.thread is None:
            return True
        self.thread.join(timeout=timeout)
        return not self.thread.is_alive()

    def is_alive(self):
        return self.thread is not None and self.thread.is_alive()


def start_mirror(stop=None, interval=POLL_INTERVAL_S, report=None, plan=None, inventory=None):
    """The conductor's mirror thread, or `None` on a machine that must not mirror.

    `None` is the honest return for a runner: there is no thread, no cursor, and nothing to
    shut down. The caller prints `plan["reason"]` either way, so "not mirroring" is never
    silent — a mirror that quietly did not start is the shape of the defect §16.28 records.
    """
    decided = mirror_plan(inventory=inventory) if plan is None else plan
    if not decided.get("peers"):
        return None
    return Mirror(decided["peers"], stop=stop, interval=interval, report=report,
                  refresh=decided.get("replan")).start()
