"""_stem_request — ONE typed interaction request, folded over the stores that already exist.

An agent needs the operator's hands in one of five ways. Before this module each way
was a different thing in a different place; this names them as ONE kind set and
reads them back as ONE list, without adding a store:

  kind          backed by                        the operator's response
  ------------  -------------------------------  ---------------------------------
  answer        an ask   (`ask-opened`)          free text
  choose        a board decision (`decide` pin)  the index of one enumerated option
  approve       an ask carrying kind=approve     approve | deny
  live-control  an ask carrying kind=live-control  grant | deny
  enter-secret  an ask carrying kind=enter-secret  a RECEIPT that it was delivered —
                                                   never the value. See docs/INTERACTION-REQUESTS.md.

THERE IS NO FOURTH INBOX. `answer`, `approve`, `live-control` and `enter-secret`
are asks: the same `ask-opened` / `ask-resolved` lines, folded by the same
`fold_asks`, shown by `stem-ask --list` exactly as before — the only addition is
a `kind` (and, for two kinds, a `spec`) inside the `ask` payload, which
`fold_asks` ignores. `choose` IS a board decision, answered by the same
`board_answer_op`. A reader that has never heard of this module sees what it
always saw.

A RESPONSE IS THE OPERATOR'S, and the host that carries it (the overview) is the only
caller. `respond` is therefore a function here and a deliberately undocumented
verb on `stem-request`, not part of what an agent is told to use — `stem-board`
has no `answer` verb for the same reason. Be honest about what that is: a
convention with the same strength as the board's, not an enforcement. Anything
that can append to the bus can write these lines.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

KINDS = ("answer", "choose", "enter-secret", "approve", "live-control")
ASK_KINDS = ("answer", "enter-secret", "approve", "live-control", "choose")
# `choose` is ALSO ask-backed since 2026-11-10 (plan E2, the ruling S2): an
# operator-facing decision minted by `stem-ask --for <operator> --option ...` is an ask
# whose spec carries the options, so it keeps its PROJECT (a board decision is
# "(board)") and Overview can list it under that project's waiting-on section. A
# board `decide` is still a choose request with store "board", unchanged.
# Media for a card (ruling S2): https URLs on Overview's media allowlist, with
# no query, fragment or credentials. Overview is the authority and renders a
# non-allowlisted URL as no image; brainstem refuses the structural faults and
# WARNS on a host outside this list, which mirrors the home's. The list is read
# from STEM_MEDIA_HOSTS (space-separated hostnames) and is EMPTY by default, so
# every host warns until you name yours. One fleet's values:
# brainstem/examples/our-fleet/media-hosts.env.
MEDIA_HOSTS_DEFAULT = ""
MEDIA_HOSTS = tuple(h for h in (os.environ.get("STEM_MEDIA_HOSTS")
                                or MEDIA_HOSTS_DEFAULT).split() if h)
MEDIA_URL_MAX = 500
RESPONDED = "request-responded"
SOURCE = "stem-request"
# What each ask-backed kind may be answered with. `answer` is free text.
DECISIONS = {"approve": ("approve", "deny"), "live-control": ("grant", "deny")}
TEXT_MAX = 400
# WHAT THE REQUESTS FEED CARRIES (Overview Lap 2): the whole stored text.
# An ask or a board item is stored up to 2000 characters at mint; clipping it to
# 400 here cut questions mid-sentence on Overview ("... not a signed-i"), which
# the reviewers named a top complaint. Overview secret-scans what it receives.
FEED_TEXT_MAX = 2000
# Who asked, on a feed item: the same pattern Overview accepts (fbab812),
# so brainstem never publishes a value the other side would ignore.
FEED_BY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
BOARD_PROJECT = "(board)"
# CARD DISMISS (the security ruling of 2026-12-23; docs/INTERACTION-REQUESTS.md,
# "Dismiss / not needed"). Every card in the feed ends with the reserved option
# `dismiss` (C.DISMISS_LABEL). Answering it is a SIGNED answer like any click,
# taken only on the signed respond route: there is no unsigned way to dismiss.
# It resolves the ask with why=dismissed, verdict=no and never reads as a yes.
DISMISS_KEY = "dismiss"
RESERVED_REFUSAL = ("%r is reserved: every card already ends with it, as the operator's "
                    "dismissal" % C.DISMISS_LABEL)


PRIORITY_LEVELS = ("critical", "high", "normal", "low")
PRIORITY_BASES = ("external-deadline", "blocked-on-human", "failure", "advisory")
_DATE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$")


def make_priority(level=None, basis=None, due=None, waiting_on=None, asserted_by=""):
    """The contract's optional `priority` object, or None when no flag was
    given (the key is then OMITTED everywhere — never written as null).

    {level, basis, due?, waiting_on?, asserted_by} per priority.schema.json.
    `asserted_by` is the raising project, set by the TOOL: there is no flag for
    it, so a caller cannot claim to be someone else. Unknown level/basis, one
    of level/basis without the other, or a due without external-deadline is a
    ValueError — never silently dropped."""
    if not any((level, basis, due, waiting_on)):
        return None
    if not level or not basis:
        raise ValueError("--level and --basis go together")
    if level not in PRIORITY_LEVELS:
        raise ValueError("--level is one of %s" % ", ".join(PRIORITY_LEVELS))
    if basis not in PRIORITY_BASES:
        raise ValueError("--basis is one of %s" % ", ".join(PRIORITY_BASES))
    out = {"level": level, "basis": basis}
    if due:
        if basis != "external-deadline":
            raise ValueError("--due only means something with --basis external-deadline")
        if not _DATE.match(due):
            raise ValueError("--due must be an ISO 8601 date-time, e.g. 2026-10-21T09:00:00Z")
        out["due"] = due
    if waiting_on:
        out["waiting_on"] = _clean(waiting_on, 80)
    who = _clean(asserted_by or C.actor(), 40)
    if who:
        out["asserted_by"] = who
    return out


def _valid_priority(p):
    """A priority read back off the bus/board: only a well-formed one is passed on."""
    return (p if isinstance(p, dict) and p.get("level") in PRIORITY_LEVELS
            and p.get("basis") in PRIORITY_BASES else None)


def _clean(s, n=TEXT_MAX):
    return " ".join(str(s or "").split())[:n]


def _feed_unsafe(c):
    """A character a question never carries to a reader: every control (Cc: C0, DEL, C1 with the
    one-byte CSI), every format character (Cf: bidi embeddings, overrides and isolates, zero-width,
    BOM, soft hyphen, ...) and the line and paragraph separators U+2028/2029. The operator copies
    commands from these cards, so what they copy must be what they read. LF and TAB are kept."""
    import unicodedata
    return c not in "\n\t" and (unicodedata.category(c) in ("Cc", "Cf") or c in "\u2028\u2029")


def _shown(v):
    """`v` as a question shows it: a string without its _feed_unsafe characters, anything else as it
    is. For what is ASKED only (text, option labels, spec fields), never for an answer: a signed
    answer is checked exactly as it was signed. A string with none of them comes back unchanged,
    so the version of an ordinary question does not move."""
    return "".join(c for c in v if not _feed_unsafe(c)) if isinstance(v, str) else v


def _shown_text(s):
    """A question's text on ONE line, without its _feed_unsafe characters: how every
    question was served before `_clean_text`. Only verified_answer's fallback uses it."""
    return _clean(_shown(_clean(s, FEED_TEXT_MAX)), FEED_TEXT_MAX)


