"""_stem_boardfeed — the Conductor board's feed, built from the bus by rule.

The operator, 2026-10-23: "i think your overview should definitely be powered by hooks
as much as possible instead of agent managed". The overview's Conductor page
renders a `snapshot/1` document (contract agreed with Bosun; Daisy's guardrails
B1-B14 and F1-F5). Until now an agent (the clerk) assembled it by reading
`stem-status` text and briefs. This module assembles the same document from
STRUCTURED data only, and stemd publishes it when the bus says something
changed. Nothing here is a judgment:

  status       comes from open asks, the holds file, the plan's existence and
               session health events, and timestamps. Never from prose.
  excerpts     are ask text and nothing else (B5). An event's `last_msg` and
               `msg`, panes and transcripts are NEVER read into the feed:
               `Activity` keeps five fields of each event (state, session,
               origin, ts, cwd) and drops the rest on the line it parsed (F2).
  timestamps   are clamped to now (B3). A value that is not a number is dropped
               and counted, never read as "now".

    build(...)       the snapshot, pure: no clock, no I/O
    validate(snap)   [(rule, path)] — a refusal names the rule and the field,
                     never the text that matched (B9). It runs server_problems(),
                     a mirror of the overview's ingest(), first: a snapshot this
                     feed would send is one the server accepts
    Feed             the debounced publisher stemd runs in its own thread

THE STATUS RULES, in the order they are applied:

  held              a hold in `briefs/conductor-holds.yml` whose `ref` is the
                    initiative id
  waiting_on_owner  an open (not resolved) ask whose project, after the holds
                    file's `aliases`, is the initiative id. blocked_by = those
                    ask ids
  blocked           the initiative's own session's last health event is `dead`
                    or `never-started` (the sweep's findings). `stalled` is not
                    used: viewers stall and recover every few minutes, and a
                    later `recovered` already retracts it on the bus
  stale             last activity more than STALE_DAYS ago, where activity is
                    the bus, this machine's survey, or a commit. Never a file
                    time: an initiative with no such evidence is never called
                    stale here (see build() for the labelled fallback the
                    server's required last_activity_at forces)
  moving            otherwise

  `done` is never emitted: no structured source says an initiative is done.
  katra status is not read yet: no plan names its katra epic, so there is
  nothing to join on, and a join by title would be a guess.

SHIPS OFF (F5). The feed publishes only when `<state>/board-feed.json` says
`"enabled": true` with a valid url, the token file exists with mode 0600, and
STEM_BOARD_FEED is not "off". The config is re-read on every cycle, so turning
it off is one file edit, with no restart.
"""
import calendar
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

SCHEMA = "snapshot/1"
CONFIG_FILE = "board-feed.json"
STATE_FILE = "board-feed-state.json"
TOKEN_FILE = "board-feed-token"          # stemd's OWN board token (F1), 0600
HOLDS_FILE = os.path.join("briefs", "conductor-holds.yml")
NOTES_DIR = "notes"            # <state>/notes/<project>.md, one per registry project
NOTE_CAPS = {"take": 500, "recommendation": 300}
NOTE_LIMIT = 100

DEBOUNCE = 60.0                # at most one PUT a minute, however busy the bus (F4)
EXPECTED_EVERY_MINUTES = 15    # the floor: a quiet bus still publishes this often (F4)
# A board that has not published for this long puts `board-feed-refused` on the
# bus, and again once a day while it stays down. The board went stale for 8.5
# days with every cycle refused and nothing said so (2026-10-26 .. 11-04).
ALERT_AFTER_HOURS = 6
ALERT_REPEAT = 86400
ALERT_STATE = "board-feed-refused"
# A session build() dropped because its name or host tripped a privacy rule:
# one line when the per-runner counts first appear or change, at most one an
# hour, naming the count and the runner and never the session.
DROPPED_STATE = "board-feed-dropped"
DROPPED_EVERY = 3600
BACKOFF_MAX = 900.0            # a down overview costs one attempt per 15 min at worst (F3)
PUT_TIMEOUT = 10.0
POLL_EVERY = 2.0
STALE_DAYS = 5
IDLE_DUST_HOURS = 12

ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,63}\Z")
# The server's project pattern (overview server/board-schema.js PROJECT_RE): no ':'.
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
OWNER_MAX = 60
FUTURE_SLOP = 300              # a bus ts further ahead than this is dropped when folded
BOARD_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
CAPS = {"title": 120, "notes": 500, "text_excerpt": 300, "ref": 120}
LIMITS = {"initiatives": 300, "asks": 500, "sessions": 100, "dust": 300}
MAX_BYTES = 512 * 1024
# `waiting_on_owner` is canonical (Bosun, 2026-10-23); the overview still
# accepts `waiting_on_the operator` as an alias, and this feed never emits it.
STATUSES = ("moving", "blocked", "waiting_on_owner", "held", "stale", "done")
DUST_KINDS = ("branch", "held_push", "unrestarted_pin", "undeployed", "idle_session")

# What a session DID (its last activity) versus what the sweep FOUND about it
# (its health). Both are allowlists: an event kind nobody has classified counts
# as neither, rather than as activity that keeps a card fresh.
ACTIVITY_STATES = ("working", "done", "idle", "open", "clear", "needs_me", "delegate",
                   "session-started", "artifact-published")
HEALTH_STATES = ("dead", "never-started", "stalled", "recovered", "session-ended")
BLOCKED_HEALTH = ("dead", "never-started")
IDLE_STATES = ("done", "idle")
IDLE_PANES = ("prompt-idle",)           # the survey's footer class for a finished turn
# What makes the board worth republishing. Heartbeats, send echoes and channel
# projections are most of the bus and change nothing on it.
NOTE_STATE = "steward-note"            # stem-note's event: an owner's note for the board
LIFECYCLE_STATES = ("project-snoozed", "project-woken")   # stem-project (project snooze)
TRIGGER_STATES = frozenset(ACTIVITY_STATES + HEALTH_STATES + C.ASK_STATES
                           + ("session-refused", NOTE_STATE) + LIFECYCLE_STATES)


# The prefilter: a line whose first `"state": "<x>"` is not a trigger is never
# parsed. A line that spells it differently is parsed by nobody here, which
# costs that line and nothing else; every writer on this bus uses json.dumps.
STATE_MARK = re.compile(rb'"state": "([a-z_-]{1,40})"')


def is_trigger(state):
    return state in TRIGGER_STATES or state.startswith("job-")


# ----- text: plain, short, and unable to impersonate (B5, B6) ----------------

# C0/C1 controls, bidi embeddings/overrides/isolates and marks, and zero-width
# characters. A title carrying U+202E can render as another card's title.
_INVISIBLE = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e"
                        "\u2060-\u2064\u2066-\u2069\ufeff]")
# ANY scheme followed by "://" is a link, not only the named ones: an ask quoting
# a browser-internal or object-store address (a six-letter scheme, and `s3://`)
# passed the cleaner, tripped validate()'s "://" scan, and refused the WHOLE
# snapshot from 2026-10-26 to 11-04 (the Conductor, 2026-11-04).
URL_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]{0,31}://\S*"
                    r"|\b(?:https?|ftp|ssh|javascript|data|file):\S*|\bwww\.\S+"
                    r"|(?<![a-z0-9-])[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){0,8}"
                    r"\.(?:com|dev|io|blue|org|net|app)\b(?:/\S*)?")
# EVERY PATTERN HERE RUNS ON UNTRUSTED TEXT, UNCAPPED, so each must be linear.
# Bosun's review of 8f66700 asked, and measuring found the domain branch
# (unbounded `\b[a-z0-9-]+(...)*`, here since the feed began) took over 5 s on
# 5 KB of "1-1-1-", and the e-mail and "://" catch-all were quadratic. The rule
# that fixes all of them: a match may START only where a run starts (a
# lookbehind on the run's own class), and every repeat is bounded (DNS: a label
# is at most 63, an address local part at most 64). A run longer than the bound
# simply does not match, in plain() and validate() alike, since both use these
# same patterns. Selftest section 14 times them on 20 KB hostile inputs.
# Someone else's contact details (Bosun's privacy review of 44ab579, LOW):
# the board needs what an ask MEANS, not the e-mail or number it quotes, and
# snapshots and their backups would keep it for no purpose. Shapes only, kept
# narrow so ids, dates, versions, epochs and patch-ids survive: a mailto:/tel:
# link, an address with a dotted domain, and a number written the way phone
# numbers are written (grouped 3-3-4, or + and 10 to 15 digits). A bare run of
# digits is NOT a phone here: epochs are ten digits. Scrubbed in plain() only;
# validate() does not refuse on it, so it can never block the board.
# Fullwidth and lookalike forms count (Bosun): \w and \d are Unicode here, and
# @ + . and the dashes take their fullwidth and typographic variants.
_AT, _DOT, _PLUS = "[@\uff20\ufe6b]", "[.\uff0e]", "[+\uff0b]"
_SEP = "[\\s.\\-\u2010-\u2015\u2212\uff0d\uff0e]"
_NB = "(?<![\\w.+\uff0b-])"                    # not inside a word, number or +run
CONTACT_RE = re.compile(
    r"(?i)\b(?:mailto|tel|sms|callto):\S+"
    r"|(?<![\w.%+-])[\w.%+-]{1,64}" + _AT + r"[\w-]{1,63}(?:" + _DOT + r"[\w-]{1,63}){0,8}"
    + _DOT + r"[^\W\d_]{2,24}(?![\w-])"
    r"|" + _NB + _PLUS + r"\d{1,3}" + _SEP + r"?(?:\(\d{1,4}\)" + _SEP + r"?)?\d{2,4}(?:"
    + _SEP + r"?\d{2,4}){1,4}(?![\w-])"
    r"|" + _NB + r"(?:\(\d{3}\)\s?|\d{3}" + _SEP + r")\d{3}" + _SEP + r"\d{4}(?![\w.-])"
    r"|" + _NB + _PLUS + r"\d{10,15}(?!\d)")
