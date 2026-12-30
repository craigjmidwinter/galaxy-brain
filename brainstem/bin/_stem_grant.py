"""_stem_grant — the RFC-S3 grant fold: what the operator's own words have granted, read off the bus.

SPEC-RFC-S3 section 1C, brainstem's column of section 2; Bosun's
DESIGN-S3-grant-registry ("Not done here"). Bosun's `fleet-grant` is the
registry tool; this module is the fold it reads through `stem-grant fold
--json`, the one place a grant can be `verified:"signed"`, the shape of the
bus line `stem-grant record|revoke` appends, and the product's own `check`
(`stem-grant check`) and the short-lived clearance line it may append.

A RECORD IS NOT A GRANT. Nothing here mints a key or opens a path. A grant
with no `enforced_at` is advisory, and on fabric every grant is advisory
(shared uid) until RFC section 9 item 7 lands. Matching is `check`; a record
is still not a grant, and an ADVISORY verdict has no enforcement point.

THE EVENT SCHEMA IS BOSUN'S, EXACTLY (fleet-grant schema 2): `grant-recorded`,
`grant-revoked` and `ruling-recorded`, in a `kind` field, with
`source:"fleet-grant"`. On the bus the same object is written flat on the
base keys every event carries (ts, session, window, state, msg, cwd, ntype,
last_msg), with `state` equal to `kind`, so `fleet-grant --bus` reads a
brainstem bus unchanged and this fold reads Bosun's registry file unchanged.

TWO READ MODES, and they fail differently on purpose (Daisy's review, item 3):

  file  Bosun's registry. A line that is not JSON, or not one of the three
        kinds, makes the whole registry unreadable (GrantError): a skipped
        revoke would re-open a grant, so nothing is skipped silently.
  bus   a brainstem events.jsonl. Only lines carrying a `"grant-` or
        `"ruling-` marker are judged; a marker line of another kind
        (grant-refused, a message quoting a marker) is skipped; a marker line
        that does not parse is counted as refused `malformed`, never fatal.

THE VALIDATOR IS THE SPEC'S, in the spec's order, and a refused line is
counted by {reason, id} only, never by its words, and never grants:
no-words, granted-by-not-operator, bad-source-ref, no-verifier,
source-not-allowed, malformed.

WHO MAY GRANT IS OPERATOR CONFIG: `granted_by` must equal the `name` in a
safe, valid $CC_COCKPIT_STATE/operator.json (`_stem_operator`). With no such
file nothing matches and every grant is refused `granted-by-not-operator`,
including grants already on the bus, since the fold runs from byte 0 (C5).
The reason was `granted-by-not-craig` before the name became config; that
spelling is still ACCEPTED ON READ (REASON_ALIASES, `reason_code`), as the
lease rung "bosun" is, and never written.

`verified` IS COMPUTED, NEVER TAKEN FROM THE LINE. It is "signed" only when the
grant's source_ref is `card:<6hex>`, exactly one ask on the bus has that id
suffix, its first answer verifies through `_stem_request.verified_answer`
(Overview's Ed25519 signature, checked against the pin in `_stem_answersig`),
and that signed answer's typed text is the grant's words (ends stripped).
Everything else is "attested": a transcript or attested ref, a click (a
choice or a verb, which carries no typed words: ruling 5), a text that differs,
no answer, an unsigned or forged answer line, an ambiguous suffix. A line
that CLAIMS "signed" is folded as "attested" unless it verifies here.
`advisory` is computed the same way: no `enforced_at` means advisory, whatever
the line says.

Pure: it reads no network, and no file or clock unless a caller passes none
(`operator`/`op`/`keys`: operator.json and answer-keys.json; `now`: the clock).
The CLI is bin/stem-grant.
"""
import fnmatch
import hashlib
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

SCHEMA = 2
SOURCE = "fleet-grant"
SOURCES_ALLOWED = (SOURCE,)
KIND_REC, KIND_REV, KIND_RUL = "grant-recorded", "grant-revoked", "ruling-recorded"
KINDS = (KIND_REC, KIND_REV, KIND_RUL)
REASONS = ("mirrored", "no-words", "granted-by-not-operator", "bad-source-ref", "no-verifier",
           "source-not-allowed", "malformed", "oversized", "secretish")
# v0 spellings still read (a frozen fixture, an older summary line, fleet-grant), never written
# LEGACY ALIAS, read-only: a v0 reason code folded to today's on read, never written (selftest checks).
REASON_ALIASES = {"granted-by-not-craig": "granted-by-not-operator"}


def reason_code(r):
    """A refusal reason in today's spelling: the v0 alias read as its new code."""
    return REASON_ALIASES.get(r, r)
ISO = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
ISO_RE = re.compile(ISO + r"\Z")
# Spec 1C plus Amendment 1: card:<6hex> | transcript:<id>:<line>@<iso> | attested:<abs path>
SOURCE_REF_RE = re.compile(r"(card:[0-9a-f]{6}|transcript:[A-Za-z0-9-]{1,64}:[0-9]{1,9}@" + ISO
                           + r"|attested:/[^\s]{1,511})\Z")
