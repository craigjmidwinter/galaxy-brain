"""_stem_envelope — one message envelope for relays, verdicts, handoffs, statuses and acks.

THE SHAPE. One message is one envelope: labelled fields in plain English, separated by
` | `, starting with `ENV1`:

    ENV1 | kind: verdict | from: lane-a | re: fix-public a3d8b781 | sha: a3d8b781fc34
    | verdict: PASS-WITH-NITS (public) | evidence: ~/shared-agent-docs/x/report.md sha256:3f1a9c0d2b7e

(one line on the wire; wrapped here). Why it exists: verdict and relay messages between
lanes measured 600 to 1,400 characters, pasting findings that already sat in an evidence
file and carrying shas typed by hand. Every reader re-reads every pasted copy on every
turn. An envelope carries the pointer and the version, never the content.

THE RULES, each enforced here and nowhere else, so stem-send (the composer, which can say
what is wrong while the caller still has the arguments) and stemd (the authority, which
fills `from` from the socket peer and is the last thing before the bus) cannot disagree:

  1. at most LIMIT (400) characters for the WHOLE envelope. Over it the send is REFUSED,
     never trimmed: whatever does not fit belongs in the evidence file;
  2. every value is one line: no control, zero-width, bidi or line-separator character,
     and no `|` at all (the stricter reading of "no literal ` | ` inside a value": a lone
     `|` next to a separator would make the split ambiguous);
  3. the required fields per kind (REQUIRED); `verdict` only on a verdict, from the five
     words, with an optional scope, and PASS-WITH-FIXES must carry one;
  4. the fleet's secret patterns (_stem_opscheck.SECRET_PATTERNS, the list stem-grant
     refuses on) run over the rendered envelope BEFORE any other content rule.

`from` is never the caller's to type: stem-send has no flag for it and stemd refuses a
request that carries one, then fills it from the attributed socket peer. `sha` and the
evidence hash are computed by stem-send (resolve_sha, evidence_field); stemd checks their
shape only, so a client that bypasses stem-send and talks to the socket directly can put
a well-formed but wrong sha or hash in an envelope. That is stated, not hidden.

ON THE BUS the `queued` line stemd writes for an envelope carries `env`: the parsed
fields, each already bounded by the rules above, beside `last_msg` (the envelope text).
`envelope_of` is the ONE reader-side test: a line is an envelope only when it is stemd's
`queued` line, its `env` passes the same rules again (the bus is lane-writable data, so a
reader re-checks rather than trusts) and renders to exactly its `last_msg`. Anything else
is not an envelope and renders as it always has.

ACROSS MACHINES. An envelope to a Conductor on another machine is a `lane-mail` line on the
runner's own bus (stem-send --kind conductor, as free text to it is), with `env` beside the
text; that runner's stemd runs the check and fills `from` from the socket peer. The federation
mirror's allow-list (galaxybrain.federation.foreign_line) already names an `env` payload for
galaxy-brain's admission envelopes, with sub-keys none of which is an envelope field, and it
empties `last_msg`: so the mirrored line reaches the Conductor with `env: {}` and no text. Its
digest shows it as plain lane-mail marked as an envelope whose fields stayed on the origin
(_stem_router.digest). No allow-list is widened here. Were the fields ever carried, envelope_of
re-checks them as another machine's data and the digest marks the evidence `unverified`, since
a path on another machine cannot be read from this one.
"""
import hashlib
import os
import re
import subprocess

MARK = "ENV1"
SEP = " | "
LIMIT = 400                     # characters, the whole envelope
RE_MAX = 60                     # characters, the `re` field
KINDS = ("relay", "verdict", "handoff", "status", "ack")
#: Field order on the wire and in `env`. Fixed, so the same fields render to the same bytes.
FIELDS = ("kind", "from", "re", "sha", "verdict", "doing", "next", "blocked", "ask_ids", "evidence")
_BASE = ("kind", "from", "re")
REQUIRED = {"relay": _BASE, "status": _BASE, "ack": _BASE,
            "verdict": _BASE + ("sha", "verdict", "evidence"),
            "handoff": _BASE + ("next", "evidence")}
VERDICT_WORDS = ("PASS", "PASS-WITH-NITS", "PASS-WITH-FIXES", "HOLD", "FAIL")
SCOPES = ("private", "public", "merge")
VERDICT_RE = re.compile(r"(PASS|PASS-WITH-NITS|PASS-WITH-FIXES|HOLD|FAIL)(?: \((private|public|merge)\))?\Z")
SHA_RE = re.compile(r"[0-9a-f]{12,40}\Z")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_ASK = r"(?:[0-9]{8}-)?[0-9a-f]{6}"
ASK_IDS_RE = re.compile(r"%s(?:,%s){0,15}\Z" % (_ASK, _ASK))
EVIDENCE_RE = re.compile(r"(\S{1,%d}) sha256:([0-9a-f]{12})\Z" % LIMIT)
#: Never inside a value: C0/C1 controls (newline, ESC), zero-width, bidi overrides and
#: isolates, line/paragraph separators, BOM, and `|`.
_BAD = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\u202a-\u202e"
                  "\u2060-\u2064\u2066-\u2069\ufeff|]")