# Curly single quotes too (Daisy, 2026-11-04: they were missing, so a span in
# them showed even uncut). U+2019 is also the apostrophe, so the closing one
# must not be followed by a letter ("don't" inside a quote does not end it);
# the span stops at the next opening U+2018, which keeps the scan linear.
QUOTED_RE = re.compile(r'"[^"]*"|\u201c[^\u201d]*\u201d|(?<![\w])\'[^\']{3,}\'(?![\w])'
                       r'|(?<![\w])\u2018[^\u2018]{3,}?\u2019(?![\w])')
# Named, so a refusal can say WHICH rule fired without quoting what it matched.
SECRET_RULES = (
    ("bearer", re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]{8,}")),
    ("long-hex", re.compile(r"\b[a-f0-9]{32,}\b")),
    ("vendor-key", re.compile(r"\b(?:sk|pk|ghp|gho|ghs|xox[a-z]|AKIA)[-_A-Za-z0-9]{12,}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")),
    # From the keyword, not from the identifier's start: `\b[a-z_]*token[a-z_]*`
    # backtracked quadratically (62 s on 20 KB of "tokentoken..."). Any prefix
    # still matches, since the search starts at the keyword; the tail is
    # bounded at 128, longer than any real identifier.
    ("assignment", re.compile(r"(?i)(?:token|secret|password|passwd|api_?key)[a-z_]{0,128}"
                              r"\s*[=:]\s*[\"']?[^\s'\"]{6,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
)


# Device identifiers (Daisy's review, 2026-10-23): a serial number such as
# "SN 09UZ..." in an ask's text identifies a person's hardware and has no
# place on a board. Filtered in code, not by anyone's care, and rescanned by
# validate(). Deliberately broad: a long run of letters AND digits is treated
# as an identifier, at the cost of the odd over-redacted word. One shape is
# exempt from "alnum": a word with a short number on its end (landmarks2,
# worker12, renderlane007), which is how lanes are named, not how hardware is.
# A serial interleaves its digits; a run that has any digit before its last
# letter, or more than three trailing digits, is still an identifier.
DEVICE_RULES = (
    ("serial", re.compile(r"(?i)\b(?:s/?n|serial(?:\s*(?:no\.?|number|#))?)\s*[:#]?\s*"
                          r"(?=[a-z0-9-]*\d)[a-z0-9][a-z0-9-]{4,}")),
    ("mac", re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b")),
    ("uuid", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("ipv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("ipv6", re.compile(r"(?i)\b(?=[0-9a-f:]{0,39}[a-f])(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{1,4}\b"
                        r"|(?i:\b[0-9a-f]{1,4}(?:::?[0-9a-f]{1,4}){0,6}::(?:[0-9a-f]{1,4}\b)?)")),
    ("digits", re.compile(r"\b\d{12,}\b")),
    ("alnum", re.compile(r"\b(?![A-Za-z]+\d{1,3}\b)(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])"
                         r"[A-Za-z0-9]{10,}\b")),
)


# "://" that URL_RE did not take, from the start of its run so it stays linear.
LINK_TAIL_RE = re.compile(r"(?<!\S)\S*://\S*")
# plain() cuts its input to this many times its cap before any pattern runs
# (Bosun on 8f66700, b): the patterns are linear, and this bounds them anyway.
INPUT_FACTOR = 8


def plain(text, cap, drop_quotes=False):
    """One line of plain text, at most `cap` code points: no controls, bidi or
    zero-width characters, no URLs, nothing secret- or device-id-shaped.
    `drop_quotes` also
    removes quoted spans, which in an agent-written field may be someone's
    words rather than the agent's."""
    text = str(text or "")
    cut = len(text) > cap * INPUT_FACTOR
    if cut:
        # Drop the token the cut split as well, so no part of it can show
        # ("joe@exa"); a text with no space in that span keeps nothing.
        text = text[:cap * INPUT_FACTOR]
        m = re.search(r"\s\S*\Z", text)
        text = text[:m.start()] if m else ""
    text = _INVISIBLE.sub(" ", text)
    if drop_quotes:
        text = QUOTED_RE.sub("", text)
        if cut:     # a quote the cut left open: its words go too, not only the closed ones
            # Single quotes too (Daisy on f63dcca): an unpaired ' or U+2018
            # that starts a word, mirroring QUOTED_RE's lookbehind, so an
            # apostrophe inside a word ("don't") never truncates the text.
            text = re.sub(r"[\"\u201c].*\Z|(?<![\w])['\u2018].*\Z", "", text, flags=re.S)
    text = CONTACT_RE.sub("[contact]", text)      # before URL_RE: an address holds a domain
    text = URL_RE.sub("[link]", text)
    # Whatever URL_RE missed, "://" is still a link: validate() refuses on the
    # bare substring, so plain() must never emit it, or any field built here
    # (not only an ask's excerpt) refuses the board. Daisy's F1 on 44ab579:
    # a_b://x, 1x://y, " ://z" and a non-ASCII-led scheme all got through.
    text = LINK_TAIL_RE.sub("[link]", text)
    for _, r in SECRET_RULES:
        text = r.sub("[redacted]", text)
    for _, r in DEVICE_RULES:
        text = r.sub("[device-id]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= cap else text[:cap - 1].rstrip() + "\u2026"


def slug(s):
    s = re.sub(r"[^a-z0-9._:-]+", "-", str(s or "").lower()).strip("-.:_")
    return s[:64]


def project_slug(s):
    """A project the server accepts (PROJECT_RE): the slug without ':'."""
    s = re.sub(r"[^a-z0-9._-]+", "-", str(s or "").lower()).strip("-._")
    return s[:80]


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))


def as_ts(value):
    """An epoch number, or None. A bool is not a time and neither is a string."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


# ----- the holds file: the Conductor's machine-readable dust ----------------

def parse_holds(text):
    """({'holds': [...], 'aliases': {...}}, problems) from the two shapes the
    Conductor's holds file uses. No yaml in the stdlib; this reads exactly

        holds:
          - kind: held_push
            ref: "owner/repo:main"
            since: "2026-10-22T19:00:00Z"
            note: "..."            (read past, never carried: dust has no note)
        aliases:
          operator-b: operator-b-commercial-steward
        projects:                  (the canonical lanes; the Conductor's registry)
          willow-toolbox:
            owner: operator-b-commercial-steward
            members: [willow-toolbox, willow, operator-b]
            snoozable: false       (optional; stem-project refuses to snooze it)

    and counts anything else as a problem rather than guessing at it."""
    holds, aliases, projects, problems = [], {}, {}, 0
    section, cur = None, None

    def unq(v):
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            return v[1:-1]
        return v

    for raw in text.splitlines():
        line = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        if not line.startswith(" "):
            m = re.match(r"^([a-z_]+):\s*$", line)
            section = m.group(1) if m else None
            if not m:
                problems += 1
            cur = None
            continue
        if section == "holds":
            m = re.match(r"^\s*(-\s+)?([a-z_]+):\s*(.*)$", line)
            if not m:
                problems += 1
                continue
            if m.group(1):
                cur = {}
                holds.append(cur)
            if cur is None:
                problems += 1
                continue
            cur[m.group(2)] = unq(m.group(3))
        elif section == "aliases":
            m = re.match(r"^\s+([A-Za-z0-9._-]+):\s*(.+)$", line)
            if m:
                aliases[m.group(1)] = unq(m.group(2))
            else:
                problems += 1
        elif section == "projects":
            m = re.match(r"^(\s+)([A-Za-z0-9._-]+):\s*(.*)$", line)
            if not m:
                problems += 1
                cur = None          # its fields must not land on the previous project
            elif not m.group(3):                      # "  <canonical id>:"
                cur = projects.setdefault(m.group(2), {"owner": "", "members": []})
            elif cur is None:
                problems += 1
            elif m.group(2) == "owner":
                cur["owner"] = unq(m.group(3))
            elif m.group(2) == "members":
                v = m.group(3).strip()
                if v.startswith("[") and v.endswith("]"):
                    cur["members"] = [unq(x) for x in v[1:-1].split(",") if x.strip()]
                else:
                    problems += 1
            elif m.group(2) == "snoozable":             # project snooze: false = never
                v = unq(m.group(3)).lower()
                if v in ("true", "false"):
                    cur["snoozable"] = v == "true"
                else:
                    problems += 1
            else:
                problems += 1
        else:
            problems += 1
    return {"holds": holds, "aliases": aliases, "projects": projects}, problems


def parse_iso(s):
    try:
        return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError, OverflowError):
        return None


# ----- the bus: what each session last did, and nothing it said -------------

def session_key(ev, self_runner):
    """(runner, name) an event is about, or None. `fsession/<r>/<n>` is a gb
    session; a bare name with an `origin` is a peer's tmux session; a bare name
    without one is this machine's."""
    sess = ev.get("session")
    if not isinstance(sess, str) or not sess:
        return None
    parts = sess.split("/")
    if len(parts) == 3 and parts[0] == "fsession" and parts[1] and parts[2]:
        return parts[1], parts[2]
    if "/" in sess:
        return None
    origin = ev.get("origin")
    if origin is not None and not isinstance(origin, str):
        return None
    return (origin or self_runner), sess


class Activity(object):
    """Per-session last activity and last health, folded from the bus by byte
    offset. Each parsed line is reduced to state, session, origin and ts on the
    spot; `last_msg`, `msg` and every other field are never kept (F2). The
    cwd is a path, kept only to find the session's repository for its last
    commit time, and is never put on the board.

    A cold start folds the WHOLE bus, streamed, because a tail is not enough:
    channel projections fill 8 MB in about two days, and a project quiet for a
    week would read as never active. Only lines whose `state` is a trigger are
    parsed at all (STATE_MARK), which is 0.9 s for fabric's 330 MB bus, once,
    in the feed's own thread. A bus that shrank, was replaced or had its head
    rewritten is folded again from the start."""

    def __init__(self, path_fn=None, tail=None):
        self.path_fn = path_fn or C.events_path
        self.tail = tail
        self.ino, self.offset, self.head = None, 0, b""
        self.kept = C.KeptFd()  # the bus descriptor, kept between polls (C.KeptFd)
        self.last = {}      # (runner, name) -> {"ts", "state"}
        self.cwd = {}       # (runner, name) -> the session's last working dir (never emitted)
        self.notes = {}     # project name -> newest steward-note {ts, steward, take, recommendation}
        self.lifecycle = {}  # project id -> {"ts", "state": snoozed|active} (stem-project)
        self.health = {}    # (runner, name) -> {"ts", "state"}
        self.refolds = 0
        self.future = 0     # lines dropped for a ts more than FUTURE_SLOP ahead

    def poll(self, self_runner="", now=None):
        """The set of trigger states seen in lines appended since the last
        poll. OSError (no bus) reads as nothing new."""
        now = time.time() if now is None else now
        path = self.path_fn()
        try:
            with self.kept.open(path) as f:
                st = os.fstat(f.fileno())
                head = f.read(4096)
                if (st.st_ino != self.ino or st.st_size < self.offset
                        or head[:len(self.head)] != self.head):
                    self.ino, self.last, self.health, self.cwd = st.st_ino, {}, {}, {}
                    self.notes, self.lifecycle = {}, {}
                    self.offset = max(0, st.st_size - self.tail) if self.tail else 0
                    self.refolds += 1
                    f.seek(self.offset)
                    if self.offset:
                        frag = f.readline()          # landed mid-line: drop it
                        self.offset += len(frag)
                f.seek(self.offset)
                seen = set()
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    self.offset += len(line)
                    self.fold((line,), self_runner, seen, now)
                self.head = head[:min(len(head), self.offset)]
        except OSError:
            return set()
        return seen

    def fold(self, lines, self_runner="", seen=None, now=None):
        """A ts more than FUTURE_SLOP past `now` is dropped HERE, not clamped
        later (Daisy's review): the fold keeps the newest ts per session, so
        one line stamped a month ahead would otherwise pin that session's
        activity for a month and hide every later `dead`."""
        seen = set() if seen is None else seen
        now = time.time() if now is None else now
        for line in lines:
            if isinstance(line, str):
                line = line.encode("utf-8")
            m = STATE_MARK.search(line)
            if not m or not is_trigger(m.group(1).decode("ascii")):
                continue
            ev = C.parse_event(line.decode("utf-8", "replace"))
            if ev is None:
                continue
            # The whole of what the feed takes from an event. Nothing below
            # this line can see last_msg, msg, or any other prose field.
            note = ev.get("note") if ev.get("state") == NOTE_STATE else None
            proj = ev.get("project") if ev.get("state") in LIFECYCLE_STATES else None
            ev = {k: ev.get(k) for k in ("state", "session", "origin", "ts", "cwd")}
            state, ts = ev["state"], as_ts(ev["ts"])
            if not isinstance(state, str) or ts is None:
                continue
            if ts > now + FUTURE_SLOP:
                self.future += 1
                continue
            if is_trigger(state):
                seen.add(state)
            if state in LIFECYCLE_STATES:
                # Only the project id and which way it went; nothing else.
                # The id is stored LOWERCASE (Daisy's P2), so "Product" and the
                # registry's "product" are one project, and the LATER LINE wins,
                # by file order, as stem-project's own fold_projects has it: a
                # skewed clock must not let an earlier snooze beat a later wake.
                pid = proj.get("id") if isinstance(proj, dict) else None
                if isinstance(pid, str) and ID_RE.match(pid.lower()):
                    self.lifecycle[pid.lower()] = {"ts": ts, "state": "snoozed"
                                                   if state == "project-snoozed" else "active"}
                continue
            if state == NOTE_STATE:
                # The owner's note, its OWN payload: never last_msg or msg.
                if isinstance(note, dict) and isinstance(note.get("project"), str):
                    keep = {k: note.get(k) for k in ("steward", "take", "recommendation")
                            if isinstance(note.get(k), str)}
                    prev = self.notes.get(note["project"])
                    if prev is None or ts >= prev["ts"]:
                        self.notes[note["project"]] = dict(keep, ts=ts)
                continue
            key = session_key(ev, self_runner)
            if key is None:
                continue
            if state in ACTIVITY_STATES:
                prev = self.last.get(key)
                if prev is None or ts >= prev["ts"]:
                    self.last[key] = {"ts": ts, "state": state}
                cwd = ev["cwd"]
                if isinstance(cwd, str) and os.path.isabs(cwd) and len(cwd) < 4096:   # C:\... on Windows
                    self.cwd[key] = cwd
            if state in HEALTH_STATES or state in ACTIVITY_STATES:
                prev = self.health.get(key)
                if prev is None or ts >= prev["ts"]:
                    self.health[key] = {"ts": ts, "state": state}
        return seen


# ----- the snapshot ----------------------------------------------------------

def build(now, asks, session_rows, self_runner, activity, plans, briefs, holds_doc,
          version, expected_every=EXPECTED_EVERY_MINUTES, local=None, commits=None,
          steward_files=None):
    """(snapshot, counts). Pure.

    asks          fold_asks() records (any state; resolved ones are skipped)
    session_rows  _stem_sessions.rows() output
    activity      an Activity (its .last and .health)
    plans         {id: {"goal", "on_deck", "session_autonomy", ...}}
    briefs        {id: mtime}  (which initiatives exist; the time is NOT used)
    holds_doc     parse_holds()[0]
    local         {name: {"activity": epoch, "pane": footer class}} for THIS
                  machine's sessions, from stemd's own survey. This machine's
                  sessions do not all put turn events on this bus (fabric's
                  brainstem session has written none since 2026-10-07), so
                  without it an active local session reads as stale. The
                  survey's numbers are measurements, not judgment: tmux's
                  last-output time and the footer classification.
    commits       {initiative id: epoch of the last commit in its session's repo}
    steward_files read_notes() output: {file stem: (note, mtime, problem)}

    LAST ACTIVITY IS EVIDENCE OF WORK, NEVER A FILE TIME (Daisy's review,
    2026-10-23). Plan and brief mtimes say when the Conductor last edited a
    note: the first live snapshot read 23 of 31 initiatives stale by them.
    The sources are the bus (that name's last activity on any runner, so a
    session that has ended still counts), this machine's survey, and commits.
    With none of them, last_activity_at is NULL, the notes say "no activity
    evidence", and the card is never called stale. Daisy's ruling (2026-10-23):
    never fake a date. Bosun's overview accepts null as "no activity evidence"
    since 16:16Z 2026-10-23; board v1 did not (see SERVER_NULL_ACTIVITY).
    """
    # Snoozed projects (stem-project), from the Activity's own fold.
    snoozed = {pid for pid, v in (getattr(activity, "lifecycle", None) or {}).items()
               if v.get("state") == "snoozed"}
    local = local or {}
    commits = commits or {}
    bus_last = {}
    for (_, name), last in activity.last.items():
        bus_last[name] = max(bus_last.get(name, 0), last["ts"])
    now = int(now)
    counts = {"clock_skew": 0, "dropped_ts": 0, "dropped_id": 0, "duplicate": 0,
              "unmapped_asks": 0, "dropped_hold": 0, "no_evidence": 0, "excerpt_dropped": 0,
              "session_dropped": 0, "session_dropped_by": {},
              "future_on_bus": getattr(activity, "future", 0)}

    def clamp(ts, what="clock_skew"):
        ts = as_ts(ts)
        if ts is None:
            counts["dropped_ts"] += 1
            return None
        if ts > now:
            counts[what] += 1
            return now
        return int(ts)

    aliases = {k: slug(v) for k, v in (holds_doc.get("aliases") or {}).items()}
    # THE PROJECT REGISTRY (the Conductor's, in the holds file): one canonical
    # id per real project, its owner, and the plan / session / ask-project
    # names that roll into it. Every name is mapped through it. A name it does
    # not list keeps its own lane and is reported in counts["unlisted"], so
    # the Conductor can add it; nothing is guessed. Bosun saw ~40 lanes when
    # session and steward names were used as projects.
    member_of, owner_of = {}, {}
    for pid, rec in (holds_doc.get("projects") or {}).items():
        cid = project_slug(pid)
        if not cid or not PROJECT_RE.match(cid):
            counts["bad_project"] = counts.get("bad_project", 0) + 1
            continue
        owner_of[cid] = (rec.get("owner") or "")[:OWNER_MAX]
        for name in [pid] + list(rec.get("members") or []):
            member_of.setdefault(str(name), cid)
    unlisted = set()

    def project_for(name):
        """(canonical project, registry owner or None) for a plan, session or
        ask-project name."""
        cid = member_of.get(name)
        if cid:
            return cid, owner_of.get(cid) or None
        unlisted.add(name)
        return project_slug(name), None

    # --- asks: open ones, oldest first; their own text is the only excerpt
    out_asks, ask_ids = [], set()
    for rec in sorted(asks.values(), key=lambda r: (as_ts(r.get("opened")) or 0, str(r.get("id")))):
        if rec.get("state") == C.ASK_RESOLVED:
            continue
        aid = str(rec.get("id") or "")
        if not ID_RE.match(aid):
            counts["dropped_id"] += 1
            continue
        if aid in ask_ids:
            counts["duplicate"] += 1
            continue
        opened = clamp(rec.get("opened"))
        if opened is None:
            continue
        ask_ids.add(aid)
        raw = slug(rec.get("project"))
        lane = project_for(raw)[0] if raw in member_of else project_for(aliases.get(raw, raw))[0]
        ask = {"ask_id": aid, "project": lane or "unknown",
               "opened_at": iso(opened), "_session": raw}
        excerpt = plain(rec.get("text"), CAPS["text_excerpt"])
        # ONE ASK CAN NEVER BLOCK THE BOARD. An excerpt that would still trip a
        # scan validate() runs is omitted and counted, never sent, and never
        # left to refuse the whole snapshot (2026-10-26: 8.5 days stale).
        if excerpt and string_problems(excerpt):
            counts["excerpt_dropped"] += 1
            excerpt = ""
        if excerpt:                 # an empty string is a server 400: omit it
            ask["text_excerpt"] = excerpt
        out_asks.append(ask)

    # --- sessions: what exists, with what it last did
    out_sessions, by_name, sess_ids = [], {}, set()
    for row in session_rows:
        runner, name = str(row.get("runner") or ""), str(row.get("name") or "")
        sid = slug(name) if runner == self_runner else slug("%s:%s" % (runner, name))
        if not ID_RE.match(sid) or not runner or not name:
            counts["dropped_id"] += 1
            continue
        # A name or host that trips a privacy rule drops THIS session, counted,
        # rather than letting validate() refuse the whole board: one lane named
        # like a serial froze the board for six hours.
        if string_problems(sid) or string_problems(slug(runner) or "unknown"):
            counts["session_dropped"] += 1
            where = slug(runner) or "unknown"
            where = "an unnamed runner" if string_problems(where) else where
            counts["session_dropped_by"][where] = counts["session_dropped_by"].get(where, 0) + 1
            continue
        if sid in sess_ids:
            counts["duplicate"] += 1
            continue
        sess_ids.add(sid)
        key = (runner, name)
        last = activity.health.get(key) or activity.last.get(key)
        state = last["state"] if last else str(row.get("state") or "unknown")
        since = last["ts"] if last else as_ts(row.get("ts"))
        surveyed = local.get(name) if runner == self_runner else None
        if surveyed and surveyed.get("pane"):
            state = surveyed["pane"]
            since = as_ts(surveyed.get("activity")) or since
        since = clamp(since) if since else None
        if not since:               # `since` is required by the server
            counts["dropped_ts"] += 1
            sess_ids.discard(sid)
            continue
        out_sessions.append({"name": sid, "host": slug(runner) or "unknown",
                             "state": plain(state, 32) or "unknown", "since": iso(since)})
        by_name.setdefault(name, []).append((runner != self_runner, sid, key))

    # --- dust: the holds file, then sessions idle past IDLE_DUST_HOURS
    dust, held = [], set()
    for h in holds_doc.get("holds") or []:
        since = parse_iso(h.get("since"))
        if h.get("kind") not in DUST_KINDS or not h.get("ref") or since is None:
            counts["dropped_hold"] += 1
            continue
        ref = plain(h["ref"], CAPS["ref"])
        held.add(ref)
        dust.append({"kind": h["kind"], "ref": ref, "since": iso(clamp(since))})
    for remote, sid, key in sorted(v for vs in by_name.values() for v in vs):
        last = activity.last.get(key)
        surveyed = None if remote else local.get(key[1])
        if surveyed and surveyed.get("pane"):
            # This machine's session: the survey is the truer clock (its
            # sessions do not all put turn events on the bus).
            act = as_ts(surveyed.get("activity"))
            idle_since = act if surveyed["pane"] in IDLE_PANES and act else None
        else:
            idle_since = last["ts"] if last and last["state"] in IDLE_STATES else None
        if idle_since and now - idle_since >= IDLE_DUST_HOURS * 3600 \
                and project_for(sid)[0] not in snoozed:           # a snoozed session is not dust
            dust.append({"kind": "idle_session", "ref": sid, "since": iso(clamp(idle_since))})

    # --- initiatives: one per plan, plus one per brief with no plan
    open_by = {}
    for a in out_asks:
        raw = a.pop("_session")
        open_by.setdefault(aliases.get(raw, raw), []).append(a["ask_id"])
    inits = []
    for iid in sorted(set(plans) | set(briefs)):
        if iid == "conductor" or not ID_RE.match(iid) or not PROJECT_RE.match(iid):
            counts["dropped_id"] += int(iid != "conductor")
            continue
        plan = plans.get(iid)
        times, evidence = [], []
        if iid in bus_last:
            times.append(bus_last[iid])
            evidence.append("bus")
        if as_ts(commits.get(iid)):
            times.append(commits[iid])
            evidence.append("commits")
        links, notes = [], []
        if plan:
            title = plain(plan.get("goal"), CAPS["title"], drop_quotes=True) or iid
            notes.append("autonomy: %s; on_deck: %d"
                         % (plan.get("session_autonomy") or "watch", len(plan.get("on_deck") or [])))
        else:
            title = iid
            notes.append("brief only, no plan file")
        # The initiative's session: this machine's by that name first, else the
        # only peer session by that name. Two peers with one name is no link.
        cands = sorted(by_name.get(iid, []))
        mine = cands[0] if cands and (not cands[0][0] or len(cands) == 1) else None
        health = None
        if mine:
            links.append({"kind": "session", "ref": mine[1]})
            surveyed = as_ts((local.get(iid) or {}).get("activity"))
            if not mine[0] and surveyed:        # 0 is the survey's "unknown"
                times.append(surveyed)
                evidence.append("survey")
            health = (activity.health.get(mine[2]) or {}).get("state")
        mine_asks = open_by.get(iid, [])
        links += [{"kind": "ask", "ref": aid} for aid in mine_asks]
        last_at = clamp(max(times)) if times else None
        if evidence:
            notes.append("activity from %s" % ", ".join(evidence))
        else:
            counts["no_evidence"] += 1
            notes.append("no activity evidence")
        blocked_by = []
        lane, lane_owner = project_for(iid)
        if iid in held:
            status = "held"
            notes.append("held per the holds file")
        elif lane in snoozed:
            # Snoozed: not stale, not waiting on its owner. Its asks stay
            # linked and listed; the overview files them under the shelf.
            status = "held"
            notes.append("snoozed (stem-project)")
        elif mine_asks:
            status, blocked_by = "waiting_on_owner", list(mine_asks)
        elif health in BLOCKED_HEALTH:
            status = "blocked"
            notes.append("session %s" % health)
        elif last_at is not None and now - last_at > STALE_DAYS * 86400:
            status = "stale"
        else:
            status = "moving"
        inits.append({"id": iid, "title": title, "project": lane,
                      "owner": lane_owner or iid[:OWNER_MAX],
                      "status": status,
                      "last_activity_at": iso(last_at) if last_at is not None else None,
                      "blocked_by": blocked_by, "links": links,
                      "notes": plain("; ".join(notes), CAPS["notes"])})
    counts["unmapped_asks"] = sum(len(v) for k, v in open_by.items()
                                  if k not in {i["id"] for i in inits})
    counts["unlisted"] = sorted(unlisted)

    # --- steward notes: one per project lane, the NEWEST of the owner's file
    #     (<state>/notes/<project>.md, written_at = mtime) and the owner's
    #     `steward-note` bus events (stem-note; written_at = the event ts, and
    #     mirrored from other machines, so a laptop owner needs no fabric file)
    lanes = {i["project"] for i in inits}
    counts.update({"notes_orphan": 0, "notes_bad": 0, "notes_empty": 0})
    candidates = []
    for stem, (note, mtime, problem) in sorted((steward_files or {}).items()):
        if problem:
            counts["notes_bad"] += 1
            continue
        candidates.append((note.get("project") or stem, mtime, note))
    for raw, rec in sorted((getattr(activity, "notes", None) or {}).items()):
        candidates.append((raw, rec["ts"], rec))
    best = {}
    for raw, when, note in candidates:
        lane = project_for(str(raw))[0]
        if lane not in lanes:
            counts["notes_orphan"] += 1
            continue
        take = plain(note.get("take"), NOTE_CAPS["take"])
        rec = plain(note.get("recommendation"), NOTE_CAPS["recommendation"])
        steward = plain(note.get("steward"), OWNER_MAX)
        written = clamp(when)
        if not (take or rec):
            counts["notes_empty"] += 1
            continue
        if not steward or written is None:
            counts["notes_bad"] += 1
            continue
        if lane in best and best[lane]["_t"] >= written:
            continue
        n = {"project": lane, "steward": steward, "written_at": iso(written), "_t": written}
        if take:
            n["take"] = take
        if rec:
            n["recommendation"] = rec
        best[lane] = n
    out_notes = []
    for lane in sorted(best)[:NOTE_LIMIT]:
        n = best[lane]
        del n["_t"]
        out_notes.append(n)

    snap = {"schema": SCHEMA, "version": int(version),
            "expected_every_minutes": int(expected_every), "generated_at": iso(now),
            "initiatives": inits, "asks": out_asks, "sessions": out_sessions, "dust": dust}
    if out_notes:
        snap["steward_notes"] = out_notes
    projects = lifecycle_block(holds_doc, getattr(activity, "lifecycle", None), clamp, counts)
    if projects:
        snap["projects"] = projects
    return snap, counts


def lifecycle_block(holds_doc, lifecycle, clamp=as_ts, counts=None):
    """The snapshot's `projects` array (project snooze, DESIGN-2026-11-04 §9
    Q1; Overview's board-schema.js reads it unchanged): one entry per registry
    project and per project the bus has a lifecycle line for, sorted by id.

    Each is {id, state, snoozable} plus `since` when the bus says when it last
    changed. Nothing else: no reason, no `by`, no text, so no field of it is
    anybody's prose. `state` is the newest project-snoozed / project-woken
    line's direction (Activity's own fold), and "active" when there is none.
    `snoozable` is the registry's flag, true unless the Conductor set false.
    `clamp` is build()'s: a ts past the snapshot's clock is counted and held
    to it, so `since` can never be refused as future."""
    # Ids are compared LOWERCASE (Daisy's P2), so a registry "Product" and a
    # bus "product" are one entry; the ids are emitted lowercase.
    reg = {str(k).lower(): v for k, v in ((holds_doc or {}).get("projects") or {}).items()}
    life = {str(k).lower(): v for k, v in (lifecycle or {}).items()}
    out = []
    for pid in sorted(set(reg) | set(life)):
        if not PROJECT_RE.match(pid):
            continue
        rec = {"id": pid, "state": (life.get(pid) or {}).get("state") or "active",
               "snoozable": (reg.get(pid) or {}).get("snoozable", True) is not False}
        if rec["state"] not in PROJECT_STATES:
            continue
        when = clamp((life.get(pid) or {}).get("ts"))
        if when is not None:
            rec["since"] = iso(when)
        out.append(rec)
    if counts is not None:
        counts["projects_dropped"] = max(0, len(out) - S_LIMITS["projects"])   # past the cap
    return out[:S_LIMITS["projects"]]


def _strings(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            for x in _strings(v, "%s.%s" % (path, k) if path else k):
                yield x
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            for x in _strings(v, "%s[%d]" % (path, i)):
                yield x
    elif isinstance(obj, str):
        yield path, obj


# ----- the server's ingest(), mirrored -----------------------------------------
#
# The overview refuses a snapshot for reasons this feed must know before it
# sends: Daisy's review found two that made EVERY PUT a 400 (a missing
# sessions[].since, an empty text_excerpt) while the feed's own check said
# "no refusals". This is overview server/board-schema.js ingest() (board v1,
# Bosun), rule for rule, minus the secret scan (validate() has its own,
# broader one). Its test vectors live in fixtures/board-v1/ and the selftest
# runs every one of them through this function.

S_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,63}\Z")
S_STRIP_ALL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e\u2060"
                         "\u2066-\u2069\ufeff\u2028\u2029\ud800-\udfff]")
S_STRIP_MULTI = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e"
                           "\u2060\u2066-\u2069\ufeff\u2028\u2029\ud800-\udfff]")
S_LIMITS = {"initiatives": 300, "asks": 500, "sessions": 100, "dust": 300,
            "links": 20, "blocked_by": 20, "projects": 200}
PROJECT_STATES = ("active", "snoozed")   # board-schema.js PROJECT_STATES
S_LINK_KINDS = ("ask", "session", "artifact", "pr", "branch")
S_AGE_FIELDS = {"age", "age_days", "age_minutes", "idle", "idle_days", "idle_for", "idle_minutes"}
S_FUTURE_MAX = 86400
# LEGACY WIRE VALUE: an early status name read back from old records and folded to the current one;
# never emitted (the selftest checks).
S_STATUS_ALIASES = {"waiting_on_craig": "waiting_on_owner"}
# Whether the overview accepts last_activity_at: null ("no activity evidence").
# Board v1 did not (board-schema.js required an ISO string). Bosun accepted null
# at 16:16Z on 2026-10-23 (overview 06d0df3, relayed by Daisy; missing or non-ISO is still a 400). If
# the overview in front of this feed predates that change, set False: a
# snapshot with a no-evidence card is then refused HERE, not sent to be a 400.
SERVER_NULL_ACTIVITY = True


def _s_key(k):
    return ".%s" % k if re.match(r"^[A-Za-z0-9_]{1,40}$", k) else "[?]"


_S_ISO_PARTS = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?"
                          r"(?:(Z)|([+-])(\d{2}):(\d{2}))$")


def _s_iso(v):
    """Epoch seconds for a server-acceptable ISO timestamp, else None. Parsed
    by hand: fromisoformat refuses the 7-9 fraction digits the server takes."""
    if not isinstance(v, str):
        return None
    m = _S_ISO_PARTS.match(v)
    if not m:
        return None
    y, mo, d, h, mi = (int(m.group(k)) for k in range(1, 6))
    sec = int(m.group(6) or 0)
    try:
        import datetime
        datetime.datetime(y, mo, d, h, mi, sec)     # range check only
    except ValueError:
        return None
    t = calendar.timegm((y, mo, d, h, mi, sec, 0, 0, 0))
    if m.group(9):
        off = (int(m.group(10)) * 60 + int(m.group(11))) * 60
        t -= off if m.group(9) == "+" else -off
    return t


def server_problems(doc, now):
    """[(path, rule)] the overview's ingest() would refuse `doc` with at
    receive time `now` (epoch seconds). Empty means accepted."""
    probs = []

    def bad(path, rule):
        probs.append((path, rule))

    def fields(v, path, required, optional=()):
        if not isinstance(v, dict):
            bad(path, "must be an object")
            return False
        allowed = set(required) | set(optional)
        for k in v:
            if k not in allowed:
                bad(path + _s_key(k), "age field" if k in S_AGE_FIELDS else "unknown field")
        for k in required:
            if k not in v:
                bad("%s.%s" % (path, k), "is required")
        return True

    def string(v, path, mx=None, rx=None, multi=False):
        if not isinstance(v, str):
            return bad(path, "must be a string")
        text = (S_STRIP_MULTI if multi else S_STRIP_ALL).sub("", v)
        if not text.strip():
            return bad(path, "is empty")
        if mx and len(text) > mx:
            return bad(path, "is longer than %d characters" % mx)
        if rx and not rx.match(text):
            return bad(path, "does not match the allowed pattern")
        return text

    def stamp(v, path):
        t = _s_iso(v)
        if t is None:
            return bad(path, "must be an ISO 8601 timestamp with a zone")
        if t - now > S_FUTURE_MAX:
            return bad(path, "is more than a day in the future")
        return t

    def lst(v, path, mx):
        if not isinstance(v, list):
            bad(path, "must be an array")
            return []
        if len(v) > mx:
            bad(path, "has more than %d entries" % mx)
            return []
        return v

    def unique(vals, path, key):
        seen = set()
        for i, x in enumerate(vals):
            if x is None:
                continue
            if x in seen:
                bad("%s[%d].%s" % (path, i, key), "duplicate id")
            seen.add(x)

    if not fields(doc, "$", ("schema", "version", "generated_at", "expected_every_minutes",
                             "initiatives"), ("asks", "sessions", "dust", "steward_notes", "projects")):
        return probs
    if doc.get("schema") != SCHEMA:
        bad("$.schema", "must be " + SCHEMA)
    v = doc.get("version")
    if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 2 ** 53 - 1:
        bad("$.version", "must be a positive integer")
    e = doc.get("expected_every_minutes")
    if isinstance(e, bool) or not isinstance(e, int) or not 1 <= e <= 1440:
        bad("$.expected_every_minutes", "must be an integer 1..1440")
    stamp(doc.get("generated_at"), "$.generated_at")
    ids = []
    for i, x in enumerate(lst(doc.get("initiatives"), "$.initiatives", S_LIMITS["initiatives"])):
        p = "$.initiatives[%d]" % i
        if not fields(x, p, ("id", "title", "project", "owner", "status", "last_activity_at"),
                      ("blocked_by", "links", "notes")):
            continue
        ids.append(string(x.get("id"), p + ".id", rx=S_ID_RE))
        string(x.get("title"), p + ".title", mx=120)
        string(x.get("project"), p + ".project", rx=PROJECT_RE)
        string(x.get("owner"), p + ".owner", mx=OWNER_MAX)
        if x.get("status") not in STATUSES and x.get("status") not in S_STATUS_ALIASES:
            bad(p + ".status", "must be one of " + ", ".join(STATUSES))
        if not (SERVER_NULL_ACTIVITY and x.get("last_activity_at") is None):
            stamp(x.get("last_activity_at"), p + ".last_activity_at")
        if "notes" in x:
            string(x.get("notes"), p + ".notes", mx=500, multi=True)
        if "blocked_by" in x:
            for j, r in enumerate(lst(x["blocked_by"], p + ".blocked_by", S_LIMITS["blocked_by"])):
                string(r, "%s.blocked_by[%d]" % (p, j), rx=S_ID_RE)
        if "links" in x:
            for j, ln in enumerate(lst(x["links"], p + ".links", S_LIMITS["links"])):
                lp = "%s.links[%d]" % (p, j)
                if not fields(ln, lp, ("kind", "ref")):
                    continue
                if ln.get("kind") not in S_LINK_KINDS:
                    bad(lp + ".kind", "must be one of " + ", ".join(S_LINK_KINDS))
                string(ln.get("ref"), lp + ".ref", mx=400)
    unique(ids, "$.initiatives", "id")
    if "asks" in doc:
        aids = []
        for i, x in enumerate(lst(doc["asks"], "$.asks", S_LIMITS["asks"])):
            p = "$.asks[%d]" % i
            if not fields(x, p, ("ask_id", "project", "opened_at"), ("text_excerpt",)):
                continue
            aids.append(string(x.get("ask_id"), p + ".ask_id", rx=S_ID_RE))
            string(x.get("project"), p + ".project", rx=PROJECT_RE)
            stamp(x.get("opened_at"), p + ".opened_at")
            if "text_excerpt" in x:
                string(x.get("text_excerpt"), p + ".text_excerpt", mx=300, multi=True)
        unique(aids, "$.asks", "ask_id")
    if "sessions" in doc:
        names = []
        for i, x in enumerate(lst(doc["sessions"], "$.sessions", S_LIMITS["sessions"])):
            p = "$.sessions[%d]" % i
            if not fields(x, p, ("name", "host", "state", "since")):
                continue
            names.append(string(x.get("name"), p + ".name", rx=S_ID_RE))
            string(x.get("host"), p + ".host", mx=64)
            string(x.get("state"), p + ".state", mx=32)
            stamp(x.get("since"), p + ".since")
        unique(names, "$.sessions", "name")
    if "steward_notes" in doc:
        # Bosun's steward_notes contract (overview 77a7d3c), additive to snapshot/1.
        projects = []
        for i, x in enumerate(lst(doc["steward_notes"], "$.steward_notes", NOTE_LIMIT)):
            p = "$.steward_notes[%d]" % i
            if not fields(x, p, ("project", "steward", "written_at"), ("take", "recommendation")):
                continue
            projects.append(string(x.get("project"), p + ".project", rx=PROJECT_RE))
            string(x.get("steward"), p + ".steward", mx=OWNER_MAX)
            stamp(x.get("written_at"), p + ".written_at")
            for k in ("take", "recommendation"):
                if k in x and x[k] is not None:
                    string(x[k], "%s.%s" % (p, k), mx=NOTE_CAPS[k], multi=True)
        unique(projects, "$.steward_notes", "project")
    if "projects" in doc:
        # Overview's lifecycle block (board-schema.js), additive to snapshot/1.
        ids = []
        for i, x in enumerate(lst(doc["projects"], "$.projects", S_LIMITS["projects"])):
            p = "$.projects[%d]" % i
            if not fields(x, p, ("id", "state"),
                          ("since", "by", "reason", "owner", "members", "aliases",
                           "open_asks", "snoozable", "suggestion")):
                continue
            ids.append(string(x.get("id"), p + ".id", rx=PROJECT_RE))
            if x.get("state") not in PROJECT_STATES:
                bad(p + ".state", "must be one of " + ", ".join(PROJECT_STATES))
            if "snoozable" in x and not isinstance(x["snoozable"], bool):
                bad(p + ".snoozable", "must be true or false")
            if x.get("since") is not None:
                stamp(x["since"], p + ".since")
        unique(ids, "$.projects", "id")
    if "dust" in doc:
        for i, x in enumerate(lst(doc["dust"], "$.dust", S_LIMITS["dust"])):
            p = "$.dust[%d]" % i
            if not fields(x, p, ("kind", "ref", "since")):
                continue
            if x.get("kind") not in DUST_KINDS:
                bad(p + ".kind", "must be one of " + ", ".join(DUST_KINDS))
            string(x.get("ref"), p + ".ref", mx=200)
            stamp(x.get("since"), p + ".since")
    return probs


def string_problems(s):
    """The rules one string trips, by name: invisible characters, a URL, or
    anything secret- or device-id-shaped. validate() runs it on every string,
    and build() on each ask excerpt so that one cannot refuse the snapshot."""
    out = []
    if _INVISIBLE.search(s):
        out.append("invisible")
    if "://" in s or URL_RE.search(s.replace("[link]", "")):
        out.append("url")
    out.extend("secret:" + rule for rule, r in SECRET_RULES if r.search(s))
    out.extend("device:" + rule for rule, r in DEVICE_RULES if r.search(s))
    return out


def validate(snap, now):
    """[(rule, field_path)] — empty means publishable. A refusal names a rule
    and a field and NEVER the text that tripped it (B9): this list goes to the
    log and the state file. The server's own rules come first."""
    errs = [("server", path) for path, _ in server_problems(snap, now)]
    if snap.get("schema") != SCHEMA:
        errs.append(("schema", "schema"))
    for k, cap in LIMITS.items():
        if len(snap.get(k) or []) > cap:
            errs.append(("limit", k))
    if len(json.dumps(snap).encode("utf-8")) > MAX_BYTES:
        errs.append(("size", ""))
    for sec, key in (("initiatives", "id"), ("asks", "ask_id"), ("sessions", "name")):
        ids = [x.get(key) for x in snap.get(sec) or []]
        for i, v in enumerate(ids):
            if not isinstance(v, str) or not ID_RE.match(v):
                errs.append(("id", "%s[%d].%s" % (sec, i, key)))
        if len(ids) != len(set(ids)):
            errs.append(("duplicate-id", sec))
    init_ids = {i["id"] for i in snap["initiatives"]}
    ask_ids = {a["ask_id"] for a in snap.get("asks") or []}
    sess_ids = {s["name"] for s in snap.get("sessions") or []}
    for n, it in enumerate(snap["initiatives"]):
        p = "initiatives[%d]" % n
        if it.get("status") not in STATUSES:
            errs.append(("status", p + ".status"))
        for j, b in enumerate(it.get("blocked_by") or []):
            if b not in (init_ids | ask_ids) or b == it["id"]:
                errs.append(("dangling", "%s.blocked_by[%d]" % (p, j)))
        for j, ln in enumerate(it.get("links") or []):
            ok = {"ask": ask_ids, "session": sess_ids}.get(ln.get("kind"))
            if ok is None or ln.get("ref") not in ok:
                errs.append(("dangling", "%s.links[%d]" % (p, j)))
        for f in ("title", "notes"):
            if len(it.get(f) or "") > CAPS[f]:
                errs.append(("cap", "%s.%s" % (p, f)))
            if QUOTED_RE.search(it.get(f) or ""):
                errs.append(("quoted", "%s.%s" % (p, f)))
    for n, a in enumerate(snap.get("asks") or []):
        if len(a.get("text_excerpt") or "") > CAPS["text_excerpt"]:
            errs.append(("cap", "asks[%d].text_excerpt" % n))
    for n, d in enumerate(snap.get("dust") or []):
        if d.get("kind") not in DUST_KINDS:
            errs.append(("dust-kind", "dust[%d].kind" % n))
    for path, s in _strings(snap):
        errs.extend((rule, path) for rule in string_problems(s))
        if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", s):
            ts = parse_iso(s)
            if ts is None or ts > now:
                errs.append(("timestamp", path))
    return errs


# ----- reading this machine's state ------------------------------------------

def read_plans(home):
    out = {}
    d = os.path.join(home, "plans")
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".yml"))
    except OSError:
        return out
    for n in names:
        sid = n[:-4]
        try:
            mtime = os.stat(os.path.join(d, n)).st_mtime
        except OSError:
            continue
        p = C.read_plan(sid)
        out[sid] = {"goal": p.get("goal"), "on_deck": p.get("on_deck"),
                    "session_autonomy": p.get("session_autonomy"), "mtime": mtime}
    return out