CARD_RE = re.compile(r"card:([0-9a-f]{6})\Z")
AT_RE = re.compile(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?Z)?\Z")
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
CAP_RE = re.compile(r"[a-z][a-z0-9-]{0,63}\Z")
# A long unbroken run of key-ish characters looks like a secret. The operator's words never need one.
SECRETISH = re.compile(r"[A-Za-z0-9+/_=-]{32,}")

# THE SECRETISH SCREEN (Bosun F3 on 904e1bf). Named rules, so a refusal says
# WHICH rule fired without quoting what it matched. The vendor patterns are
# secretscan.js's, through its Python mirror `_stem_opscheck.SECRET_PATTERNS`
# (one list, not a third copy). Two generic rules are this module's:
#   long-run    the original SECRETISH, words only: 32+ key-ish characters
#               with hyphens and underscores. A slug path in `record` or a
#               target glob has runs like that, so it is not applied there.
#   long-token  24+ characters of [A-Za-z0-9+/=] (no hyphen, no underscore)
#               with at least one letter AND one digit: base64 and hex keys,
#               which a slug, a host, a date or a 6-hex card id is not.
# Screened: words, scope, conditions, every target, record, every requires;
# and on a revoke, by and reason (at write time only: see revoke_refusal).
# NOT screened: enforced_at, which is a key fingerprint or token id by design.
LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9+/=])(?=[A-Za-z0-9+/=]*\d)(?=[A-Za-z0-9+/=]*[A-Za-z])"
                        r"[A-Za-z0-9+/=]{24,}")
SCREENED = ("words", "scope", "conditions", "targets", "record", "requires")

# FIELD CAPS (Bosun F3), in code points, checked before any write and again
# in the fold. Sized from Bosun's suggestion and the registry seed (longest
# conditions 253, scope 152, line 1050 bytes), with room to spare.
#   words 1000; scope, conditions 500; targets <= 16 of <= 200; requires <= 8
#   of <= 500; record 512 (a path); id, verified_by, recorded_by, granted_by,
#   enforced_at, expires_at, and a revoke's grant_id, by and reason, 200.
# And LINE_CAP: a whole bus or registry line over 4000 bytes (UTF-8, without
# its newline) is refused `oversized` whatever its kind, before it is judged.
CAPS = {"words": 1000, "scope": 500, "conditions": 500, "record": 512, "id": 200,
        "verified_by": 200, "recorded_by": 200, "granted_by": 200, "enforced_at": 200,
        "expires_at": 200, "grant_id": 200, "by": 200, "reason": 200}
LIST_CAPS = {"targets": (16, 200), "requires": (8, 500)}
LINE_CAP = 4000
BUS_MARKERS = ('"grant-', '"ruling-')
# The base keys every bus event carries; stripped from the folded view so a
# grant reads the same from the bus as from Bosun's file. `origin` is not a
# base key: a line carrying it was mirrored from a peer and is refused
# (`mirrored`, Bosun F2 / Q3), so it never reaches a folded grant.
BUS_BASE = ("ts", "session", "window", "msg", "cwd", "ntype", "last_msg")
ASK_ID_RE = re.compile(r"\d{8}-([0-9a-f]{6})\Z")


class GrantError(Exception):
    pass


def now_iso(now=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


def iso_to_epoch(s):
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))


# ----------------------------------------------------------------- reading


def is_marker_line(line):
    return any(m in line for m in BUS_MARKERS)


def parse(lines, bus=True):
    """Every grant event, parsed, in order. See the module doc for the modes.
    An item may be a line or (line number, line), so a reader that filtered
    the bus first still names a bad line by its number in the file."""
    events = []
    for n, line in enumerate(lines, 1):
        if isinstance(line, tuple):
            n, line = line
        if not line.strip():
            continue
        if bus and not is_marker_line(line):
            continue
        try:
            ev = json.loads(line)
        except ValueError as e:
            if bus:
                events.append({"kind": KIND_REC, "id": "bus-line-%d" % n, "_unparsed": True})
                continue
            raise GrantError("line %d: not JSON (%s)" % (n, e))
        if not isinstance(ev, dict) or ev.get("kind") not in KINDS:
            if bus:
                continue
            raise GrantError("line %d: not a grant event" % n)
        if len(line.rstrip("\r\n").encode("utf-8", "replace")) > LINE_CAP:
            ev = {"kind": ev["kind"], "id": ev.get("id"), "grant_id": ev.get("grant_id"),
                  "_oversized": True, **({"origin": ev["origin"]} if "origin" in ev else {})}
        events.append(ev)
    return events


# --------------------------------------------------------------- validating


def is_mirrored(ev):
    """A line that carries `origin` at all came from a peer (Bosun F2 / Q3).
    Grants are fabric-local authority: any value, even empty, is refused."""
    return isinstance(ev, dict) and "origin" in ev