def _clean_text(s, n=FEED_TEXT_MAX):
    """A question's text as it is served, with its lines kept: CRLF and CR become LF, every
    _feed_unsafe character goes, trailing whitespace goes from each line, three or more
    newlines become two, outer blank lines go, and n characters at most. Inner spaces stay as
    written: a command's double space is part of the command (`HASH  /path`). Only the text
    has lines; every other field (summaries, names, spec values, the audit lines) is one line
    (`_clean`). What this returns is what an answer is signed over (`ask_sha256`), so a
    change here stops earlier answers from verifying."""
    t = str(s or "").replace("\r\n", "\n").replace("\r", "\n")
    t = "\n".join(line.rstrip() for line in _shown(t).split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t).strip("\n")
    return t[:n]


def bus_lines():
    """The lines every reader here folds: asks, and `request-responded` for
    _last_response. Streamed and filtered (C.ask_lines): this ran on every
    answer clicked in the overview, as a readlines() of the whole bus, inside
    stemd (2026-11-04)."""
    return C.ask_lines(extra=('"request-responded"',))


def media_url(url):
    """(url, warning) for a card image, or ValueError. https only; no
    credentials, query or fragment; a host outside MEDIA_HOSTS is a warning
    (Overview will show no image), not a refusal."""
    from urllib.parse import urlsplit
    u = (url or "").strip()
    if not u or len(u) > MEDIA_URL_MAX or any(c.isspace() or ord(c) < 32 for c in u):
        raise ValueError("an image is one https URL of at most %d characters" % MEDIA_URL_MAX)
    try:
        parts = urlsplit(u)
        port = parts.port
    except ValueError:
        raise ValueError("an image URL must parse")
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("an image URL must be https://host/...")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError("an image URL carries no credentials")
    if parts.query or parts.fragment or "?" in u or "#" in u:
        raise ValueError("an image URL carries no query or fragment")
    warn = "" if parts.hostname in MEDIA_HOSTS and port is None else \
        "%s is not on Overview's media allowlist (%s): the card will show no image" \
        % (parts.hostname, ", ".join(MEDIA_HOSTS) or "empty: set STEM_MEDIA_HOSTS")
    return u, warn


def card_spec(options=None, image=None, option_images=None):
    """The spec of an operator-facing card, validated: {options?, image?,
    option_images?}. Returns (spec, warnings). option_images is parallel to
    options; an empty string or "-" is a slot with no image (null)."""
    spec, warns = {}, []
    if options is not None:
        opts = C.board_options(options)
        if not (2 <= len(opts) <= C.BOARD_MAX_OPTIONS) or len(opts) != len(options) \
                or len(set(opts)) != len(opts):
            raise ValueError("a decision needs 2-%d distinct, non-empty options" % C.BOARD_MAX_OPTIONS)
        if C.reserved_option_in(opts) is not None:
            raise ValueError(RESERVED_REFUSAL)
        spec["options"] = opts
    if image:
        spec["image"], w = media_url(image)
        warns += [w] if w else []
    if option_images:
        if "options" not in spec:
            raise ValueError("--option-image needs --option")
        if len(option_images) > len(spec["options"]):
            raise ValueError("more --option-image than --option")
        imgs = []
        for x in option_images:
            if x in ("", "-", None):
                imgs.append(None)
                continue
            u, w = media_url(x)
            imgs.append(u)
            warns += [w] if w else []
        imgs += [None] * (len(spec["options"]) - len(imgs))
        if any(imgs):
            spec["option_images"] = imgs
    return spec, warns


# ----- a visual decision with no image ---------------------------------------
# A decision whose text links to a page and talks about pictures ("Screenshots side by side:
# https://...") was minted as a card with no image, so the operator had to leave the card to
# decide. Text only: no config, no network, and no notion of any client's host.
PICTURE_WORDS_RE = re.compile(
    r"\b(?:images?|screenshots?|pictures?|photos?|mock(?:up)?s?|renders?|thumbnails?"
    r"|sketch(?:es)?|side[\s-]+by[\s-]+side)\b", re.I)
LINK_HOST_RE = re.compile(r"\bhttps?://([^\s/?#<>\"'`()\[\]]+)", re.I)


def linked_picture_host(text):
    """The host of the first http(s) link in `text`, when the text also uses a
    picture word; else None. Every linked host counts: stem-ask knows no
    surface's host, so none is exempt."""
    if not PICTURE_WORDS_RE.search(text or ""):
        return None
    for m in LINK_HOST_RE.finditer(text):
        host = m.group(1).rsplit("@", 1)[-1]
        host = host.split(":")[0].lower().rstrip(".,;!")
        if host:
            return host
    return None


# The same id the tag and Overview's flags file use (review N3): one shape.
# \Z, not $: `$` also matches before a trailing newline, so "conductor\n" passed (review A10)
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")


def check_project(project):
    """A project id as Overview registers them (lowercase slug), or ValueError."""
    if not isinstance(project, str) or not PROJECT_RE.match(project):
        raise ValueError("--project must be a project id like harbor (lowercase "
                         "letters, digits, _ and -)")
    return project


def raise_ask_request(kind, project, text, spec=None, priority=None, by="", gated=None):
    """Mint an ask-backed request. Returns the ask id. The ONE write is the
    `ask-opened` line, exactly as `stem-ask` does it, with `kind`/`spec` added
    to the payload."""
    if kind not in ASK_KINDS:
        raise ValueError("%s is not an ask-backed kind (%s)" % (kind, ", ".join(ASK_KINDS)))
    if gated is not None and gated not in C.GATED_CLASSES:
        raise ValueError("%r is not a gated class (%s)" % (gated, ", ".join(C.GATED_CLASSES)))
    text = (text or "").strip()
    if not text:
        raise ValueError("a request needs the actual question — if you cannot "
                         "quote it, you do not have one")
    spec = dict(spec or {})
    if kind == "enter-secret":
        # NAME the secret and say where it goes; carry nothing else. There is
        # deliberately no field a value could ride in.
        if not _clean(spec.get("name"), 80) or not _clean(spec.get("sink"), 200):
            raise ValueError("enter-secret needs --name (what the secret is) and "
                             "--sink (where it is delivered), never the value")
        spec = {"name": _clean(spec["name"], 80), "sink": _clean(spec["sink"], 200)}
    elif kind == "live-control":
        if not _clean(spec.get("target"), 80) or not _clean(spec.get("action"), 200):
            raise ValueError("live-control needs --target (the session) and "
                             "--action (what the operator would be granting)")
        spec = {"target": _clean(spec["target"], 80), "action": _clean(spec["action"], 200)}
    elif kind == "choose":
        spec, _ = card_spec(spec.get("options"), spec.get("image"), spec.get("option_images"))
        if "options" not in spec:
            raise ValueError("an ask-backed choose needs its options")
    else:
        # answer: a free-text question may still carry a header image
        spec = card_spec(image=spec.get("image"))[0] if spec.get("image") else {}
    aid = C.new_ask_id()
    ev = C.ask_event(aid, C.ASK_OPEN, project, text)
    if by and by != project:
        # WHO minted it, when that is not the project it is filed under (a
        # steward filing for a project). Attribution only; nothing reads it as
        # authority.
        ev["ask"]["by"] = _clean(by, 64)
    ev["ask"]["kind"] = kind
    if gated:
        ev["ask"]["gated"] = gated
    if spec:
        ev["ask"]["spec"] = spec
    if priority:
        ev["ask"]["priority"] = priority
    if not C.append_event(ev):
        raise OSError("could not write the bus — the request was NOT raised")
    return aid