def read_briefs(home):
    """{id: mtime}. A brief's TEXT is never read: it is prose."""
    out = {}
    d = os.path.join(home, "briefs")
    try:
        for n in os.listdir(d):
            if n.endswith(".md"):
                out[n[:-3]] = os.stat(os.path.join(d, n)).st_mtime
    except OSError:
        pass
    return out


def parse_note(text):
    """({steward, project, take, recommendation}, problem) from one note file.

        ---
        steward: operator-b-commercial-steward
        project: willow-toolbox
        ---
        take: one paragraph, plain text
        recommendation: one line, plain text

    Bosun's contract with Daisy's four additions (2026-10-23): the owner writes
    the file and the feed copies it. The steward is SELF-ASSERTED, and the page
    labels it so. The recommendation is text only and never an action. Owners
    never paste text the operator typed; that is a charter rule this reader cannot
    check, so it is not claimed here. Nothing else in the file is read."""
    out = {"steward": "", "project": "", "take": "", "recommendation": ""}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return out, "no frontmatter"
    try:
        end = lines.index("---", 1)
    except ValueError:
        return out, "unterminated frontmatter"
    for line in lines[1:end]:
        m = re.match(r"^(steward|project):\s*(.*?)\s*$", line)
        if m:
            out[m.group(1)] = m.group(2).strip("\"'")
    key = None
    for line in lines[end + 1:]:
        m = re.match(r"^(take|recommendation):\s*(.*)$", line)
        if m:
            key = m.group(1)
            out[key] = m.group(2)
        elif key and line.strip():
            out[key] += " " + line.strip()      # a wrapped paragraph continues
        else:
            key = None
    return out, None