def oversized_field(ev):
    """The first field over its cap, as a phrase naming it (never its value),
    or None. The whole-line cap is parse's, and the writer's."""
    for k, cap in CAPS.items():
        v = ev.get(k)
        if isinstance(v, str) and len(v) > cap:
            return "%s is over %d characters" % (k, cap)
    for k, (most, cap) in LIST_CAPS.items():
        v = ev.get(k)
        if isinstance(v, list):
            if len(v) > most:
                return "%s has more than %d entries" % (k, most)
            if any(isinstance(t, str) and len(t) > cap for t in v):
                return "a %s entry is over %d characters" % (k[:-1] if k.endswith("s") else k, cap)
    return None


def secret_rule(text, words=False):
    """The NAME of the first secretish rule `text` matches, or None."""
    if not isinstance(text, str) or not text:
        return None
    import _stem_opscheck as O
    name = O.secret_pattern_in(text)
    if name:
        return name
    if words and SECRETISH.search(text):
        return "long-run"
    if LONG_TOKEN.search(text):
        return "long-token"
    return None


def secret_hit(ev, fields=SCREENED):
    """(field, rule name) for the first screened field that looks like a
    secret, or None. Names only: the matched text is never returned."""
    for k in fields:
        v = ev.get(k)
        for item in (v if isinstance(v, list) else [v]):
            rule = secret_rule(item, words=(k == "words"))
            if rule:
                return k, rule
    return None


def operator_name(operator=None):
    """The one name that may grant: `operator` when a caller passes one (a
    selftest, or a fold that read it once), else operator.json's trusted name,
    or "" when it is absent, unsafe or malformed (then nothing matches)."""
    if operator is not None:
        return operator
    import _stem_operator as O
    return O.trusted_name() or ""


def refusal(ev, operator=None):
    """The validator for one grant-recorded event: None, else a reason.
    The order, which fleet-grant must keep too so both tools refuse alike:
    mirrored, then oversized for a line over LINE_CAP, then the spec's
    (no-words, granted-by-not-operator, bad-source-ref, no-verifier,
    source-not-allowed, malformed), then oversized for a field over its cap,
    then secretish. `operator` is the name that may grant (operator_name)."""
    if is_mirrored(ev):
        return "mirrored"
    if isinstance(ev, dict) and ev.get("_oversized"):
        return "oversized"
    if not isinstance(ev, dict) or ev.get("kind") != KIND_REC or ev.get("_unparsed"):
        return "malformed"
    words = ev.get("words")
    if not isinstance(words, str) or not words.strip():
        return "no-words"
    who = operator_name(operator)
    if not who or ev.get("granted_by") != who:
        return "granted-by-not-operator"
    if not isinstance(ev.get("source_ref"), str) or not SOURCE_REF_RE.match(ev["source_ref"]):
        return "bad-source-ref"
    if not isinstance(ev.get("verified_by"), str) or not ev["verified_by"].strip():
        return "no-verifier"
    if ev.get("source") not in SOURCES_ALLOWED:
        return "source-not-allowed"
    if not isinstance(ev.get("id"), str) or not ev["id"] \
            or not isinstance(ev.get("principal"), str) \
            or not NAME_RE.match(ev["principal"].replace("*", "x")) \
            or not isinstance(ev.get("capability"), str) or not CAP_RE.match(ev["capability"]) \
            or not isinstance(ev.get("scope"), str) or not ev["scope"].strip() \
            or not isinstance(ev.get("at"), str) or not AT_RE.match(ev["at"]) \
            or not isinstance(ev.get("targets"), list) or not ev["targets"] \
            or not all(isinstance(t, str) and t for t in ev["targets"]) \
            or ev.get("verified") not in ("attested", "signed") \
            or not all(isinstance(ev.get(k), str) for k in ("conditions", "record", "recorded_by",
                                                            "enforced_at", "expires_at")
                       if ev.get(k) is not None) \
            or (ev.get("requires") is not None and (
                not isinstance(ev["requires"], list)
                or not all(isinstance(r, str) for r in ev["requires"]))):
        return "malformed"
    if oversized_field(ev):
        return "oversized"
    if secret_hit(ev):
        return "secretish"
    return None


def revoke_refusal(ev, write=False):
    """None, or why a grant-revoked line is refused: mirrored, oversized,
    malformed (Q4), and at write time only, secretish on by and reason. The
    fold does not screen a revoke for secrets: refusing a revoke keeps a grant
    live, so only the writer, where the author can retype it, does."""
    if is_mirrored(ev):
        return "mirrored"
    if ev.get("_oversized"):
        return "oversized"
    if not all(isinstance(ev.get(k), str) and ev[k].strip() for k in ("grant_id", "by", "reason")):
        return "malformed"
    if oversized_field({k: ev.get(k) for k in ("grant_id", "by", "reason")}):
        return "oversized"
    if write and secret_hit(ev, ("by", "reason")):
        return "secretish"
    return None


def revoke_ok(ev):
    return revoke_refusal(ev) is None