def render(fields):
    """The envelope text for `fields` (a dict over FIELDS), in FIELDS order. No checks."""
    return SEP.join([MARK] + ["%s: %s" % (k, fields[k]) for k in FIELDS if fields.get(k) is not None])


def problems(fields):
    """Every rule `fields` breaks except the length and the secret check, as phrases. [] is clean."""
    if not isinstance(fields, dict):
        return ["the envelope is not a set of fields"]
    out = []
    for k in fields:
        if k not in FIELDS:
            out.append("%r is not an envelope field" % (k,))
    for k in FIELDS:
        v = fields.get(k)
        if v is None:
            continue
        if not isinstance(v, str) or not v.strip():
            out.append("%s is empty" % k)
        elif _BAD.search(v):
            out.append("%s holds a newline, a control character or `|`: every value is one plain line" % k)
        elif v != v.strip():
            out.append("%s starts or ends with a space" % k)
        elif len(v) > LIMIT:
            out.append("%s is longer than the whole envelope may be" % k)
    if out:
        return out
    kind = fields.get("kind")
    if kind not in KINDS:
        return ["kind must be one of %s" % ", ".join(KINDS)]
    for k in REQUIRED[kind]:
        if fields.get(k) is None:
            out.append("a %s needs %s" % (kind, k))
    if fields.get("from") is not None and not NAME_RE.match(fields["from"]):
        out.append("from is not a session name")
    if fields.get("re") is not None and len(fields["re"]) > RE_MAX:
        out.append("re is %d characters; at most %d" % (len(fields["re"]), RE_MAX))
    if fields.get("sha") is not None and not SHA_RE.match(fields["sha"]):
        out.append("sha must be 12 to 40 lowercase hex characters")
    v = fields.get("verdict")
    if v is not None:
        if kind != "verdict":
            out.append("verdict belongs only on a verdict")
        m = VERDICT_RE.match(v)
        if not m:
            out.append("verdict must be one of %s, with an optional (%s)"
                       % (", ".join(VERDICT_WORDS), "), (".join(SCOPES)))
        elif m.group(1) == "PASS-WITH-FIXES" and not m.group(2):
            out.append("PASS-WITH-FIXES must carry a scope: (private), (public) or (merge)")
    if fields.get("ask_ids") is not None and not ASK_IDS_RE.match(fields["ask_ids"]):
        out.append("ask_ids must be stem-ask ids, comma-separated with no spaces")
    if fields.get("evidence") is not None and not EVIDENCE_RE.match(fields["evidence"]):
        out.append("evidence must be `PATH sha256:<12 hex>`")
    return out


def secret_in(text):
    """The name of the fleet secret pattern `text` matches, or None (stem-grant's list)."""
    import _stem_opscheck as O
    return O.secret_pattern_in(text)


def check(fields):
    """(text, None) when `fields` may be sent, else (None, why). The ONE gate, in this order:
    every value a string (nothing renders otherwise), then the secret check on the rendered
    envelope, then the field rules, then the length. Nothing is ever trimmed."""
    if not isinstance(fields, dict) or any(not isinstance(v, str) for v in fields.values()
                                           if v is not None):
        return None, "every envelope field is a string"
    text = render(fields)
    hit = secret_in(text)
    if hit:
        return None, "the envelope matches the secret pattern %r: refused, nothing sent" % hit
    bad = problems(fields)
    if bad:
        return None, "; ".join(bad)
    if len(text) > LIMIT:
        return None, ("the envelope is %d characters; at most %d. Refused, not trimmed: move what "
                      "does not fit into the evidence file" % (len(text), LIMIT))
    return text, None


def parse(text):
    """The fields of an envelope text, or None when it is not exactly one valid envelope."""
    if not isinstance(text, str) or not text.startswith(MARK + SEP):
        return None
    out = {}
    for part in text[len(MARK + SEP):].split(SEP):
        key, sep, val = part.partition(": ")
        if not sep or key not in FIELDS or key in out:
            return None
        out[key] = val
    t, _why = check(out)
    return out if t == text else None


MAIL_STATE = "lane-mail"       # _stem.MAIL_STATE, mirrored (stem-send's selftest asserts they agree)