def read_notes(home):
    """{file stem: (note, mtime, problem)} from <home>/notes/*.md."""
    out = {}
    d = os.path.join(home, NOTES_DIR)
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".md"))
    except OSError:
        return out
    for n in names:
        path = os.path.join(d, n)
        # O_NONBLOCK, then fstat (Daisy's review of 6efdc9d): a FIFO or device
        # node named x.md would otherwise block this open, and with it the feed
        # thread, for ever. Anything not a regular file is a malformed note.
        if os.name == "nt" and os.path.islink(path):   # no O_NOFOLLOW there: a link is refused, not followed
            out[n[:-3]] = ({}, 0, "unreadable")
            continue
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            out[n[:-3]] = ({}, 0, "unreadable")
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                out[n[:-3]] = ({}, 0, "not a regular file")
                continue
            if os.name != "nt":          # Windows: no O_NONBLOCK was set, and set_blocking on a regular file is WinError 87
                os.set_blocking(fd, True)
            with os.fdopen(fd, encoding="utf-8", errors="replace") as f:
                fd = None
                text = f.read(64 * 1024)
        except OSError:
            out[n[:-3]] = ({}, 0, "unreadable")
            continue
        finally:
            if fd is not None:
                os.close(fd)
        note, problem = parse_note(text)
        out[n[:-3]] = (note, st.st_mtime, problem)
    return out