# ------------------------------------------------------- the answersig hook


def card_asks(ask_lines):
    """{6hex: set(ask ids)} for every ask-opened id of the date-hex shape."""
    import _stem as C
    out = {}
    for line in ask_lines:
        if not C.is_ask_line(line) or '"ask-opened"' not in line:
            continue
        ev = C.parse_event(line)
        a = ev.get("ask") if ev and ev.get("state") == C.ASK_OPEN else None
        rid = a.get("id") if isinstance(a, dict) else None
        m = ASK_ID_RE.match(rid) if isinstance(rid, str) else None
        if m:
            out.setdefault(m.group(1), set()).add(rid)
    return out


#: The verified_note of a grant whose card the operator DISMISSED (card dismiss,
#: 2026-12-23). Such a grant folds "attested" and its state is "dismissed".
DISMISSED_NOTE = "%s: dismissed by the operator, not a grant"
DISMISSED_UNVERIFIED_NOTE = "%s: a dismissal, unverified, not a grant"
STATE_DISMISSED = "dismissed"


def signed_check(g, ask_lines, cards=None, keys=None, now=None, op=None):
    """('signed'|'attested', note, dismissed). The only path to 'signed'.
    `dismissed` is a structured flag, True only when the card's answer is the
    operator's dismissal ("Dismiss / not needed"): fold() keys the grant's
    `dismissed` state on it, never on the note's wording. `keys` is the
    pin and `op` the operator (None: the operator's answer-keys.json and
    operator.json); `now` the clock for the key's status. The note is a
    fixed phrase plus ids, never the words."""
    m = CARD_RE.match(g.get("source_ref") or "")
    if not m:
        return "attested", "not a card ref", False
    cards = card_asks(ask_lines) if cards is None else cards
    ids = sorted(cards.get(m.group(1), ()))
    if not ids:
        return "attested", "card %s: no ask with that id on the bus" % m.group(1), False
    if len(ids) > 1:
        return "attested", "card %s: ambiguous, %d asks share the suffix" % (m.group(1), len(ids)), False
    rid = ids[0]
    import _stem_request as R
    # only the lines naming this ask: everything the ask fold for `rid` reads
    mine = [line for line in ask_lines if rid in line]
    ok, _line, _notes, ans = R.verified_answer(rid, mine, now=now, keys=keys, lapse=False, op=op)
    if not ok and R.claimed_dismissal(rid, mine):
        # A dismissal that does not verify (unsigned, or a bad signature) is
        # ADVISORY: not granted (attested, never signed), and NOT the final
        # `dismissed` state either, so a later signed answer decides the grant.
        return "attested", DISMISSED_UNVERIFIED_NOTE % rid, False
    if not ok or not isinstance(ans, dict):
        return "attested", "%s: no answer that verifies" % rid, False
    if R.is_dismissal(ans):
        # The operator's signed "Dismiss / not needed" on this card: a no. Never
        # signed, never yes; fold() also takes the grant out of `check` (state
        # "dismissed"), so it cannot cut a clearance even where attested would.
        return "attested", DISMISSED_NOTE % rid, True
    text = ans.get("answer_text")
    if not isinstance(text, str):
        return "attested", "%s: signed, but a click, not typed words" % rid, False
    if text.strip() != g["words"].strip():
        return "attested", "%s: signed, but the typed text is not these words" % rid, False
    return "signed", "%s: signed answer, typed text is these words" % rid, False


# ------------------------------------------------------------------ folding


def fold(events, ask_lines=(), keys=None, now=None, operator=None, op=None):
    """-> dict: grants (valid, by id, in order, verified/advisory computed),
    revoked (grant id -> first valid revoke), refused [{reason, id}],
    rulings [events], all_ids (every recorded id). `operator` is the name
    that may grant and `op` the operator record the signed check uses; None
    reads operator.json (once per fold)."""
    operator = operator_name(operator)
    grants, revoked, refused, rulings, all_ids = {}, {}, [], [], set()
    cards = None
    signer = {}                                # card 6hex -> the one grant id it signs (F1)
    rev_refused = []                           # reasons, one per refused revoke (Q4: warned)
    for ev in events:
        k = ev["kind"]
        if k == KIND_REC:
            gid = ev.get("id") if isinstance(ev.get("id"), str) else ""
            if not is_mirrored(ev):            # a peer's line never occupies a local id
                all_ids.add(gid)
            why = refusal(ev, operator)
            if why is None and gid in grants:
                why = "malformed"              # a duplicate id
            if why:
                refused.append({"reason": why, "id": gid})
                continue
            # `dismissed` is COMPUTED below, never taken from the line
            g = {x: v for x, v in ev.items() if x not in BUS_BASE and x not in ("state", "dismissed")}
            claimed = g.get("verified")
            if CARD_RE.match(g["source_ref"]):
                if cards is None:
                    cards = card_asks(ask_lines)
                g["verified"], note, dismissed = signed_check(g, ask_lines, cards, keys, now, op)
                if dismissed is True:
                    g["dismissed"] = True      # state_of: never live, so check() never matches it
                card = g["source_ref"][5:]
                if g["verified"] == "signed":
                    if card in signer:         # F1: one card signs at most ONE grant
                        g["verified"], note = "attested", "card %s already signs %s" % (card, signer[card])
                    else:
                        signer[card] = gid
            else:
                g["verified"], note = "attested", "not a card ref"
            if claimed == "signed" and g["verified"] != "signed":
                note = "claimed signed, did not verify; " + note
            g["verified_note"] = note
            g["advisory"] = not g.get("enforced_at")
            grants[gid] = g
        elif k == KIND_REV:
            why = revoke_refusal(ev)
            if why is None:
                revoked.setdefault(ev["grant_id"], ev)
            else:
                gid = ev.get("grant_id")
                refused.append({"reason": why, "id": gid if isinstance(gid, str) else ""})
                rev_refused.append(why)
        else:
            why = "mirrored" if is_mirrored(ev) else "oversized" if ev.get("_oversized") else None
            if why:
                rid = ev.get("id")
                refused.append({"reason": why, "id": rid if isinstance(rid, str) else ""})
            else:
                rulings.append(ev)
    return {"grants": grants, "revoked": revoked, "refused": refused,
            "rulings": rulings, "all_ids": all_ids, "refused_revokes": rev_refused}