def raise_choose(question, options, priority=0, prio_obj=None):
    """A board decision. Returns the pin id. `priority` stays the board's
    integer, exactly as before; `prio_obj` is the contract object, stored
    beside it as `priority_obj` (the key `priority` is the integer's)."""
    opts = C.board_options(options)
    if not (2 <= len(opts) <= C.BOARD_MAX_OPTIONS):
        raise ValueError("choose needs 2-%d options" % C.BOARD_MAX_OPTIONS)
    if C.reserved_option_in(opts) is not None:
        raise ValueError(RESERVED_REFUSAL)
    question = (question or "").strip()
    if not question:
        raise ValueError("a decision needs the actual question — nothing to decide")
    pid = C.new_board_id()
    op = C.board_decide_op(pid, question, opts, priority)
    if prio_obj:
        op["priority_obj"] = prio_obj
    if not C.append_board(op):
        raise OSError("could not write the board — the decision was NOT posted")
    return pid


def _ask_meta(lines, meta=None):
    """{ask_id: (kind, spec, priority)} from each ask's opening line. Pass
    `meta` (an earlier result) to continue over appended lines."""
    meta = {} if meta is None else meta
    for line in lines:
        if not C.is_ask_line(line):
            continue
        ev = C.parse_event(line)
        if ev is None or ev.get("state") != C.ASK_OPEN:
            continue
        p = ev.get("ask")
        if isinstance(p, dict) and p.get("id") and p["id"] not in meta:
            k = p.get("kind")
            spec = p.get("spec")
            meta[p["id"]] = (k if k in ASK_KINDS else "answer",
                             spec if isinstance(spec, dict) else {},
                             _valid_priority(p.get("priority")))
    return meta


def collect(lines=None, board=None, asks=None, meta=None):
    """Every request waiting on the operator, as one list of dicts:
    {id, kind, store, project, text, opened, state, options?, spec?}.

    Open asks, plus open UNANSWERED board decisions. Oldest first, like the ask
    inbox. A fold over the two existing stores; nothing is remembered here.
    `asks` + `meta` are already-folded fold_asks() / _ask_meta() results
    (stemd's AskIndex), used instead of reading the bus."""
    if asks is None or meta is None:
        lines = bus_lines() if lines is None else lines
        asks, meta = C.fold_asks(lines), _ask_meta(lines)
    board = C.board_lines() if board is None else board
    out = []
    for r in C.open_asks(asks=asks):
        kind, spec, prio = meta.get(r["id"], ("answer", {}, None))
        spec = {k: _shown(v) for k, v in (spec or {}).items()}
        media = {k: spec.pop(k) for k in ("options", "image", "option_images") if k in spec}
        if kind == "choose":
            opts = media.get("options")
            if isinstance(opts, list):
                raw, opts = opts, [_shown(o) for o in opts]
                if len({str(o) for o in opts}) < len({str(o) for o in raw}):
                    opts = None      # labels that differed only by what is not shown: one signature would fit both
                media["options"] = opts
            if not (isinstance(opts, list) and 2 <= len(opts) <= C.BOARD_MAX_OPTIONS
                    and all(isinstance(o, str) and o for o in opts)
                    and C.reserved_option_in(opts) is None):
                # malformed, or an option that spells the reserved dismissal
                # (only a line written around stem-ask can carry one)
                kind = "answer"          # malformed: still an open question, never a dead card
                media.pop("options", None)
                media.pop("option_images", None)
        else:
            media.pop("options", None)
            media.pop("option_images", None)
        item = {"id": r["id"], "kind": kind, "store": "ask",
                "project": r["project"], "text": _clean_text(r["text"]),
                "opened": r.get("opened") or 0, "state": r["state"]}
        if C.ask_snoozed(r):
            item["snoozed_until"] = r["snoozed_until"]    # NOT in item_version
        if r.get("dismissal"):
            # an UNSIGNED dismissal was written for this open card: advisory only.
            # Shown, never acted on; NOT in item_version or the signed subset.
            item["dismissal"] = r["dismissal"]
        if kind == "choose":
            item["options"] = list(media["options"])
            oi = media.get("option_images")
            if isinstance(oi, list) and len(oi) == len(item["options"]):
                item["option_images"] = [x if isinstance(x, str) else None for x in oi]
        if isinstance(media.get("image"), str):
            item["image"] = media["image"]
        if spec:
            item["spec"] = spec
        if prio:
            item["priority"] = prio
        by = r.get("by")
        if isinstance(by, str) and by != r["project"] and FEED_BY_RE.match(by):
            item["by"] = by
        if r.get("origin"):
            item["origin"] = r["origin"]         # mirrored from that node: its answer would never travel back
        if r.get("gated"):
            item["gated"] = r["gated"]
        out.append(item)
    for r in C.fold_board(board).values():
        if not r["open"] or r["kind"] != C.BOARD_DECISION or r["choice"] is not None:
            continue
        labels = [_shown(o) for o in r["options"]]
        if len({str(o) for o in labels}) < len({str(o) for o in r["options"]}) or not all(labels):
            continue                 # labels that differ only by what is not shown, or show nothing
        if C.reserved_option_in(labels) is not None:
            # a decide line written around stem-board's refusal: never served as a
            # card whose own option looks like the operator's dismissal
            continue
        item = {"id": r["id"], "kind": "choose", "store": "board",
                "project": BOARD_PROJECT, "text": _clean_text(r["text"]),
                "opened": r.get("pinned") or 0, "state": "open",
                "options": labels, "board_int": r.get("priority") or 0}
        if _valid_priority(r.get("priority_obj")):
            item["priority"] = r["priority_obj"]
        out.append(item)
    out.sort(key=lambda r: (r["opened"], r["id"]))
    return out


def item_version(item):
    """The request's VERSION, as shown (review A3): a short hash of what the operator
    reads and answers: id, kind, text, spec and options. The board sends it back
    with the answer; a different value means the request changed under them. The
    text hashed is the served one (`_clean_text`), so two reads agree."""
    import hashlib
    doc = [item["id"], item["kind"], item.get("text") or "", item.get("spec") or {},
           list(item.get("options") or [])]
    if item.get("image") or item.get("option_images"):
        # what the operator sees includes the pictures; absent for every older item,
        # so their versions are unchanged
        doc.append([item.get("image") or "", list(item.get("option_images") or [])])
    if item.get("gated"):
        doc.append({"gated": item["gated"]})     # shown with the ask; absent, the version is what it was
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _origin_label(item):
    """The node a mirrored ask came from, as a name fit to show; "another machine" when it is not one."""
    o = item.get("origin")
    return o if isinstance(o, str) and FEED_BY_RE.match(o) else "another machine"