def read_holds(home):
    try:
        with open(os.path.join(home, HOLDS_FILE), encoding="utf-8") as f:
            return parse_holds(f.read())
    except OSError:
        return {"holds": [], "aliases": {}}, 0


def inputs_signature(home):
    """Names and mtimes of everything besides the bus that build() reads, so
    an edited plan, brief or holds file republishes without a bus event."""
    sig = []
    for sub in ("plans", "briefs", NOTES_DIR):
        d = os.path.join(home, sub)
        try:
            for n in sorted(os.listdir(d)):
                sig.append((sub, n, os.stat(os.path.join(d, n)).st_mtime_ns))
        except OSError:
            sig.append((sub, None, None))
    return tuple(sig)


# ----- config, token, state --------------------------------------------------

def config_path(home=None):
    return os.path.join(home or C.state_home(), CONFIG_FILE)


def token_path(home=None):
    return os.path.join(home or C.state_home(), TOKEN_FILE)


def state_path(home=None):
    return os.path.join(home or C.state_home(), STATE_FILE)


def check_url(url, board):
    """None if `url` is exactly https://<host>[:port]/api/boards/<board> (or
    http to loopback),
    else the reason. No userinfo, query or fragment: the token goes to this
    one route and nowhere else."""
    if not isinstance(board, str) or not BOARD_RE.match(board):
        return "board id"
    try:
        u = urllib.parse.urlsplit(url or "")
        u.port
    except ValueError:
        return "url does not parse"
    if u.scheme not in ("http", "https") or not u.hostname:
        return "url scheme/host"
    # Plain http only to this machine: the bearer must not cross a LAN in the
    # clear (Daisy's review, nit 11).
    if u.scheme == "http" and u.hostname not in ("127.0.0.1", "::1", "localhost"):
        return "url must be https unless it is loopback"
    if u.username or u.password or u.query or u.fragment:
        return "url carries userinfo, query or fragment"
    if u.path != "/api/boards/" + board:
        return "url path is not /api/boards/%s" % board
    return None