def state_of(g, f, at):
    """live | blocked | revoked | expired, in fleet-grant's precedence; and
    `dismissed` first, for a grant whose card the operator signed "Dismiss /
    not needed" on (computed by fold, never read from the line)."""
    if g.get("dismissed") is True:
        return STATE_DISMISSED
    if g["id"] in f["revoked"]:
        return "revoked"
    exp = g.get("expires_at")
    if exp and exp <= at:
        return "expired"
    if g.get("requires"):
        return "blocked"
    return "live"


def _count(reasons):
    out = {}
    for r in reasons:
        out[r] = out.get(r, 0) + 1
    return out


def _counts_phrase(counts):
    return ", ".join("%s %d" % (r, counts[r]) for r in sorted(counts))


def revoke_warning(v):
    """Q4 (Daisy): a refused revoke is never silent. The one WARNING line
    `list` and `validate` print, or None. Reasons and counts only."""
    n = v.get("refused_revokes") or 0
    if not n:
        return None
    return ("WARNING: %d revoke line(s) refused (%s); a grant they name may still be live: "
            "stem-grant validate" % (n, _counts_phrase(v.get("refused_revoke_reasons") or {})))


SUMMARY_STATE = "grant-refusals"


def refusal_summary(v, prev, now=None):
    """Q5 (Daisy, with Bosun: never an event per refusal). The ONE quiet bus
    line a sweep pass appends: counts by reason, only when they differ from
    `prev` (the last such line, or None). None when unchanged, or when there
    is nothing and never was. Enums and counts only: no ids, no words. It has
    no `kind`, so the fold skips it although it carries a "grant- marker.
    Pure. The sweep step that appends it, and its QUIET_STATES entry and
    stemd pin, are a follow-up."""
    counts = dict(v.get("refused_by_reason") or {})
    nrev = v.get("refused_revokes") or 0
    old = {}
    for r, c in ((prev or {}).get("counts") or {}).items():     # a v0 reason reads as today's
        old[reason_code(r)] = old.get(reason_code(r), 0) + c
    before = old, (prev or {}).get("refused_revokes") or 0
    if (counts, nrev) == before:
        return None
    msg = "grant refusals: %s" % (_counts_phrase(counts) or "none")
    if nrev:
        msg += " (%d revoke)" % nrev
    return {"ts": int(time.time() if now is None else now), "session": "", "window": "",
            "state": SUMMARY_STATE, "source": "stem-grant", "msg": msg[:400], "cwd": "",
            "ntype": "", "last_msg": "", "counts": counts, "refused_revokes": nrev}


def last_summary(lines):
    """The last grant-refusals line on a bus (lines, newest last), or None."""
    mark = '"%s"' % SUMMARY_STATE
    for line in reversed(list(lines)):
        if mark not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("state") == SUMMARY_STATE:
            return ev
    return None


def view(f, at):
    """What `stem-grant fold --json` prints. fleet-grant's fold shape (grants
    with `state`, refused [{reason, id}], rulings as a count), plus what its
    check needs to stop reading the file: the revocation on a revoked grant,
    `voided` (refused ids a revoke voids, for validate), and `as_of`."""
    grants = []
    for g in f["grants"].values():
        row = dict(g, state=state_of(g, f, at))
        r = f["revoked"].get(g["id"])
        if r:
            row["revoked"] = {"by": r["by"], "at": r.get("at"), "reason": r["reason"]}
        grants.append(row)
    by_reason = _count(r["reason"] for r in f["refused"])
    return {"grants": grants, "refused": list(f["refused"]), "rulings": len(f["rulings"]),
            "refused_by_reason": by_reason,
            "refused_revokes": len(f.get("refused_revokes", ())),
            "refused_revoke_reasons": _count(f.get("refused_revokes", ())),
            "voided": sorted({r["id"] for r in f["refused"] if r["id"] in f["revoked"]}),
            "as_of": at, "schema": SCHEMA, "source": "stem-grant"}