def public_item(item):
    """The wire shape shared by `stem-request list --json`, GET /api/requests and
    the daily report: {id, kind, store, project, text, opened (ISO), options?,
    spec?, by?, priority?, dismissal?, dismiss}; `dismissal` is "unverified" on
    an open card somebody wrote an unsigned dismissal for (advisory only); `dismiss` (the reserved final option's
    label) is always present and always last. `by` is who asked, present only when that differs
    from the filed project; Overview sends answers there (fbab812). Built from named keys, so a field added to the internal
    record is not published until someone decides it should be. `spec` for
    enter-secret is {name, sink} only — there is no field a value could be in.

    `priority` is the contract object when --level/--basis asserted one. A
    `choose` request with only the board's integer `--priority` emits that
    integer, unconverted, when it is non-zero (the home accepts either form,
    maps 0/absent to "no asserted priority" and >0 to high / blocked-on-human
    itself — the 2026-10-20 clarification). Brainstem never turns the
    integer into an object. Absent otherwise."""
    out = {"id": item["id"], "kind": item["kind"], "store": item["store"],
           "project": item["project"], "text": item["text"],
           "opened": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(item.get("opened") or 0)),
           "version": item_version(item)}
    if item.get("options"):
        out["options"] = list(item["options"])
    if item.get("image"):
        out["image"] = item["image"]
    if item.get("option_images"):
        out["option_images"] = list(item["option_images"])
    if item.get("spec"):
        out["spec"] = dict(item["spec"])
    if item.get("by"):
        out["by"] = item["by"]
    if item.get("origin"):
        out["origin"] = _origin_label(item)
    if item.get("gated"):
        out["gated"] = item["gated"]
    if item.get("snoozed_until"):
        out["snoozed_until"] = int(item["snoozed_until"])
    if item.get("priority"):
        out["priority"] = dict(item["priority"])
    elif item.get("board_int"):
        out["priority"] = item["board_int"]
    if item.get("dismissal"):
        # "unverified": somebody wrote an unsigned "dismissed" for this card. It is
        # still open and answerable; the operator's signed answer is the one taken.
        out["dismissal"] = item["dismissal"]
    # THE RESERVED FINAL OPTION, on every kind and always the LAST key: a UI
    # renders it after every other option (and after approve/deny, the text box,
    # or the delivered receipt) as a quiet secondary button. Answering it sends
    # `"dismiss": true`, signed. It is outside `version` and outside the signed
    # ask_sha256 subset (_stem_answersig.ASK_FIELDS), so every older answer still
    # verifies against the item it was signed over.
    out[DISMISS_KEY] = C.DISMISS_LABEL
    return out


def _operator_label():
    """The operator's name for a record's `by` (operator.json), or the neutral
    default when it is not configured: a label, never a grant of anything."""
    import _stem_operator as O
    return O.display_name()


def snooze_http(rid, body, lines=None, now=None, append=None):
    """POST /api/requests/<id>/snooze -> (status, json, event or None).

    CONTRACT-ask-snooze.md, accepted 2026-11-12. `until` is epoch
    seconds, now < until <= now + 14 d, or 0 to wake the ask now. Only the
    named key is read. The event is daemon-authored: template text and
    identifiers, never the question."""
    now = int(time.time() if now is None else now)
    if not isinstance(body, dict):
        return 422, {"error": "body must be an object"}, None
    until = body.get("until")
    if not isinstance(until, int) or isinstance(until, bool):
        return 422, {"error": "until (epoch seconds, an integer) is required"}, None
    lines = bus_lines() if lines is None else lines
    rec = C.fold_asks(lines).get(rid)
    if rec is None or not rec.get("text"):
        return 404, {"error": "unknown request"}, None   # never opened here
    if rec["state"] == C.ASK_RESOLVED:
        return 409, {"error": "already resolved elsewhere", "code": "answered"}, None
    current = C.ask_snoozed(rec, now)
    if until == 0:
        if not current:
            return 422, {"error": "the ask is not snoozed"}, None
    elif not now < until <= now + C.SNOOZE_MAX:
        return 422, {"error": "until must be after now and at most 14 days out",
                     "max": now + C.SNOOZE_MAX}, None
    elif until == current:
        return 200, {"ok": True, "id": rid, "snoozed_until": until, "replay": True}, None
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until)) if until else ""
    ev = {"ts": now, "session": rec.get("project") or "", "window": "",
          "state": C.ASK_SNOOZED,
          "msg": ("snoozed by the operator on Overview until %s" % when) if until
                 else "un-snoozed by the operator on Overview",
          "cwd": "", "ntype": "", "source": "stemd", "last_msg": "",
          "ask": {"id": rid, "until": until, "by": _operator_label(), "via": "overview"}}
    if not (append or C.append_event)(ev):
        return 503, {"error": "the bus could not be written"}, None
    return 200, {"ok": True, "id": rid, "snoozed_until": until}, ev


def eye_mark(attested):
    """What the text of an answer from the eye starts with on the bus, so whoever reads the prose alone sees it too."""
    gated = attested.get("gated")
    return "[eye:%s, input only, grant: no%s] " % (attested["eye_device"], ", gated: " + gated if gated else "")


def _responded_event(item, response, now=None, resolver="", version="", attested=None):
    req = {"id": item["id"], "kind": item["kind"], "response": response}
    if resolver:
        req["resolver"] = resolver
    if version:
        req["version"] = version
    if attested:
        req.update(attested)
    return {"ts": int(now or time.time()), "session": item["project"], "window": "",
            "state": RESPONDED,
            "msg": ("%s %s: %s" % (item["kind"], item["id"], response.get("summary", "")))[:400],
            "cwd": "", "ntype": "", "source": SOURCE, "last_msg": "",
            "request": req}


def dismiss_response():
    """The response record of a dismissal: no choice, decision, text or receipt."""
    return {"dismissed": True, "verdict": C.DISMISS_VERDICT, "summary": C.DISMISS_SUMMARY}