#: Test seam for load_config's Windows ACL read (_stem_winacl.trust_problem's runner).
_CONFIG_ACL_RUNNER = None


def load_config(home=None, env=None):
    """(config, reason_off). reason_off None means publish.

    THE CONFIG DECIDES WHERE THE BEARER GOES, so it is an operator trust file (the owner-only
    ruling, rule B): whoever can write it can point `url` at their own host and receive the
    token. It is opened without following a link, must be a regular file, and must pass the
    ONE trust test (_stem_winacl.trust_problem: POSIX owned by this user with no group/other
    write; Windows no write right for any principal but the owner, SYSTEM and Administrators,
    orphans included) BEFORE `enabled` is honoured, so the token is never read for a config
    anyone else could have written."""
    env = os.environ if env is None else env
    cfg = {"enabled": False, "url": "", "board": "conductor",
           "expected_every_minutes": EXPECTED_EVERY_MINUTES,
           "alert_after_hours": ALERT_AFTER_HOURS}
    if str(env.get("STEM_BOARD_FEED", "")).lower() in ("0", "off", "false", "no"):
        return cfg, "STEM_BOARD_FEED=off"
    path = config_path(home)
    if os.name == "nt" and os.path.islink(path):
        return cfg, "%s is a link" % CONFIG_FILE         # Windows has no O_NOFOLLOW
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        if os.path.islink(path):
            return cfg, "%s is a link" % CONFIG_FILE
        return cfg, "no %s" % CONFIG_FILE
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return cfg, "%s is not a regular file" % CONFIG_FILE
        import _stem_winacl as WACL
        why = WACL.trust_problem(st, path, runner=_CONFIG_ACL_RUNNER)
        if why:
            return cfg, "%s unsafe: %s" % (CONFIG_FILE, why)
        try:
            with os.fdopen(fd, encoding="utf-8") as f:
                fd = None
                raw = json.load(f)
        except OSError:
            return cfg, "%s unreadable" % CONFIG_FILE
        except ValueError:
            return cfg, "%s does not parse" % CONFIG_FILE
    finally:
        if fd is not None:
            os.close(fd)
    if not isinstance(raw, dict):
        return cfg, "%s is not an object" % CONFIG_FILE
    for k in cfg:
        if k in raw:
            cfg[k] = raw[k]
    if cfg["enabled"] is not True:
        return cfg, "enabled is not true"
    every = cfg["expected_every_minutes"]
    if isinstance(every, bool) or not isinstance(every, int) or not 2 <= every <= 1440:
        return cfg, "expected_every_minutes out of range"
    hours = cfg["alert_after_hours"]
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 168:
        return cfg, "alert_after_hours out of range"
    bad = check_url(cfg["url"], cfg["board"])
    if bad:
        return cfg, bad
    return cfg, None