def grant_matches(g, actor, capability, target):
    """The matcher `check` uses, fleet-grant's rules: case-blind globs on
    principal, capability and each target, `{actor}` expanded first; a None
    target matches any. State (revoked, expired, BLOCKED) is not judged here."""
    def m(pattern, value):
        return fnmatch.fnmatchcase(value.lower(), pattern.replace("{actor}", actor).lower())
    if not m(g["principal"], actor) or not m(g["capability"], capability):
        return False
    return target is None or any(m(t, target) for t in g["targets"])


# ------------------------------------------------------------- check (KA-01)

VERDICTS = ("signed", "attested", "none")
# The capabilities a clearance may be cut for on an ATTESTED grant (anyone can
# record an attested grant: review C1). Every other capability needs SIGNED.
ATTESTED_OK = ("project-wake",)
CLEARANCE_STATE = "grant-clearance"
CLEARANCE_TARGET_RE = re.compile(r"[A-Za-z0-9._/@-]{1,128}\Z")
TTL_DEFAULT, TTL_MIN, TTL_MAX = 900, 60, 3600

# WRITE ACCESS FOR AN EYE DEVICE (condition C-2). A clearance for this one
# capability is bound to the card the operator answered (eye_act_refusal) and
# to the device's token digest (`digest`, compared again by the spender,
# `gb peer-token accept-device --scope eye-act`). It is an interlock: whoever
# can append to the bus can still write a clearance line of their own.
EYE_ACT = "eye-act"
DEVICE_NAME_RE = re.compile(r"[a-z0-9-]{3,32}\Z")       # gb's eyedevices.NAME_RE
DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
# The one question whose signed answer may become write access: (device, token
# digest). Compared exactly, so a card for two devices, a negated one or free
# wording never clears.
EYE_ACT_QUESTION = "Grant eye-act to device %s with token digest %s?"


def normalize_digest(text):
    """gb's eyedevices.normalize_digest: 64 lowercase hex from what is pasted
    (a `sha256:` prefix and upper case allowed), or "" when it is not one."""
    text = (text or "").strip()
    if text.lower().startswith("sha256:"):
        text = text[len("sha256:"):]
    text = text.lower()
    return text if DIGEST_RE.match(text) else ""


def check(v, actor, capability, target):
    """Does a live grant cover ACTOR doing CAPABILITY on TARGET? `v` is
    view(f, at), so `at` is the time state was judged against. A grant counts
    only when its state is "live" (not revoked, not expired, not BLOCKED by a
    `requires`) and grant_matches() holds. Returns
    {"verdict": "signed"|"attested"|"none", "grant_id": str, "advisory": bool};
    "signed"/"attested" is the fold's computed `verified` (never the line's),
    and `advisory` is true when the grant has no `enforced_at`. With none:
    {"verdict": "none", "grant_id": "", "advisory": False}.

    TIE-BREAK, when several live grants match, in this order: (1) signed over
    attested; (2) non-advisory (has `enforced_at`) over advisory; (3) newest,
    meaning the latest in fold order, i.e. bus or registry order."""
    best, rank = None, None
    for i, g in enumerate(v.get("grants") or ()):
        if g.get("state") != "live" or not grant_matches(g, actor, capability, target):
            continue
        r = (g.get("verified") == "signed", not g.get("advisory", True), i)
        if rank is None or r > rank:
            best, rank = g, r
    if best is None:
        return {"verdict": "none", "grant_id": "", "advisory": False}
    return {"verdict": "signed" if best.get("verified") == "signed" else "attested",
            "grant_id": best["id"], "advisory": bool(best.get("advisory", True))}


def verdict_line(r):
    """The one line `stem-grant check` prints for a check() result."""
    if r["verdict"] == "none":
        return "NONE"
    return "%s %s%s" % (r["verdict"].upper(), r["grant_id"], " ADVISORY" if r["advisory"] else "")


def clearance_refusal(verdict, capability):
    """None when a clearance may be cut for this verdict, else the refusal
    line. Only signed or attested pass at all; attested only for ATTESTED_OK."""
    if verdict == "signed" or (verdict == "attested" and capability in ATTESTED_OK):
        return None
    if verdict == "attested":
        return "clearance refused: %s needs a signed grant" % capability
    return "clearance refused: no live grant"