def envelope_of(ev):
    """The `env` of a bus line that is a real envelope record, else None. See the module doc.

    Two records count. stemd's `queued` line for an envelope typed on this machine; and the
    `lane-mail` line a runner's stemd writes for an envelope to a Conductor on another machine
    (source stem-send, sender attributed by socket peer, `from` equal to that sender). A
    lane-mail line that came over the federation mirror (it carries `origin`) is ANOTHER
    MACHINE'S DATA: its fields are checked again here (shape, the 400 limit, the vocabulary)
    and its text is not required to match, because the mirror empties `last_msg`. Today the
    mirror carries none of the fields at all (`env` arrives as {}), so such a line is not an
    envelope and renders as plain lane-mail. Anything that fails is not an envelope."""
    if not isinstance(ev, dict):
        return None
    state = ev.get("state")
    if state == "queued":
        if ev.get("source") != "stemd":
            return None
    elif state == MAIL_STATE:
        if ev.get("source") != "stem-send" or ev.get("sender_how") != "peer":
            return None
    else:
        return None
    env = ev.get("env")
    if not isinstance(env, dict) or len(env) > len(FIELDS):
        return None
    text, _why = check(env)
    if text is None:
        return None
    if state == MAIL_STATE and not (env.get("from") == ev.get("sender") == ev.get("session")):
        return None
    if ev.get("last_msg") != text and not (state == MAIL_STATE and ev.get("origin")):
        return None
    return {k: env[k] for k in FIELDS if env.get(k) is not None}



def verdict_word(env):
    """('FAIL', 'public') for a verdict's value, ('', '') for none."""
    m = VERDICT_RE.match(env.get("verdict") or "")
    return (m.group(1), m.group(2) or "") if m else ("", "")


# ----- the client half: what only the sender's machine can compute ---------------------


def resolve_sha(repo, ref=None, typed=None, run=subprocess.run):
    """(sha12, None) or (None, why). `ref` is resolved in `repo`; a `typed` sha must be 12 to
    40 hex AND resolve in `repo` to a commit whose full sha starts with it, or it is refused."""
    if not repo or not os.path.isdir(repo):
        return None, "--repo %r is not a directory" % (repo,)
    if (ref is None) == (typed is None):
        return None, "give exactly one of --sha-of REF and --sha SHA"
    want = ref if typed is None else typed
    if typed is not None and not SHA_RE.match(typed):
        return None, "--sha must be 12 to 40 lowercase hex characters"
    if not want or want.startswith("-") or _BAD.search(want) or " " in want:
        return None, "%r is not a revision" % (want,)
    try:
        p = run(["git", "-c", "core.fsmonitor=false", "-C", repo, "rev-parse", "--verify", "--quiet",
                 want + "^{commit}"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return None, "git could not run: %s" % e.__class__.__name__
    full = (p.stdout or "").strip()
    if p.returncode != 0 or not re.match(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z", full):
        return None, "%r does not resolve to a commit in %s: refused" % (want, repo)
    if typed is not None and not full.startswith(typed):
        return None, "--sha %s does not resolve in %s: refused" % (typed, repo)
    return full[:12], None


def _in_git_tree(path):
    d = os.path.dirname(path)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return True
        up = os.path.dirname(d)
        if up == d:
            return False
        d = up


def evidence_field(path, home=None, shared=None):
    """('PATH sha256:<12 hex>', None) or (None, why). The file must exist, be a regular file,
    and sit under the shared docs tree (`~/shared-agent-docs`, or $STEM_SHARED_DOCS) or inside
    a git work tree, where a recipient lane can read it. The tool hashes it; the sender never
    types the hash. The path is shown resolved (symlinks followed), with $HOME as `~`."""
    home = os.path.realpath(home or os.path.expanduser("~"))
    shared = os.path.realpath(shared or os.environ.get("STEM_SHARED_DOCS")
                              or os.path.join(home, "shared-agent-docs"))
    if not path or not os.path.lexists(path):
        return None, "evidence %r does not exist: refused" % (path,)
    real = os.path.realpath(path)
    if not os.path.isfile(real):
        return None, "evidence %r is not a regular file: refused" % (path,)
    if not (real.startswith(shared + os.sep) or _in_git_tree(real)):
        return None, ("evidence %r is neither under %s nor inside a git work tree, so the "
                      "recipient may not be able to read it: refused" % (path, shared))
    h = hashlib.sha256()
    try:
        with open(real, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError as e:
        return None, "evidence %r could not be read: %s" % (path, e.__class__.__name__)
    shown = "~" + real[len(home):] if real.startswith(home + os.sep) else real
    return "%s sha256:%s" % (shown, h.hexdigest()[:12]), None