def respond(rid, *, choice=None, text=None, decision=None, delivered=False, dismiss=False,
            lines=None, board=None, resolver="", version="", attested=None):
    """Record the operator's response to request `rid` and return a one-line result.

    Writes the response back through the store that owns the request (resolve
    the ask / answer the decision) AND puts one `request-responded` line on the
    bus so the agent's side can read it. Raises ValueError on a response that
    does not fit the request's kind. A request already answered is a no-op: the
    first ruling is the ruling.

    `attested` is what respond_http() checked for a signed board answer (N5):
    {attest, answered_at, seq, ask_sha256, class}. It is written verbatim on
    the ask-resolved and request-responded lines, and the answer text is then
    stored byte for byte as signed, never collapsed (F4); only `summary` is
    cleaned for display.

    `dismiss=True` is the card's reserved option ("Dismiss / not needed"): it
    is taken ONLY with `attested` (a verified signature, respond_http), never
    on the unsigned host path, and with no other answer. It resolves the ask
    with why=dismissed, verdict=no (a board decision: the pin is taken down
    with no choice), and the asking session reads "dismissed (not needed)"."""
    if dismiss is not False:
        if dismiss is not True or attested is None:
            raise ValueError("a dismissal is only ever a signed answer (the respond route)")
        if choice is not None or text is not None or decision is not None or delivered:
            raise ValueError("a dismissal carries no other answer")
    items = {i["id"]: i for i in collect(lines, board)}
    item = items.get(rid)
    if item is None:
        raise ValueError("%s is not an open request (already answered, or never raised)" % rid)
    kind = item["kind"]
    if dismiss is True and item["store"] == "board":
        if not C.append_board(C.board_dismiss_op(rid)):
            raise OSError("could not write the board")
        resp = dismiss_response()
        C.append_event(_responded_event(item, resp, resolver=resolver, version=version,
                                        attested=dict(attested, outcome=C.DISMISS_OUTCOME)))
    elif dismiss is True:
        resp = dismiss_response()
        ev = C.ask_event(rid, C.ASK_RESOLVED, item["project"], C.DISMISS_SUMMARY)
        if resolver:
            ev["ask"]["resolver"] = resolver
        ev["ask"].update(attested)
        ev["ask"].update(outcome=C.DISMISS_OUTCOME, why=C.DISMISS_WHY,
                         verdict=C.DISMISS_VERDICT)
        if not C.append_event(ev):
            raise OSError("could not write the bus")
        C.append_event(_responded_event(item, resp, resolver=resolver, version=version,
                                        attested=dict(attested, outcome=C.DISMISS_OUTCOME)))
    elif kind == "choose" and item["store"] == "board":
        if choice is None or not (0 <= int(choice) < len(item["options"])):
            raise ValueError("choose needs --choice 0-%d" % (len(item["options"]) - 1))
        label = item["options"][int(choice)]
        if not C.append_board(C.board_answer_op(rid, int(choice))):
            raise OSError("could not write the board")
        C.append_event(C.board_answer_event(rid, item["text"], label, int(choice)))
        resp = {"choice": int(choice), "label": label, "summary": label}
        C.append_event(_responded_event(item, resp, resolver=resolver, version=version,
                                        attested=attested))
    else:
        if kind == "choose":                 # ask-backed: resolve the ask
            if choice is None or not (0 <= int(choice) < len(item["options"])):
                raise ValueError("choose needs --choice 0-%d" % (len(item["options"]) - 1))
            label = item["options"][int(choice)]
            resp = {"choice": int(choice), "label": label, "summary": label}
        elif kind == "enter-secret":
            # WRITE-ONLY. The value never reaches this function: there is no
            # parameter for it, and a text response to a secret request is
            # refused rather than quietly stored as if it were the receipt.
            if text or decision:
                raise ValueError("an enter-secret request takes a delivery receipt "
                                 "only — never a value, never text")
            if not delivered:
                raise ValueError("enter-secret is answered by --delivered once the "
                                 "value has reached its sink out of band")
            resp = {"delivered": True, "name": item["spec"].get("name", ""),
                    "sink": item["spec"].get("sink", ""), "summary": "delivered"}
        elif kind in DECISIONS:
            if decision not in DECISIONS[kind]:
                raise ValueError("%s is answered with %s" % (kind, " or ".join(DECISIONS[kind])))
            resp = {"decision": decision, "summary": decision}
            if item.get("spec"):
                resp["spec"] = item["spec"]
        else:
            if attested is None:
                text = _clean(text, 2000)
            elif not isinstance(text, str) or len(text) > 2000:
                raise ValueError("answer needs --text")
            if not (text or "").strip():
                raise ValueError("answer needs --text")
            resp = {"text": text, "summary": _clean(text, 120)}
        if attested and attested.get("via") == "eye-device":
            resp["summary"] = eye_mark(attested) + resp["summary"]
        why = resp["summary"]
        ev = C.ask_event(rid, C.ASK_RESOLVED, item["project"], why)
        if resolver:
            # WHO answered, as the answering path attests it: 'board:<login>'
            # from the overview (review R1), so a wake and the board can tell
            # the official path from anything else that wrote the bus.
            ev["ask"]["resolver"] = resolver
        if attested:
            # N5: the signed answer, verbatim, on the line a lane verifies
            # (verify_resolved). Field names follow Overview's respond body,
            # except the text: `ask.text` is what fold_asks shows as the
            # record's text, so the signed text is `answer_text`.
            ev["ask"].update(attested)
            ev["ask"]["outcome"] = "answered"
            if "choice" in resp:
                ev["ask"]["choice"] = resp["choice"]
                ev["ask"]["option_key"] = resp["label"]
            elif "decision" in resp:
                ev["ask"]["verb"] = resp["decision"]
            elif "text" in resp:
                ev["ask"]["answer_text"] = resp["text"]
        if not C.append_event(ev):
            raise OSError("could not write the bus")
        C.append_event(_responded_event(item, resp, resolver=resolver, version=version,
                                        attested=attested))
    return "%s %s -> %s" % (kind, rid, resp["summary"])


LOGIN_RE = re.compile(r"^[a-z0-9._-]{1,40}$")               # tight, or a 400
RESOLVER_RE = re.compile(r"^board:[a-z0-9._-]{1,40}$")
#: What an answer from the eye is stamped with, never the operator's own name: a reader that looks at the resolver
#: alone must not take it for the operator's word. No request can claim it; the door's check names the device.
EYE_RESOLVER = "eye:"


def _resolver(body):
    """The resolver this answer is stamped with, or None. The overview sends
    either `resolver` ('board:<label>', from its config) or `login`; both name
    the board, because this route is opened only by requests-respond-token
    (R1), the overview's credential. Nothing else can claim 'board:'."""
    r = body.get("resolver")
    if r is not None:
        return r if isinstance(r, str) and RESOLVER_RE.match(r) else None
    login = body.get("login")
    if isinstance(login, str) and LOGIN_RE.match(login):
        return "board:" + login
    return None


def _secret_in(text):
    """True if `text` looks like it carries a secret: the board feed's rules."""
    import _stem_boardfeed as F
    return any(r.search(text or "") for _, r in F.SECRET_RULES)


def _same_response(prev, kind, body):
    """Is `body` the same answer as the recorded response `prev`?"""
    if body.get(DISMISS_KEY) is True or prev.get("dismissed") is True:
        return body.get(DISMISS_KEY) is True and prev.get("dismissed") is True
    if kind == "choose":
        return prev.get("choice") == body.get("choice")
    if kind in DECISIONS:
        return prev.get("decision") == body.get("decision")
    t = body.get("text")
    return prev.get("text") in (t, _clean(t, 2000))


def _last_response(rid, lines):
    """The newest request-responded record for `rid`, or None."""
    found = None
    for line in lines:
        if RESPONDED not in line or rid not in line:
            continue
        ev = C.parse_event(line)
        req = ev.get("request") if ev else None
        if isinstance(req, dict) and req.get("id") == rid:
            found = req
    return found


# N5: Overview signs every board answer (docs/wire/ANSWER-SIGNING.md, Overview
# a8cc253). VALID_S is the spec's default lifetime of an unconsumed answer for a
# non-routine class (spec v1 section 2.1, B4), counted from answered_at (D6); no
# ask carries its own valid_s yet. ANSWER_SKEW_S is Overview's own refusal
# threshold: it does not sign while its clock and stemd's Date differ by more.
VALID_S = 604800
ANSWER_SKEW_S = 301


def _bad_attest(why):
    return 422, {"error": "the answer's signature was not accepted: " + why,
                 "code": "bad_attest"}


def _pin(keys):
    """The pin to verify against: `keys` when a selftest passes one, else the
    valid entries of the operator's answer-keys.json, re-read on change (C3)."""
    if keys is not None:
        return keys
    import _stem_operator as O
    return O.answer_keys()["keys"]


def _operator(op):
    import _stem_operator as O
    return O.operator() if op is None else op