def signed_question(g, ask_lines, keys=None, now=None, op=None):
    """The free-text question the operator's signature on `g`'s card covers,
    or None. The signed object holds ask_sha256, a hash over the ask's `kind`
    and `text` (_stem_answersig.ASK_FIELDS), so the question is rebuilt from
    the lines before the answer and the signature is checked over THAT text
    here. An ask edited or opened again before the answer line no longer
    verifies, and one written after it is never read. What is returned is the
    text as the operator was served it, never the raw line."""
    m = CARD_RE.match(g.get("source_ref") or "")
    ids = sorted(card_asks(ask_lines).get(m.group(1), ())) if m else []
    if len(ids) != 1:
        return None
    import _stem_answersig as A
    import _stem_operator as O
    import _stem_request as R
    rid = ids[0]
    mine = [line for line in ask_lines if rid in line]
    ok, _line, _notes, ans = R.verified_answer(rid, mine, now=now, keys=keys, lapse=False, op=op)
    if not ok or not isinstance(ans, dict) or not isinstance(ans.get("answer_text"), str):
        return None
    op = O.operator() if op is None else op
    keys = O.answer_keys()["keys"] if keys is None else keys
    found = R._resolve_lines(rid, mine)
    skip = {i for i, _a in found}
    for i, a in found:
        if a != ans:
            continue
        prior = [line for j, line in enumerate(mine[:i]) if j not in skip]
        item = {x["id"]: x for x in R.collect(prior, board=[])}.get(rid)
        if item is None or item.get("kind") != "answer":
            continue
        pub = R.public_item(item)
        if A.verify_answer(pub, a.get("attest"), answered_at=a.get("answered_at"), seq=a.get("seq"),
                           text=a["answer_text"], keys=keys, now=now, for_=op.get("name"),
                           resolver=O.resolver_of(op))[0]:
            return pub["text"]
    return None


def _enforced_in_time(g, now):
    """True when `enforced_at` is a UTC time from the grant's own recording
    (`recorded_at`, which `record` writes together with the line's ts) to now."""
    try:
        times = [iso_to_epoch(g[k]) for k in ("recorded_at", "enforced_at") if ISO_RE.match(g[k])]
    except (KeyError, TypeError, ValueError):
        return False
    return len(times) == 2 and times[0] <= times[1] <= (time.time() if now is None else now)


def eye_act_refusal(v, grant_id_, target, digest, ask_lines, keys=None, now=None, op=None):
    """None when the grant check() chose may clear `eye-act` for the device
    `target`, else the refusal line, naming the rule and no text of the card.
    `v` is the view check() judged. The grant must be signed, enforced since a
    time that makes sense, for exactly this capability and this one device, and
    the question on its card must be EYE_ACT_QUESTION for this device and this
    token (`digest`, 64 lowercase hex), character for character: so an answer to
    any other card, or a wider grant, never becomes write access. `enforced_at`
    and `recorded_at` are the recorder's claims; the question is signed."""
    def no(why):
        return "clearance refused: %s: %s" % (EYE_ACT, why)
    g = next((x for x in v.get("grants") or () if x.get("id") == grant_id_), None)
    if g is None or g.get("state") != "live":
        return no("no live grant")
    if g.get("verified") != "signed":
        return no("the grant is not signed")
    if g.get("advisory", True) or not str(g.get("enforced_at") or "").strip():
        return no("the grant is advisory (it names no enforced_at)")
    if not _enforced_in_time(g, now):
        return no("enforced_at is not a time between the grant's recording and now")
    if g.get("capability") != EYE_ACT:
        return no("the grant is not for exactly the capability %s" % EYE_ACT)
    if not DEVICE_NAME_RE.match(target) or target == EYE_ACT:
        return no("the target is not a device name (3 to 32 of a-z, 0-9 and -)")
    if g.get("targets") != [target]:
        return no("the grant does not name exactly this one target")
    if not isinstance(digest, str) or not DIGEST_RE.match(digest):
        return no("no usable device digest")
    question = signed_question(g, ask_lines, keys, now, op)
    if question is None:
        return no("no free-text question is covered by the signature on the grant's card")
    if question != EYE_ACT_QUESTION % (target, digest):
        return no("the card's question is not the fixed question for this device and token")
    return None


def build_clearance(actor, capability, target, grant_id_, ttl_s, now, verified, digest=None):
    """One grant-clearance bus line: the base keys `_stem_project.event`
    writes, plus `clearance`. ts and expires_at come from the same int(now),
    so expires_at - ts == ttl_s exactly. Ids, slugs and numbers only: every
    field is shape-checked (ValueError), so no free text reaches the bus.
    `digest` (64 lowercase hex, the sha256 of a device's token and not a
    secret) is required for eye-act and refused for anything else."""
    if (capability == EYE_ACT) != (digest is not None):
        raise ValueError("a device digest goes with %s, and only with it" % EYE_ACT)
    if digest is not None and (not isinstance(digest, str) or not DIGEST_RE.match(digest)):
        raise ValueError("digest must be 64 lowercase hex")
    if not isinstance(actor, str) or not NAME_RE.match(actor):
        raise ValueError("actor must match %s" % NAME_RE.pattern)
    if not isinstance(capability, str) or not CAP_RE.match(capability):
        raise ValueError("capability must match %s" % CAP_RE.pattern)
    if not isinstance(target, str) or not CLEARANCE_TARGET_RE.match(target):
        raise ValueError("target must match ^[A-Za-z0-9._/@-]{1,128}$")
    if not isinstance(grant_id_, str) or not NAME_RE.match(grant_id_):
        raise ValueError("grant_id is not a grant id")
    if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or not TTL_MIN <= ttl_s <= TTL_MAX:
        raise ValueError("ttl must be %d..%d seconds" % (TTL_MIN, TTL_MAX))
    if verified not in ("signed", "attested"):
        raise ValueError("verified must be signed or attested")
    ts = int(now)
    cid = "c-" + os.urandom(6).hex()
    cl = {"id": cid, "capability": capability, "target": target, "actor": actor,
          "grant_id": grant_id_, "expires_at": ts + ttl_s, "verified": verified}
    if digest is not None:
        cl["digest"] = digest
    return {"ts": ts, "session": actor, "window": "", "state": CLEARANCE_STATE,
            "msg": "clearance %s for %s on %s" % (cid, capability, target),
            "cwd": "", "ntype": "", "source": "stem-grant", "last_msg": "",
            "clearance": cl}