#: Test seam for read_token's Windows ACL read (_stem_winacl.private_problem's runner).
_TOKEN_ACL_RUNNER = None


def read_token(home=None):
    """(value, reason). Refused unless the file is a regular file this user
    owns with no group or other bits: a readable token is a leaked one."""
    path = token_path(home)
    if os.name == "nt" and os.path.islink(path):
        # Windows has no O_NOFOLLOW: a link here would send whatever it points at as the bearer
        return "", "token file is a link"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return "", "no token file"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "", "token is not a regular file"
        if os.name == "posix" and (st.st_mode & 0o077 or st.st_uid != os.getuid()):
            return "", "token file mode is not 0600 or not ours"
        if os.name == "nt":
            # Windows: mode bits mean nothing; a bearer token is a secret, so its ACL is STRICT
            # owner-only by SID (the owner-only ruling, rule A), an unreadable ACL refusing
            import _stem_winacl as WACL
            if WACL.private_problem(st, path, nt=True, runner=_TOKEN_ACL_RUNNER):
                return "", "token file is not owner-only or not ours"
        with os.fdopen(fd, encoding="utf-8") as f:
            fd = None
            tok = f.read().strip()
    finally:
        if fd is not None:
            os.close(fd)
    if not tok or any(c.isspace() for c in tok):
        return "", "token file empty or malformed"
    return tok, None


#: Test seam for mint_token's Windows restrict (_stem_winacl.restrict).
_MINT_RESTRICT = None


def mint_token(home=None, rotate=False):
    """Write a new token 0600 from birth and return ITS SHA256 ONLY — the
    value that crosses to the overview's env (B13, F1). The value itself is
    never returned, printed or logged."""
    path = token_path(home)
    if not rotate and os.path.lexists(path):
        raise FileExistsError(path)
    # Written to a temp file that is 0600 from birth (mkstemp), then moved into
    # place: never a write through an existing name, so a symlink planted at
    # the token's path is replaced, not followed (Daisy's review, nit 10).
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".board-feed-token.")
    if os.name == "nt":
        # Windows: mkstemp's 0600 means nothing and the tmp INHERITS its folder's ACL. Owner-only
        # (restrict) BEFORE the token lands; FAIL CLOSED: no restrict, no token file at all.
        import _stem_winacl as WACL
        if not (_MINT_RESTRICT or WACL.restrict)(tmp):
            os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise OSError("could not make the board-feed token owner-only on Windows; no token was written")
    try:
        tok = secrets.token_urlsafe(32)
        with os.fdopen(fd, "w") as f:
            f.write(tok + "\n")
            f.flush()
            os.fsync(f.fileno())
        if rotate:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)          # fails if the name appeared meanwhile
            os.unlink(tmp)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()


def load_state(home=None):
    try:
        with open(state_path(home), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except (OSError, ValueError):
        pass
    return {}


def save_state(st, home=None):
    path = state_path(home)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".board-feed.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(st, f, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer, never followed: following it could carry the
    bearer to a host the config never named."""

    def redirect_request(self, *a, **kw):
        return None


# No proxy, whatever HTTP(S)_PROXY says: the bearer goes to the configured
# host and nowhere else (Daisy's review, nit 11).
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def put_snapshot(url, body, token, timeout=PUT_TIMEOUT):
    """(http_status, error_class). Never raises. The error is the exception's
    CLASS name only: no message, no response body, and so never the token."""
    req = urllib.request.Request(url, data=body, method="PUT", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + token})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # noqa: BLE001 - every failure is one logged class name
        return 0, type(e).__name__


# ----- commits: the other evidence of work -----------------------------------

COMMIT_TTL = 300.0      # seconds a repository's last-commit time is reused
COMMIT_TIMEOUT = 5.0


def last_commit(path, timeout=COMMIT_TIMEOUT):
    """Epoch of the newest commit on any local branch of the repo at `path`,
    or None. Read-only (`git log`), bounded, and never raises."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", path, "log", "-1", "--branches", "--format=%ct"],
                             capture_output=True, text=True, timeout=timeout,
                             env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return int(out.stdout.strip()) if out.returncode == 0 else None
    except ValueError:
        return None


class CommitTimes(object):
    """{initiative id: last commit} through the session's own working dir, as
    the bus last reported it. This machine's sessions only: a peer's path
    means nothing here. Cached per path for COMMIT_TTL."""

    def __init__(self, lookup=None):
        self.lookup = lookup or last_commit
        self.cache = {}         # path -> (checked_at, ts)

    def times(self, activity, names, self_runner, now):
        out = {}
        for name in names:
            path = activity.cwd.get((self_runner, name))
            if not path or not os.path.isdir(path):
                continue
            hit = self.cache.get(path)
            if hit is None or now - hit[0] >= COMMIT_TTL or now < hit[0]:
                hit = self.cache[path] = (now, self.lookup(path))
            if hit[1]:
                out[name] = hit[1]
        return out


# ----- the publisher ---------------------------------------------------------