def _check_attest(item, body, kw, resolver, keys=None, now=None, op=None, eye=None):
    """The N5 fields of a respond body, checked: the dict respond() writes,
    or (status, json). The ask's hash and the signed object are rebuilt here
    from the open request; nothing the sender says about them is trusted. The
    reasons are fixed phrases and nothing from the body is echoed. The one
    resolver taken is "board:<board_login>" from operator.json (`op` in
    selftests), and the signed `for` is its `name`."""
    import _stem_answersig as A
    import _stem_operator as O
    op = _operator(op)
    want = O.resolver_of(op)
    if want is None:
        return _bad_attest("the operator is not configured")
    if resolver != want:
        return _bad_attest("only %s answers are taken on this route" % want)
    pub = public_item(item)
    try:
        ours = A.ask_sha256(pub)
    except Exception:
        return _bad_attest("the ask cannot be hashed")
    theirs = body.get("ask_sha256")
    if isinstance(theirs, str) and theirs != ours:
        # the card the operator saw is not the ask as it stands: re-read, as for a version
        return 409, {"error": "the request changed since it was shown; re-read it",
                     "code": "version_changed"}
    att, at, seq = body.get("attest"), body.get("answered_at"), body.get("seq")
    if not isinstance(att, dict):
        return _bad_attest("no attest")
    if type(at) is not int or type(seq) is not int or seq < 1:
        return _bad_attest("answered_at and seq must be integers")
    now = int(time.time() if now is None else now)
    # Both bounds allow Overview's skew (review P2-1): it signs with its own
    # clock, up to 300 s from stemd's, and the signature binds the ask already.
    if at < (item.get("opened") or 0) - ANSWER_SKEW_S:
        return _bad_attest("answered before the ask was opened")
    if at > now + ANSWER_SKEW_S:
        return _bad_attest("answered_at is in the future")
    cls = item.get("class")
    if eye is not None:
        # THE EYE DOOR (SC-11): a device's WebAuthn assertion in place of the ed25519 attest, checked
        # by the door's verifier against the answer object rebuilt from `pub` here. Only the door
        # passes `eye`; on 7431 such an attest is "no ed25519 attest", as before.
        ok, why = eye.verify_answer(pub, att, at, seq, kw)
        if not ok:
            return _bad_attest(why)
        return dict({"attest": eye.recorded(att), "answered_at": at, "seq": seq, "ask_sha256": ours,
                     "class": cls if isinstance(cls, str) and A.CLASS_RE.match(cls) else "unclassified"},
                    **eye.marks(item))
    ok, why = A.verify_answer(pub, att, answered_at=at, seq=seq, keys=_pin(keys), now=now,
                              for_=op["name"], resolver=want, **kw)
    if not ok:
        return _bad_attest(why)
    return {"attest": {"alg": att["alg"], "kid": att["kid"], "sig": att["sig"]},
            "answered_at": at, "seq": seq, "ask_sha256": ours,
            "class": cls if isinstance(cls, str) and A.CLASS_RE.match(cls) else "unclassified"}


def _resolve_lines(rid, lines):
    """[(index, ask payload)] of every ask-resolved line for `rid`, in order."""
    out = []
    for i, line in enumerate(lines):
        if not C.is_ask_line(line) or rid not in line:
            continue
        ev = C.parse_event(line)
        if ev and ev.get("state") == C.ASK_RESOLVED and isinstance(ev.get("ask"), dict) \
                and ev["ask"].get("id") == rid:
            out.append((i, ev["ask"]))
    return out


#: What `stem-ask --verify` says for a verified dismissal, in place of the
#: choice / verb / text. A verified dismissal is the operator's signed "no": `stem-ask
#: --verify` exits 3 for it (0 is a verified answer), and it is never a yes, a GO or a grant.
DISMISSED_LINE = "dismissed by the operator (not needed), verdict no"


def is_dismissal(answer):
    """True for the `ask` payload of a dismissal line (verified_answer's 4th
    value). A caller that acts on a verified answer checks this first."""
    return C.claims_dismissal(answer)


def claimed_dismissal(rid, lines):
    """True when any ask-resolved line for `rid` CLAIMS a dismissal, signed or
    not. Used only where nothing verified, to say why; never as a no."""
    return any(is_dismissal(a) for _i, a in _resolve_lines(rid, list(lines)))


def verify_resolved(rid, lines=None, now=None, keys=None, op=None, eye_keys=None):
    """`stem-ask --verify ID`: (ok, line, notes). verified_answer() is the
    whole check and says which answer line verified; this is its first three.
    An answer a device signed through the eye door verifies here too, against
    answer-keys.json's es256 keys (`eye_keys` in selftests)."""
    return verified_answer(rid, lines, now, keys, op=op, allow_eye=True, eye_keys=eye_keys)[:3]


def _eye_pin(eye_keys, keys):
    """The es256 device keys to verify an eye answer against: `eye_keys` when given; none when a
    selftest pinned only ed25519 `keys`; else answer-keys.json's (device denial applied)."""
    if eye_keys is not None:
        return eye_keys
    if keys is not None:
        return {}
    import _stem_operator as O
    return O.answer_keys().get("es256") or {}