# ------------------------------------------------------------------ writing


def grant_id(principal, capability, targets, words, source_ref, at):
    """fleet-grant's id, the same bytes: the same grant gets the same id from
    either tool, so a re-record is refused as a duplicate on both."""
    blob = json.dumps([principal, capability, targets, words, source_ref, at], sort_keys=True)
    return "g-%s-%s" % (at[:10].replace("-", ""), hashlib.sha256(blob.encode()).hexdigest()[:8])


def build_record(*, principal, capability, targets, scope, words, source_ref, verified_by, at,
                 granted_by=None, recorded_by="", conditions="", enforced_at=None,
                 requires=None, expires_at=None, record=None, now=None):
    """One grant-recorded event in fleet-grant's schema. `verified` is always
    written "attested": only this module's fold says "signed", and it says so
    from the bus, not from the line. `granted_by` None is the operator's name
    from operator.json ("" when it is not configured, which admit refuses)."""
    if granted_by is None:
        granted_by = operator_name()
    words = words or ""
    enforced = enforced_at or None
    ev = {
        "kind": KIND_REC, "schema": SCHEMA, "source": SOURCE,
        "id": grant_id(principal, capability, targets, words, source_ref or "", at or ""),
        "granted_by": granted_by, "words": words, "source_ref": source_ref or "",
        "verified_by": verified_by or "", "verified": "attested", "at": at or "",
        "principal": principal, "capability": capability, "targets": targets, "scope": scope,
        "conditions": conditions or "", "enforced_at": enforced, "advisory": enforced is None,
        "recorded_by": recorded_by, "recorded_at": now_iso(now),
    }
    for k, v in (("requires", requires), ("expires_at", expires_at), ("record", record)):
        if v:
            ev[k] = v
    return ev


def build_revoke(grant_id_, by, reason, now=None):
    return {"kind": KIND_REV, "schema": SCHEMA, "source": SOURCE, "grant_id": grant_id_,
            "by": by, "at": now_iso(now), "reason": reason}


def on_bus(ev, now=None):
    """The bus line for a grant event: Bosun's object, flat, on the base keys.
    `msg` names the grant and never carries the words."""
    if ev["kind"] == KIND_REC:
        msg = "grant %s recorded: %s %s %s" % (ev["id"], ev["principal"], ev["capability"],
                                               ",".join(ev["targets"]))
        session = ev["principal"]
    else:
        msg = "grant %s revoked by %s" % (ev["grant_id"], ev["by"])
        session = ""
    base = {"ts": int(time.time() if now is None else now), "session": session, "window": "",
            "state": ev["kind"], "msg": msg[:400], "cwd": "", "ntype": "", "last_msg": ""}
    return dict(base, **ev)


def encode_line(line):
    """The bytes of one bus line, exactly as C.append_event encodes it, or a
    GrantError if it is over LINE_CAP. The one place the writer measures."""
    data = (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) - 1 > LINE_CAP:
        raise GrantError("refused (oversized): the line is %d bytes, over %d" % (len(data) - 1, LINE_CAP))
    return data


def admit(ev, existing, operator=None):
    """Refuse a write the fold would not keep: (ok, why). `existing` is
    fold() over what is already there. Checked under the writer's lock."""
    if ev["kind"] == KIND_REC:
        why = refusal(ev, operator)
        if why:
            return False, why
        if ev["id"] in existing["all_ids"]:
            return False, "grant %s is already recorded" % ev["id"]
        return True, ""
    if ev["kind"] == KIND_REV:
        why = revoke_refusal(ev, write=True)
        if why == "malformed":
            return False, "--by and --reason are required"
        if why:
            return False, why
        if ev["grant_id"] not in existing["all_ids"]:
            return False, "no grant %s" % ev["grant_id"]
        if ev["grant_id"] in existing["revoked"]:
            return False, "grant %s is already revoked" % ev["grant_id"]
        return True, ""
    return False, "only grant-recorded and grant-revoked are written here"