class Feed(object):
    """Debounced, event-driven publisher. stemd runs `loop` in its own thread,
    so a slow or absent overview delays this thread and nothing else: the bus
    pump, the send queue and the survey never wait on a PUT (F3).

    THE CLOCK RULES (F4):
      * a trigger marks the board dirty; a dirty board publishes once DEBOUNCE
        has passed since the last attempt, so a burst of a hundred events is
        one PUT a minute at most;
      * a quiet board publishes every expected_every_minutes anyway, so the
        overview's staleness check means something;
      * a failed PUT backs off 60, 120, 240 ... BACKOFF_MAX seconds. Nothing is
        queued: the next attempt rebuilds from the current state, so the
        latest wins and a backlog cannot exist."""

    def __init__(self, asks_fn, sessions_fn, home=None, put=put_snapshot,
                 activity=None, log=None, env=None, local_fn=None, emit=None):
        self.asks_fn = asks_fn            # () -> fold_asks() records
        self.sessions_fn = sessions_fn    # () -> (rows, self_runner)
        self.local_fn = local_fn or dict  # () -> {name: {"activity", "pane"}}
        self.commits = CommitTimes()
        self.home = home
        self.put = put
        self.activity = activity or Activity()
        self.log = log or (lambda msg: sys.stderr.write("stemd: board-feed: %s\n" % msg))
        self.env = env
        self.emit = emit or C.append_event
        self.dirty = True
        self.sig = None
        self.last_attempt = None      # MONOTONIC time of the last attempt
        self.fails = 0
        self.off_reason = None
        self.errors = 0               # consecutive cycles that raised

    def _home(self):
        return self.home or C.state_home()

    def step(self, now, mono=None):
        """One cycle. Returns what it did: off | idle | wait | refused | ok | failed.

        `now` is the wall clock, for timestamps; `mono` is the monotonic clock,
        for the debounce, the floor and the backoff, so a wall-clock step can
        neither stall publishing nor burst it (Daisy's review, nit 9)."""
        mono = now if mono is None else mono
        self._cycle_mono = time.monotonic()
        cfg, off = load_config(self.home, self.env)
        if off:
            if off != self.off_reason:
                self.log("off (%s)" % off)
            self.off_reason = off
            return "off"
        if self.off_reason is not None:
            self.log("on: %s" % cfg["url"])
            self.off_reason, self.dirty = None, True
        rows, self_runner = self.sessions_fn()
        if self.activity.poll(self_runner, now):
            self.dirty = True
        sig = inputs_signature(self._home())
        if sig != self.sig:
            self.sig, self.dirty = sig, True
        floor = cfg["expected_every_minutes"] * 60.0
        if self.last_attempt is not None:
            gap = DEBOUNCE if not self.fails else min(DEBOUNCE * 2 ** self.fails, BACKOFF_MAX)
            since = mono - self.last_attempt
            if since < gap:
                return "wait"
            if not self.dirty and since < floor:
                return "idle"
        self.last_attempt = mono
        return self.publish(now, cfg, rows, self_runner)

    def build_now(self, now, rows, self_runner, version, every=EXPECTED_EVERY_MINUTES):
        home = self._home()
        holds_doc, _ = read_holds(home)
        plans, briefs = read_plans(home), read_briefs(home)
        commits = self.commits.times(self.activity, set(plans) | set(briefs), self_runner, now)
        asks, local, notes = self.asks_fn(), self.local_fn(), read_notes(home)
        # THE SNAPSHOT'S CLOCK IS READ AFTER ITS INPUTS (the Conductor's first
        # live PUT, 2026-10-23: clock_skew 3). A cold cycle folds the whole bus
        # for seconds after `now` was taken, so tmux activity stamped meanwhile
        # read as "future" and was clamped and counted. Advance `now` by the
        # monotonic time this cycle has spent, so clock_skew counts only real skew.
        start = getattr(self, "_cycle_mono", None)
        if start is not None:
            now = now + max(0.0, time.monotonic() - start)
        # The clock the snapshot was BUILT with, which is the one it must be
        # VALIDATED with: validating the advanced snapshot against the cycle's
        # earlier `now` refused it whenever the advance crossed a whole second
        # (falcon-f8f8465, 18:55Z 2026-10-23: 'timestamp@generated_at').
        self.snap_now = now
        return build(now, asks, rows, self_runner, self.activity,
                     plans, briefs, holds_doc, version, every,
                     local=local, commits=commits, steward_files=notes)

    def publish(self, now, cfg, rows, self_runner):
        state = load_state(self.home)
        prev = state.get("version")
        prev = prev if isinstance(prev, int) and not isinstance(prev, bool) else 0
        version = max(prev + 1, int(now))
        snap, counts = self.build_now(now, rows, self_runner, version, cfg["expected_every_minutes"])
        now = getattr(self, "snap_now", now)     # the clock the snapshot was built with
        errs = validate(snap, now)
        state.update({"last_attempt_at": int(now), "counts": counts})
        self._dropped(state, now, counts)
        if counts.get("unlisted") != getattr(self, "_unlisted", None):
            self._unlisted = counts.get("unlisted")
            if self._unlisted:
                self.log("names not in the project registry, each its own lane (add them "
                         "to briefs/conductor-holds.yml projects:): %s" % ", ".join(self._unlisted))
        if errs:
            self.fails += 1
            rules = sorted({"%s@%s" % e for e in errs})[:20]
            state.update({"last_result": "refused", "refused": rules})
            self._down(state, now, cfg)
            save_state(state, self.home)
            self.log("snapshot refused, not sent: %s" % ", ".join(rules))
            return "refused"
        token, why = read_token(self.home)
        if not token:
            self.fails += 1
            state.update({"last_result": "no-token", "refused": [why]})
            self._down(state, now, cfg)
            save_state(state, self.home)
            self.log("not sent: %s" % why)
            return "failed"
        # The version is spent BEFORE the PUT: if the overview stored it and
        # the answer was lost, resending the same number would be a 409.
        state["version"] = version
        save_state(state, self.home)
        status, err = self.put(cfg["url"], json.dumps(snap, sort_keys=True).encode("utf-8"), token)
        token = None
        ok = 200 <= status < 300
        state.update({"last_result": "ok" if ok else "failed", "last_status": status,
                      "last_error": err, "refused": []})
        if ok:
            state["last_ok_at"] = int(now)
            state.pop("failing_since", None)
            state.pop("alerted_at", None)
            self.fails, self.dirty = 0, False
        else:
            self._down(state, now, cfg)
            self.fails += 1
            self.log("PUT failed: %s (attempt %d, next in %ds)"
                     % (err or "HTTP %d" % status, self.fails,
                        min(DEBOUNCE * 2 ** self.fails, BACKOFF_MAX)))
        save_state(state, self.home)
        return "ok" if ok else "failed"

    def _down(self, state, now, cfg):
        """A cycle that did not publish. Once the board has gone
        `alert_after_hours` without a good publish, put ALERT_STATE on the bus,
        and again once a day while it stays down. It names the result and the
        rules, never the text. Until 2026-11-04 this was a log line in stemd's
        stderr, and the board sat stale for 8.5 days with nobody told."""
        now = int(now)
        since = state.get("failing_since")
        if not isinstance(since, int) or isinstance(since, bool) or since > now:
            ok_at = state.get("last_ok_at")
            since = ok_at if isinstance(ok_at, int) and not isinstance(ok_at, bool) \
                and ok_at <= now else now
            state["failing_since"] = since
        if now - since < cfg["alert_after_hours"] * 3600:
            return
        last = state.get("alerted_at")
        if isinstance(last, int) and not isinstance(last, bool) and 0 <= now - last < ALERT_REPEAT:
            return
        hours = (now - since) // 3600
        result = state.get("last_result") or "failed"
        if self.emit({"ts": now, "session": "conductor", "window": "", "state": ALERT_STATE,
                      "msg": "board feed has not published for %dh (%s)" % (hours, result),
                      "cwd": "", "ntype": "", "source": "board-feed", "last_msg": "",
                      "board_feed": {"result": result, "since": since, "hours": hours,
                                     "status": state.get("last_status"),
                                     "rules": list(state.get("refused") or [])[:20]}}):
            state["alerted_at"] = now
        self.log("%s: no publish for %dh (%s)" % (ALERT_STATE, hours, result))

    def _dropped(self, state, now, counts):
        """DROPPED_STATE when the per-runner drop counts appear or change, at
        most once per DROPPED_EVERY. A steady count says nothing again; a count
        that returns to zero is forgotten silently, so its return is news."""
        now = int(now)
        cur = {k: v for k, v in (counts.get("session_dropped_by") or {}).items() if v}
        if not cur:
            state["dropped_seen"] = {}
            return
        if cur == state.get("dropped_seen"):
            return
        last = state.get("dropped_alerted_at")
        if isinstance(last, int) and not isinstance(last, bool) and 0 <= now - last < DROPPED_EVERY:
            return
        total = sum(cur.values())
        msg = "board-feed: %d session%s dropped by privacy filter on %s" % (
            total, "" if total == 1 else "s", ", ".join(sorted(cur)))
        if self.emit({"ts": now, "session": "conductor", "window": "", "state": DROPPED_STATE,
                      "msg": msg, "cwd": "", "ntype": "", "source": "board-feed", "last_msg": "",
                      "board_feed": {"session_dropped": total, "runners": dict(sorted(cur.items()))}}):
            state["dropped_seen"], state["dropped_alerted_at"] = cur, now
        self.log(msg)

    def loop(self, stop, every=POLL_EVERY):
        while not stop.is_set():
            stop.wait(self.cycle(time.time(), time.monotonic(), every))

    def cycle(self, now, mono, every=POLL_EVERY):
        """One guarded step; returns how long to wait before the next. A cycle
        that raises (no bus, an unreadable state dir) backs off like a failed
        PUT and is logged once per run of failures, not every 2 s (nit 13)."""
        try:
            self.step(now, mono)
        except Exception as e:          # the feed must never take stemd down
            self.errors += 1
            if self.errors == 1:
                self.log("cycle failed: %s; backing off" % type(e).__name__)
            return min(every * 2 ** self.errors, BACKOFF_MAX)
        if self.errors:
            self.log("cycle recovered after %d failures" % self.errors)
        self.errors = 0
        return every