def verified_answer(rid, lines=None, now=None, keys=None, lapse=True, op=None, allow_eye=False,
                    eye_keys=None):
    """(ok, line, notes, answer): verify_resolved, plus the `ask` payload of
    the answer line that verified (None when none did, or {input_only, eye_device, assurance} when what was found is
    an answer from the eye that is input and no approval).

    `lapse=False` is for a RECORD of what the operator said (the RFC-S3 grant fold,
    `_stem_grant`), not for a GO: the signature, the key's status in the pin
    NOW and the opened bound are all still checked, and only the VALID_S
    freshness rule is skipped, because a grant does not stop having been
    signed after a week. A GO still uses verify_resolved, which keeps it.

    ok only for a valid, first, unexpired answer from the operator's resolver
    ("board:<board_login>", operator.json), checked against the pin in
    answer-keys.json NOW (F6, re-read on change), so a revoked kid fails here
    even on an answer stemd took. No safe operator.json: nothing verifies.
    `keys` and `op` are for selftests.

    Spec v1 section 2.2 (E7-1, F5): the answer is the FIRST ask-resolved for the
    id whose attest verifies. Earlier lines that do not verify are ignored and
    counted, so for THIS check an unsigned line written first does not hide a
    signed answer after it. (It still closes the ask: the respond route then
    answers the operator 409 `answered` and records nothing, which only Overview's
    cross-check of unapplied closes surfaces; review P2-3.) Later lines are
    ignored and counted, even ones that verify. Until the applied-signature
    check (D8a) exists, a superseded seq written first also verifies here
    (P2-2), so a non-routine GO must not rest on this alone.
    Each candidate is checked against the ask as it stood before any resolve
    line for the id: the same fold the respond route checked.

    This is evidence that the operator answered. It is not a claim: claiming a GO
    (ask-consumed, the C7 journal) and the applied-signature check with
    Overview (D8a) are separate steps."""
    import _stem_answersig as A
    import _stem_operator as O
    lines = bus_lines() if lines is None else list(lines)
    now = int(time.time() if now is None else now)
    found = _resolve_lines(rid, lines)
    if not found:
        return False, "%s has no answer on the bus" % rid, [], None
    op = _operator(op)
    want = O.resolver_of(op)
    if want is None:
        return False, "%s: the operator is not configured (operator.json: %s)" % (
            rid, op.get("status")), [], None
    given, keys = keys, _pin(keys)       # _eye_pin asks what the CALLER pinned, not what was read here
    skip = {i for i, _ in found}
    bad, mere = 0, None
    # CARD DISMISS (the security re-read of the follow-ups): an UNVERIFIED
    # dismissal (unsigned, or a signature that does not verify) is advisory and is
    # skipped like any line that does not verify, so a later SIGNED answer or
    # signed dismissal is the one taken; no session can veto the operator's
    # answer by dismissing first. A VERIFIED dismissal is final by the rule
    # above: it is the first line that verifies, and nothing after it is taken.
    for n, (i, a) in enumerate(found):
        silent = A.is_silent_attest(a.get("attest"))
        eyes = silent or A.is_device_attest(a.get("attest"))
        named = EYE_RESOLVER + str(a.get("eye_device")) if eyes else want
        if a.get("resolver") != named:
            bad += 1
            continue
        prior = [l for j, l in enumerate(lines[:i]) if j not in skip]
        item = {x["id"]: x for x in collect(prior, board=[])}.get(rid)
        if item is None:
            bad += 1
            continue
        kw = {}
        if C.claims_dismissal(a):
            # the reserved option: verified as a signed DISMISSAL, never as an answer
            kw["dismiss"] = True
        if "choice" in a:
            kw["choice"] = a["choice"]
        if "verb" in a:
            kw["decision"] = a["verb"]
        if "answer_text" in a:
            kw["text"] = a["answer_text"]
        at, seq = a.get("answered_at"), a.get("seq")
        pub = public_item(item)
        via = ""
        if eyes:
            # an eye door answer: only for `stem-ask --verify`, never for the grant fold (a click
            # key's answer is never a typed-words grant), against the es256 device keys, and only for
            # the kinds the eye may answer (S-2: never free text, never a grant)
            if not allow_eye or type(at) is not int:
                bad += 1
                continue
            if silent or item.get("gated"):
                # INPUT, NEVER AN APPROVAL (the silent-answers ruling): the silent key proves no person, and a gated
                # ask is granted in typed words only. Said by name, so nobody takes it for a bad signature.
                name = a.get("eye_device")
                mere = mere or {"input_only": True, "assurance": "device" if silent else "click",
                                "eye_device": name if isinstance(name, str) and FEED_BY_RE.match(name) else "?"}
                bad += 1
                continue
            pin = _eye_pin(eye_keys, given)
            ok, why = A.verify_device_answer(pub, a, kw, pin)
            if ok:
                via = ", via eye device %s, assurance click" % pin[why]["label"]
                a = dict(a, eye_device=pin[why]["label"], assurance="click")
        else:
            ok, why = A.verify_answer(pub, a.get("attest"), answered_at=at, seq=seq, keys=keys,
                                      now=now, for_=op["name"], resolver=want, **kw)
        if ok and "ask_sha256" in a:
            # the hash written beside it must be the one just rebuilt
            ok = a["ask_sha256"] == A.ask_sha256(pub)
        if not ok:
            # S1: an answer signed when questions were still served on one line was signed over
            # `_shown_text` of the SAME stored ask. Rebuild that text and check once more, for an ask
            # opened before the operator's `s1_fallback_before` only (operator.json; unset or invalid
            # is 0, so never). Any other text still fails, hidden characters included, and an eye
            # device's answer or a board decision (not in fold_asks) gets no second check.
            raw = ""
            if not eyes and (item.get("opened") or 0) < (op.get(O.FALLBACK_KEY) or 0):
                raw = (C.fold_asks(prior).get(rid) or {}).get("text") or ""
            flat = _shown_text(raw)
            if flat and flat != pub["text"]:
                old = dict(pub, text=flat, version=item_version(dict(item, text=flat)))
                ok, why = A.verify_answer(old, a.get("attest"), answered_at=at, seq=seq, keys=keys,
                                          now=now, for_=op["name"], resolver=want, **kw)
                if ok and "ask_sha256" in a:
                    ok = a["ask_sha256"] == A.ask_sha256(old)
        if not ok or at < (item.get("opened") or 0) - ANSWER_SKEW_S:
            bad += 1
            continue
        notes = []
        if bad:
            notes.append("ignored %d earlier answer line(s) that do not verify" % bad)
        if len(found) > n + 1:
            notes.append("ignored %d later answer line(s)" % (len(found) - n - 1))
        lapses = at + VALID_S
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
        if lapse and now > lapses:
            return False, "%s: the answer of %s lapsed after %d days" % (
                rid, when, VALID_S // 86400), notes, None
        what = (DISMISSED_LINE if kw.get("dismiss") else
                "choice %d" % a["choice"] if "choice" in kw else
                "%s" % a["verb"] if "verb" in kw else "text")
        return True, "%s verified: %s, %s, kid %s, seq %d, answered %s, lapses %s%s" % (
            rid, what, named, why, seq, when,
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(lapses)), via), notes, a
    if mere:
        return False, "%s: answered through an eye device: input only, not an approval" % rid, [], mere
    if any(C.claims_dismissal(a) for _i, a in found):
        return False, ("%s: no answer line verifies (%d checked); a dismissal among them is "
                       "unverified, advisory only" % (rid, len(found))), [], None
    return False, "%s: no answer line verifies (%d checked)" % (rid, len(found)), [], None


def decided_attests(lines):
    """{id: {resolver, attest?}} for /api/decided (F7), from the FIRST closing
    line per id: ask-resolved for an ask, request-responded for a board
    decision. Reported as written; Overview's cross-check judges them. A
    request-responded record counts only for an id with no ask-resolved line,
    so an ask whose first close is unsigned never borrows the route's attest
    (review P2-6)."""
    asks, board = {}, {}
    for line in lines:
        if C.is_ask_line(line) and '"ask-resolved"' in line:
            ev = C.parse_event(line)
            a = ev.get("ask") if ev and ev.get("state") == C.ASK_RESOLVED else None
            # an unsigned dismissal closed nothing (advisory): never the first close
            if isinstance(a, dict) and a.get("id") and a["id"] not in asks \
                    and not C.advisory_dismissal(a):
                asks[a["id"]] = a
        elif RESPONDED in line:
            ev = C.parse_event(line)
            r = ev.get("request") if ev else None
            if isinstance(r, dict) and r.get("id") and r["id"] not in board:
                board[r["id"]] = r
    out = {}
    for src in ({k: v for k, v in board.items() if k not in asks}, asks):
        for rid, a in src.items():
            rec = {}
            if isinstance(a.get("resolver"), str):
                rec["resolver"] = a["resolver"]
            att = a.get("attest")
            if isinstance(att, dict):
                rec["attest"] = {k: att[k] for k in ("alg", "kid", "sig") if isinstance(att.get(k), str)}
            if rec:
                out[rid] = rec
    return out


def annotate_decided(items, lines, keys=None, op=None):
    """/api/decided items with `resolver` and `attest` where a line has them.

    A DISMISSED item is labelled by a real signature check (review follow-up
    on card dismiss): `dismissal` is "verified" only when its close verifies
    as the operator's signed dismissal, else "unverified". `keys` and `op`
    are for selftests."""
    found = decided_attests(lines)
    out = [dict(d, **found[d["id"]]) if d.get("id") in found else d for d in items]
    for n, d in enumerate(out):
        if d.get("why") == C.DISMISS_WHY and isinstance(d.get("id"), str):
            d = out[n] = dict(d)
            mine = [line for line in lines if d["id"] in line]
            ok, _l, _n, ans = verified_answer(d["id"], mine, keys=keys, lapse=False, op=op)
            d["dismissal"] = (C.DISMISSAL_VERIFIED if ok and is_dismissal(ans)
                              else C.DISMISSAL_UNVERIFIED)
            if ok and not is_dismissal(ans):
                # a signature-bearing dismissal that does not verify, superseded by
                # the operator's later SIGNED answer: that answer is the ruling, so
                # the item is not shown as a no
                d.pop("why", None)
                d.pop("verdict", None)
    return out


def respond_http(rid, body, lines=None, board=None, keys=None, now=None, op=None, eye=None):
    """POST /api/requests/<id>/respond, as (status, json). Every check that can
    fail is here so stemd's handler is a thin shell and the selftest needs no
    socket.

      503  answering is not configured, checked FIRST (stemd has already passed
           the host gate and the respond token, review C4):
             operator_not_configured   operator.json absent, unsafe or malformed
             answering_not_configured  answer-keys.json holds no valid active key
      404  no such request, ever
      409  with a distinct `code` the overview shows the operator (review C2):
             version_changed   the request changed since it was shown; re-read it
             different_answer  it was answered on this route, with another answer
             answered          it was resolved some other way (terminal, agent)
             asked-elsewhere   a peer machine asked it (`origin` names it); an answer here closes only this copy
      200  ok; ALSO for an exact replay of the answer already recorded (the same
           version, login and answer): a double submit is idempotent (A3)
      422  bad shape, kind mismatch, no attested login, a secret-shaped text,
           or enter-secret answered: ALWAYS, a secret request is closed only by
           the LAN-direct form via `respond --delivered`, or dismissed
           ("dismiss": true, signed, with no text and no receipt)

    THE RESERVED OPTION (card dismiss): a body with `"dismiss": true` and no
    choice, decision, text or receipt is the operator's "Dismiss / not needed".
    It is checked exactly like any answer (resolver, version, kind, and a
    signature over outcome "dismissed"), and an unsigned one is 422 bad_attest.

    The body must carry `version` (from GET /api/requests) and either
    `resolver` ('board:<label>') or `login` (stamped as 'board:<login>').
    Nothing from `body` is logged or echoed back.

    N5: every answer here is a board answer, so it must also carry Overview's
    signature: {attest, answered_at, seq} (and ask_sha256, class, option_key,
    as sent). Only the operator's resolver, "board:<board_login>" from
    operator.json, is taken. A body that does not verify against the pin in
    answer-keys.json is 422 `bad_attest`; an ask_sha256 that is not the open
    ask's is 409 `version_changed`. `keys`, `op` and `now` are for selftests."""
    import _stem_operator as O
    op = _operator(op)
    # `eye` is the eye door's check (_stem_eyewrite, SC-11) and only the door passes it: the answer
    # is then verified as a device's WebAuthn assertion instead of an ed25519 attest, answering is
    # configured by that device key, and enter-secret is 400 `secret-not-here`. Every other check,
    # and the record, are this route's own.
    closed = O.answering_refusal(op=op, keys=keys if eye is None else eye.pin())
    if closed:
        return closed
    lines = bus_lines() if lines is None else lines
    board = C.board_lines() if board is None else board
    known = set(_ask_meta(lines)) | set(C.fold_board(board))
    if rid not in known:
        return 404, {"error": "unknown request"}
    if not isinstance(body, dict):
        return 422, {"error": "body must be an object"}
    dismissing = DISMISS_KEY in body
    if dismissing:
        # THE RESERVED OPTION: exactly `"dismiss": true`, and no answer beside it.
        # Every check below (resolver, version, kind, signature) still applies.
        if body[DISMISS_KEY] is not True:
            return 422, {"error": "dismiss must be true"}
        if any(k in body for k in ("choice", "decision", "text", "delivered", "option_key")):
            return 422, {"error": "a dismissal carries no other answer"}
    meta = _ask_meta(lines).get(rid)
    if meta and meta[0] == "enter-secret" and eye is not None:
        # a device answers no secret request and dismisses none either
        return 400, {"error": "a secret is never entered through the eye", "code": "secret-not-here"}
    if meta and meta[0] == "enter-secret" and not dismissing:
        # A secret request may be DISMISSED here (signed, carrying no value at
        # all: no text, no receipt), and never answered here.
        return 422, {"error": "a secret is never entered over this route"}
    resolver, version = _resolver(body), body.get("version")
    if resolver is None:
        return 400, {"error": "resolver 'board:<label>' or login, [a-z0-9._-]{1,40}, is required",
                     "code": "bad_resolver"}
    if not isinstance(version, str) or not version:
        return 422, {"error": "version (from GET /api/requests) is required"}
    by = resolver if eye is None else EYE_RESOLVER + eye.device      # whom the lines name
    item = {i["id"]: i for i in collect(lines, board)}.get(rid)
    if item is None:
        prev = _last_response(rid, lines)
        if (prev and prev.get("version") == version and prev.get("resolver") == by
                and _same_response(prev.get("response") or {}, prev.get("kind"), body)
                and (eye is None or (isinstance(body.get("attest"), dict)
                                     and prev.get("attest") == eye.recorded(body["attest"])))):
            # through the eye door a replay is idempotent only for the very assertion already
            # recorded: anything else has not been verified, and says nothing (S-1)
            return 200, {"ok": True, "id": rid, "replay": True}
        if prev:
            return 409, {"error": "already answered, differently", "code": "different_answer"}
        return 409, {"error": "already resolved elsewhere", "code": "answered"}
    if version != item_version(item):
        return 409, {"error": "the request changed since it was shown; re-read it",
                     "code": "version_changed"}
    if body.get("kind") != item["kind"]:
        return 422, {"error": "kind does not match the request"}
    if eye is not None and (item["kind"] not in eye.kinds or item["store"] != "ask"):
        # S-2: a device's click never answers a free-text ask or a live-control grant. Nor a board decision: that
        # click is read as the operator's ruling, and its record has nowhere to say "input only"
        return 422, {"error": "this ask is not answered through the eye", "code": "kind-not-for-eye"}
    if eye is not None and eye.signed_gated is not None and eye.signed_gated != (item.get("gated") or ""):
        return 409, {"error": "the request changed since it was shown; re-read it", "code": "version_changed"}
    kind, kw = item["kind"], {}
    if dismissing:
        kw["dismiss"] = True             # any kind, enter-secret included: no value rides it
    elif kind == "enter-secret":
        return 422, {"error": "a secret is never entered over this route"}
    elif kind == "choose":
        c = body.get("choice")
        if not isinstance(c, int) or isinstance(c, bool) or not 0 <= c < len(item["options"]):
            return 422, {"error": "choice must be an option index"}
        kw["choice"] = c
    elif kind in DECISIONS:
        if body.get("decision") not in DECISIONS[kind]:
            return 422, {"error": "decision must be one of %s" % ", ".join(DECISIONS[kind])}
        kw["decision"] = body["decision"]
    else:                                   # answer
        t = body.get("text")
        if not isinstance(t, str) or not t.strip() or len(t) > 2000:
            return 422, {"error": "text must be 1-2000 characters"}
        if _secret_in(t):
            return 422, {"error": "the text looks like it contains a secret; not recorded"}
        kw["text"] = t
    signed = _check_attest(item, body, kw, resolver, keys=keys, now=now, op=op, eye=eye)
    if isinstance(signed, tuple):
        return signed
    if item.get("origin"):
        # A MIRRORED ask, by any route: this bus is not read where it was asked, so an answer here would close it on this
        # machine only, while its asker went on waiting. After the signature, so nothing is said before it.
        return 409, {"error": "asked on another machine; answer it there", "code": "asked-elsewhere",
                     "origin": _origin_label(item)}
    if eye is not None and item.get("gated") and eye.listed(item):
        return 403, {"error": "answer this one in its session", "code": "answer-in-session"}
    try:
        respond(rid, lines=lines, board=board, resolver=by, version=version,
                attested=signed, **kw)
    except ValueError:
        return 409, {"error": "already resolved", "code": "answered"}
    except OSError:
        return 503, {"error": "could not write"}
    return 200, {"ok": True, "id": rid}
