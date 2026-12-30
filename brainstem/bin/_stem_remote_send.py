"""_stem_remote_send: the TARGET side of a send into a session on another host (H1, the remote half).

The design is katra/tasks/2026-11-29-h1-remote-half-sending-into-a-session-on-another-host.md, way A: the sender records one
`send-requested` line on ITS OWN bus; the federation carries it to the target's bus; the target's stemd reads it from there
and runs the request through its ordinary local `enqueue` (the door, the journal, the guard, the typing). Nothing here types.
Nothing here opens a port. The only thing this module does is decide whether a line that arrived may be handed to the door.

THE BUS HAS NO AUTHENTICATED SENDER, so identity is taken from the one thing a sender cannot write for itself: the `origin`
the federation mirror stamps on a line it carried. A line with no `origin` was written on THIS machine and is refused (typing
locally has `stem-send`); a claimed `from_host` in the body is shown, never trusted. The origin must be in the operator's allow
file, which is the same kind of trust file as `lease-relays`: `$CC_COCKPIT_STATE/send-hosts`, counted only when it is a regular
file owned by this user that group and other cannot write (the ONE test, `_stem_winacl.trust_problem`). Each line is
`host session[,session...]`: the sending host and the EXACT session names on this machine it may type into, `#` comments.
A bare host with no sessions allows nothing. Absent, empty or unsafe means NO remote typing at all: that is the default.

WHAT MAY NEVER BE A TARGET, listed or not (the H1 review's condition 5): a session whose pane carries a role (`@cc_role`; the
Conductor's does), the session named `conductor`, every session on the operator's personal list (`personal-sessions.json`;
unreadable counts as listing everything), and every name in `$CC_COCKPIT_STATE/remote-send-never` (an owner-only file, one
session per line: where an operator names the rest of its control sessions). A remote send also never types into a dead pane.

WHAT IS TYPED (condition 1): the text cleaned as a mid-turn note is (no ESC, CR/LF/TAB become a space, no other C0, DEL or C1
character, U+2028/U+2029 become a space, no Unicode format character (Cf: zero-width space, bidi) except the two joiners ZWNJ/ZWJ,
which are text), and refused when, after that, its first visible character is `!` (a shell command in Claude Code), `/` (a slash command) or `#` (a
memory write). The text is never echoed back: every refusal and outcome names a fixed reason code (condition 7).

What a request must pass, in this order, each refusal a `send-request-refused` line carrying the request id and the reason
(so the sender sees the target's reason, not a timeout):
  shape      `rid`, `to_host`, `session`, `last_msg` (the text) are well formed; the cleaned text is not empty, fits one
             literal write and does not start with `!`, `/` or `#`
  addressed  `to_host` is this host (a line for another host is not ours and gets no answer)
  origin     the line was carried here (has `origin`) and `origin` is in the allow file
  session    the allow file lists this session for that origin, and it is not one that may never be a target
  signed     the conductor signed it: `sig` verifies against `sig_pub`, whose fingerprint is the conductor this machine pinned
  not killed the machine is not switched off (`switched-off`), and the request was not signed at or before the conductor's
             last kill as galaxy-brain recorded it (`stopped-by-kill`): a kill stops what was signed before it for good
  fresh      the request is no older than EXPIRES_S (a request that sat for hours is not typed)
  once       the request id has not been claimed before. Every answered request is claimed, a refusal as well as an accept,
             so a restart that re-reads the bus neither types twice nor repeats a refusal. The claim is written (and flushed)
             to `send-requests-seen` BEFORE the door is called, so a crash between the two types at most once
then the door (`enqueue`) decides as it does for a local send: a dialog, a missing session, a busy composer is its verdict, and
it comes back as `send-request-refused` (door refused) or `send-request-accepted` with the queued message id. The `sent` or
`send-refused` line the queue writes later carries the same message id, and that is what the sender waits for.

Exit codes and bus kinds are documented in schema/events.md.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402
import _stem_json as J  # noqa: E402

REQUESTED = "send-requested"
ACCEPTED = "send-request-accepted"
REFUSED = "send-request-refused"
OUTCOME = "send-request-outcome"
STATES = (REQUESTED, ACCEPTED, REFUSED, OUTCOME)
#: The queue's terminal verdicts on a message (stemd's write queue): the first one seen for an accepted message is its outcome.
TERMINAL = ("sent", "send-refused", "send-lost", "send-superseded", "send-unsubmitted")
ALLOW_FILE = "send-hosts"
NEVER_FILE = "remote-send-never"
#: A first character that is not a message in Claude Code's composer: `!` runs a shell command, `/` a slash command, `#` writes
#: memory. Checked AFTER cleaning, so leading spaces or control bytes cannot hide one.
COMMAND_CHARS = "!/#"
SEEN_FILE = "send-requests-seen"
EXPIRES_S = 300
SOURCE = "remote-send"
RID_RE = re.compile(r"[0-9a-f]{12,32}\Z")
HOST_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SEEN_MAX = 20000            # claims kept; older ones are past EXPIRES_S anyway
#: THE SENDER'S CLOCK (the infrastructure owner's report, 2026-12-07: two requests to the laptop vanished with no answer). A request this machine
#: recorded that no target line has answered after this long is LOST: one `send-lost` line carrying its `rid`, and an alert
#: queued to the session that sent it. Ten minutes is twice EXPIRES_S: past it the target would refuse the request as stale.
LOST_AFTER_S = 600
LOST = "send-lost"


# The text as it may be typed by a remote sender: the rules of stemd's midturn_clean (review R2), for the same reasons. ESC
# sequences first (CSI, OSC, then any two-byte ESC x), so their parameter bytes go with them rather than surviving as text.
_ESC_SEQ = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
                      r"|\x1b[PX^_][^\x1b]*(?:\x1b\\)?|\x1b[^\x1b]?", re.S)
_SPACE = re.compile(r"[\r\n\t\v\f\u2028\u2029]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


#: The two format characters that are TEXT, not disguise: ZERO WIDTH NON-JOINER (Persian, Indic scripts) and ZERO WIDTH JOINER
#: (emoji sequences such as a family or a profession: without it one emoji arrives as several). Kept in what is typed (the
#: security ruling of 2026-12-08 21:07Z, finding F2 on 8f23ba31) and skipped by the leading-character probe.
JOINERS = "\u200c\u200d"


def _no_format_chars(t):
    """Drop every Unicode format character (category Cf) EXCEPT the two joiners (JOINERS): the zero-width space (U+200B), the
    BOM (U+FEFF), the bidi embeddings and overrides (U+202A-U+202E) and isolates (U+2066-U+2069), and the rest of Cf.
    Invisible in a composer, so one would hide or reorder what a reader sees while Claude Code still sees what follows."""
    return "".join(ch for ch in t if ch in JOINERS or unicodedata.category(ch) != "Cf")


def clean(text):
    """No ESC (an interrupt), no CR or LF (a submit; U+2028/U+2029 too become a space), no other C0, DEL or C1 key, no
    format character (Unicode Cf) other than ZWNJ/ZWJ, which are kept; runs of spaces folded; trimmed. The
    leading-character check is `leading_char` on THIS result."""
    t = _ESC_SEQ.sub("", text or "")
    t = _SPACE.sub(" ", t)
    t = _CONTROL.sub("", t)
    t = _no_format_chars(t)
    return re.sub(r" {2,}", " ", t).strip()


def leading_char(t):
    """THE LEADING-CHARACTER PROBE: the first character of `t` that is neither white space nor a format character (Cf, the
    kept joiners included; U+2028/U+2029 are white space here), or "". A `!`, `/` or `#` behind any run of invisible
    characters is still found, so a joiner kept in the text can never hide one."""
    for ch in t or "":
        if ch.isspace() or ch in "\u2028\u2029" or unicodedata.category(ch) == "Cf":
            continue
        return ch
    return ""


def text_problem(text):
    """(code, cleaned): "" and the cleaned text when it may be typed; else the reason code. The sender asks the same question
    before recording a request, so a refusal is seen at once rather than after a round trip."""
    if not isinstance(text, str):
        return "no-text", ""
    t = clean(text)
    first = leading_char(t)
    if not first:
        return "no-text", t                  # nothing visible to type (empty, or joiners and spaces only)
    if first in COMMAND_CHARS:
        return "leading-command-char", t
    if C.type_size(t) > C.TYPE_BYTES_MAX:
        return "too-long", t
    return "", t


def _unsafe(path, why):
    sys.stderr.write("stemd: %s ignored (%s); no remote typing is allowed\n" % (path, why))
    return None


def _read_trusted(path):
    """The text of an operator-owned file (regular, this user's, not group- or other-writable, at most 64 KiB), "" when it is
    absent, None when it is there but unsafe (said on stderr)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return ""
    except OSError as e:
        return _unsafe(path, "cannot open: %s" % (e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return _unsafe(path, "not a regular file")
        import _stem_winacl as WACL
        why = WACL.trust_problem(st, path)
        if why:
            return _unsafe(path, why)
        try:
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
                fd = None
                text = f.read(65536 + 1)
        except OSError:
            return _unsafe(path, "unreadable")
    finally:
        if fd is not None:
            os.close(fd)
    if len(text) > 65536 or st.st_size > 65536:   # BYTES too (text mode counts characters); a cut last line could be a valid PREFIX of a name: refuse, never parse part
        return _unsafe(path, "over 64 KiB; refused")
    return text


def read_allow(path):
    """{host: {session, ...}} from an operator-owned `send-hosts` file; empty when it is absent, unsafe or empty.

    Each line is `host session[,session...]` (commas or spaces between sessions). Host names are lowercased; session names are
    exact. A bare host allows no session, and a malformed name is dropped, never guessed at."""
    text = _read_trusted(path)
    out = {}
    for line in (text or "").splitlines():
        bits = line.split("#", 1)[0].replace(",", " ").split()
        if not bits:
            continue
        host = bits[0].lower()
        if not HOST_RE.match(host):
            continue
        out.setdefault(host, set()).update(b for b in bits[1:] if b == "*" or SESSION_RE.match(b))
    return out


# ----- THE SWITCHES (the default-on ruling of 2026-12-08, section 5: opt-out > kill switch > send-hosts) ---------------------
#: A machine's own opt-out, in either state dir (brainstem's or galaxy-brain's): anything at this name refuses every remote send
#: on that machine, sent or received, whatever else is configured. On the conductor it is also the FLEET kill switch: its stemd
#: signs nothing, its mirror carries nothing, and its bus answers say "off", which each runner records as FLEET_OFF_MARK.
OFF_FILE = "remote-send-off"
#: Written by a runner's galaxy-brain unless the conductor's last authenticated bus answer said remote send is on.
FLEET_OFF_MARK = "remote-send-fleet-off"


def off_problem(*states):
    """"" when no opt-out applies; else why remote send is off here (the first that applies)."""
    for d in states:
        if d and os.path.lexists(os.path.join(d, OFF_FILE)):
            return "opt-out file %s" % os.path.join(d, OFF_FILE)
    return ""


def fleet_off(gb_state):
    """True while this runner's galaxy-brain holds the conductor's kill mark: set when a bus answer did not say "on", or said
    it without the conductor's signed proof; cleared only by that proof (galaxybrain/runner.py note_remote_send)."""
    return bool(gb_state) and os.path.lexists(os.path.join(gb_state, FLEET_OFF_MARK))


#: The conductor's kill epoch as this machine's galaxy-brain recorded it from the conductor's last signed proof (whole seconds,
#: the conductor's clock): the last moment the conductor's kill was on. A request signed at or before it is refused
#: (`stopped-by-kill`) whatever the mark says now, so a request signed before a kill can never be typed after it is lifted
#: (finding F7 of the #2 review of 8f23ba31). galaxybrain/remotesig.py writes and reads the same file.
KILL_EPOCH_FILE = "remote-send-kill-epoch"


def read_kill_epoch(gb_state):
    """The recorded kill epoch, 0 when there is none. A record that is there but is not a number counts as its own
    modification time (refusing what came before an unreadable record is the safe reading)."""
    path = os.path.join(gb_state or "", KILL_EPOCH_FILE)
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            raw = f.read(64).strip()
    except FileNotFoundError:
        return 0
    except OSError:
        raw = ""
    if raw.isdigit() and len(raw) <= 12:
        return int(raw)
    try:
        return int(os.lstat(path).st_mtime) + 1
    except OSError:
        return 0


# ----- THE TEXT, OFF THE BUS (the ruling, section 4: `last_msg` never crosses machines) --------------------------------------
# The sender keeps the text in an owner-only file in its galaxy-brain state, named by the request id; the signed line carries only
# `text_sha256`. A runner's galaxy-brain fetches it from the conductor over its per-node link, checks the sha and keeps the same
# record; this module reads it there, checks the sha again, and the caller deletes it once claimed. galaxybrain/remotesig.py
# writes and reads the same shape.
TEXT_DIR = "remote-send-texts"
TEXT_TTL = 600
TEXT_MAX = 65536
#: The security review: an UNCLAIMED text is swept this long after it was written, not TEXT_TTL. A text is no use after
#: its request expires: a target refuses a request more than EXPIRES_S (300 s) old by its own clock, and one dated more than
#: 60 s ahead of it, so no target can type a request later than EXPIRES_S + 60 s after the sender signed it. 120 s past
#: EXPIRES_S keeps a margin for the mirror and the runner's fetch. TEXT_TTL (600) stays: it is what read_text, and
#: galaxy-brain's own reader and route, accept, and this shorter sweep only removes the file sooner.
TEXT_SWEEP_S = EXPIRES_S + 120


def scrub_unlink(path):
    """Overwrite a kept text with zeros, flush it to disk, then unlink it. Best effort, never raises; a symlink (or anything
    that is not a regular file) is only unlinked, never followed or written through.

    WHAT THIS DOES NOT GUARANTEE: on a copy-on-write filesystem (btrfs, ZFS, APFS) and on any filesystem with snapshots, the
    zeros go to NEW blocks and the old ones keep the text until they are reused or the snapshot is dropped; on an SSD the
    flash translation layer remaps writes, so the old cells can still hold it; a journal (data=journal) or a backup taken
    while the file existed holds a copy too. It narrows the window on a plain ext4/xfs disk and stops the name from
    resolving at once; it is not secure erasure. The backup must exclude TEXT_DIR (docs/REMOTE-SEND.md)."""
    try:
        fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))   # a FIFO never blocks us
    except OSError:
        fd = None
    if fd is not None:
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode) and 0 < st.st_size <= TEXT_MAX:
                os.write(fd, b"\0" * st.st_size)
                os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)
    try:
        os.unlink(path)
        return True
    except OSError:
        return False


def text_path(gb_state, rid):
    return os.path.join(gb_state, TEXT_DIR, rid + ".json")


def store_text(gb_state, rid, to_host, text, ts):
    """"" or a problem. 0700 directory, 0600 file, created exclusively, never through a symlink."""
    if not RID_RE.match(rid or ""):
        return "malformed request id"
    try:
        path = text_path(gb_state, rid)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"rid": rid, "to_host": str(to_host or "").lower(), "ts": int(ts), "text": text}))
        return ""
    except OSError as e:
        return "could not keep the text: %s" % (e.strerror or e)


def read_text(gb_state, rid, now):
    """The text for `rid` when its record is an owner-only regular file, fresh and well formed; else None."""
    if not gb_state or not RID_RE.match(rid or ""):
        return None
    try:
        fd = os.open(text_path(gb_state, rid), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > TEXT_MAX:
            return None
        import _stem_winacl as WACL
        if WACL.trust_problem(st, text_path(gb_state, rid)) or (os.name != "nt" and st.st_mode & 0o077):
            return None
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = None
            rec = json.loads(f.read(TEXT_MAX + 1))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        if fd is not None:
            os.close(fd)
    if not isinstance(rec, dict) or rec.get("rid") != rid or not isinstance(rec.get("text"), str) \
            or not isinstance(rec.get("ts"), int) or abs(now - rec["ts"]) > TEXT_TTL:
        return None
    return rec["text"]


def drop_text(gb_state, rid):
    """Scrub and remove the kept text for `rid`(overwritten before the unlink, best effort; see scrub_unlink)."""
    if gb_state and RID_RE.match(rid or ""):
        scrub_unlink(text_path(gb_state, rid))


def sweep_texts(gb_state, now):
    """Scrub and remove text records past TEXT_SWEEP_S (a request that was never claimed; sooner than TEXT_TTL,
    overwritten before the unlink). Returns how many."""
    n = 0
    d = os.path.join(gb_state or "", TEXT_DIR)
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    for name in names:
        p = os.path.join(d, name)
        try:
            if now - os.lstat(p).st_mtime > TEXT_SWEEP_S and scrub_unlink(p):
                n += 1
        except OSError:
            pass
    return n


def text_sha256(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


# ----- THE CONDUCTOR'S SIGNATURE (condition 2) -----------------------------------------------------------------------
# A request is typed only when the conductor signed it. The conductor's stemd signs every `send-requested` line it records with
# galaxy-brain's own Ed25519 identity key (`<GB_STATE>/peer/key`, through `ssh-keygen -Y sign`, the tool that made the key) over a
# canonical payload: the request id, target host, session, time, the sha256 of the text and `signer` (the signing machine's gb
# fingerprint, set by `sign` from the identity it signs with). The line carries the signature (`sig`), the signing key's public
# line (`sig_pub`) and `signer`. A verifier trusts that key only when its fingerprint AND `signer` are the conductor
# fingerprint pinned in its own galaxy-brain `conductor.json`, and refuses when the signature, the pin or `ssh-keygen` is
# missing. So a machine that answers at the conductor's address, or a line that names a third machine, types nothing, and the
# conductor signs nothing while the fleet switch is off. galaxybrain/remotesig.py verifies the same bytes (test vectors in both).
SIG_NAMESPACE = "gb-remote-send@v1"
SIG_MAX = 4096
PUB_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{60,80}={0,2}\Z")


def signed_payload(ev):
    """The exact bytes signed for a request: canonical JSON, keys sorted, no spaces, ASCII. The text is not on the line; its
    sha256 (`text_sha256`) is, and that is what is signed. So is `signer`, the signing machine's gb fingerprint, so a
    signature cannot be re-presented under another machine's name."""
    sha = ev.get("text_sha256") if isinstance(ev.get("text_sha256"), str) else ""
    signer = ev.get("signer") if isinstance(ev.get("signer"), str) else ""
    body = {"v": 3, "signer": signer, "rid": str(ev.get("rid") or ""), "to_host": str(ev.get("to_host") or "").strip().lower(),
            "session": str(ev.get("session") or ""), "ts": ev.get("ts") if isinstance(ev.get("ts"), int) else -1,
            "text_sha256": sha}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def pub_fingerprint(pub):
    """`SHA256:<unpadded base64>` of an `ssh-ed25519 <base64>` line's key blob (what `ssh-keygen -lf` prints), or ""."""
    bits = (pub or "").split()
    if len(bits) < 2:
        return ""
    try:
        blob = base64.b64decode(bits[1], validate=True)
    except (ValueError, TypeError):
        return ""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def sign(ev, gb_state, keygen=None):
    """(sig, pub, problem): this machine's signature over the request and its public line, or a problem. Never raises.
    Sets `ev["signer"]` to the fingerprint of the key it signs with (signed too); on a problem `signer` is removed."""
    ev.pop("signer", None)
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "", "", "no ssh-keygen to sign with"
    key = os.path.join(gb_state, "peer", "key")
    try:
        with open(os.path.join(gb_state, "peer", "pub"), encoding="ascii") as f:
            pub = " ".join(f.read(1024).split()[:2])
    except (OSError, UnicodeDecodeError):
        return "", "", "no galaxy-brain identity (peer/pub) to sign with"
    if not PUB_RE.match(pub) or not os.path.isfile(key):
        return "", "", "the galaxy-brain identity is not an Ed25519 ssh key"
    ev["signer"] = pub_fingerprint(pub)
    try:
        r = subprocess.run([keygen, "-Y", "sign", "-q", "-f", key, "-n", SIG_NAMESPACE], input=signed_payload(ev),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        ev.pop("signer", None)
        return "", "", "ssh-keygen could not sign: %s" % e
    sig = r.stdout.decode("ascii", "replace").strip()
    if r.returncode != 0 or not sig.startswith("-----BEGIN SSH SIGNATURE-----") or len(sig) > SIG_MAX:
        ev.pop("signer", None)
        return "", "", "ssh-keygen could not sign (rc %d)" % r.returncode
    return sig, pub, ""


def verify(ev, pinned, keygen=None):
    """"" when `ev` carries a valid signature by the key whose fingerprint is `pinned`; else a reason code."""
    if not pinned:
        return "no-pinned-conductor"
    sig, pub = ev.get("sig"), ev.get("sig_pub")
    if not isinstance(sig, str) or not isinstance(pub, str) or not sig or not pub:
        return "unsigned"
    if len(sig) > SIG_MAX or not PUB_RE.match(pub) or not sig.startswith("-----BEGIN SSH SIGNATURE-----"):
        return "bad-signature"
    if pub_fingerprint(pub) != pinned or ev.get("signer") != pinned:
        return "not-the-conductor"
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "no-ssh-keygen"
    d = tempfile.mkdtemp(prefix="stem-rsig-")
    try:
        signers, sigf = os.path.join(d, "allowed"), os.path.join(d, "sig")
        with open(signers, "w", encoding="ascii") as f:
            f.write('conductor namespaces="%s" %s\n' % (SIG_NAMESPACE, pub))
        with open(sigf, "w", encoding="ascii") as f:
            f.write(sig + "\n")
        r = subprocess.run([keygen, "-Y", "verify", "-f", signers, "-I", "conductor", "-n", SIG_NAMESPACE, "-s", sigf],
                           input=signed_payload(ev), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        return "" if r.returncode == 0 else "bad-signature"
    except (OSError, subprocess.SubprocessError, UnicodeEncodeError):
        return "bad-signature"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def pinned_conductor(gb_state):
    """The conductor fingerprint this machine's galaxy-brain pinned (`conductor.json`'s `fingerprint`), or ""."""
    try:
        with open(os.path.join(gb_state, "conductor.json"), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return ""
    fp = rec.get("fingerprint") if isinstance(rec, dict) else None
    return fp.strip() if isinstance(fp, str) and fp.strip().startswith("SHA256:") else ""


#: THE DEFAULT for remote send: True = ON for the fleet-admitted, per-node-authenticated, pinned conductor->runner link (with no
#: `send-hosts` file the target allows its pinned conductor, every non-protected session); False = the per-pair opt-in of sha #1
#: (with no `send-hosts` nothing is allowed, and galaxy-brain's intake takes nothing in without its `remote-send-intake` file).
#: The default-on ruling of 2026-12-08 (bosun/RULING-gb-remote-send-default-on-2026-12-08.md) defines True, but the security
#: owner's ruling for merging M1 to main (2026-12-09) ships False: default-on waits for the operator lifting the H1 hold in his
#: own words (that ruling's step 4). It MUST agree with galaxy-brain's `galaxybrain/remotesig.REMOTE_SEND_DEFAULT_ON`: the two
#: halves of one switch. The opt-out file (OFF_FILE) and the conductor's kill switch win over it either way, and `send-hosts`,
#: when present, replaces it.
REMOTE_SEND_DEFAULT_ON = False


def default_allow(gb_state):
    """THE V1 DEFAULT (the default-on ruling, sections 1-2): with no send-hosts file, the one host allowed is this machine's
    pinned conductor (galaxy-brain's conductor.json: its name and fingerprint), and only while this machine reaches it with a
    per-node credential (peer-creds/<fingerprint>), never the legacy token. Every session is a candidate (`*`); the protected
    ones are still refused. A machine with no conductor (a fresh install, or the conductor itself) allows nothing, and so
    does every machine while REMOTE_SEND_DEFAULT_ON is False (then only `send-hosts` allows)."""
    if not REMOTE_SEND_DEFAULT_ON:
        return {}
    try:
        with open(os.path.join(gb_state, "conductor.json"), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return {}
    name = str(rec.get("name") or "").strip().lower() if isinstance(rec, dict) else ""
    fp = pinned_conductor(gb_state)
    if not name or not HOST_RE.match(name) or not fp:
        return {}
    cred = "SHA256-" + fp[len("SHA256:"):].rstrip("=").replace("+", "-").replace("/", "_")
    if not os.path.isfile(os.path.join(gb_state, "peer-creds", cred)):
        return {}
    return {name: {"*"}}


def status(cc_state, gb_state):
    """What `stem-status --remote-send` prints: {"on", "why", "allowed": {host: [sessions]}, "sends": bool}. Read from the same
    files stemd reads; no daemon needed."""
    off = off_problem(cc_state, gb_state)
    if off:
        return {"on": False, "why": off, "allowed": {}, "sends": False}
    runner = os.path.exists(os.path.join(gb_state, "conductor.json"))
    if runner and fleet_off(gb_state):
        return {"on": False, "why": "the conductor's kill switch is on as this machine's galaxy-brain last recorded it, or the "
                                    "conductor's answer said on without its signed proof",
                "allowed": {}, "sends": False}
    ap = os.path.join(cc_state, ALLOW_FILE)
    if os.path.lexists(ap):
        allowed, why = read_allow(ap), "send-hosts (replaces the default)"
    else:
        allowed = default_allow(gb_state)
        why = "default: the pinned conductor over a per-node link" if allowed else (
            "opt-in build (REMOTE_SEND_DEFAULT_ON is False): nothing is allowed without send-hosts"
            if not REMOTE_SEND_DEFAULT_ON else
            "default, but no peer qualifies (no pinned conductor with a per-node credential)" if runner
            else "default: this machine has no conductor, so it accepts nothing")
    sends = not runner and os.path.isfile(os.path.join(gb_state, "peer", "key"))
    return {"on": bool(allowed) or sends, "why": why, "allowed": {h: sorted(v) for h, v in sorted(allowed.items())},
            "sends": sends}


def read_never(path):
    """The session names an operator-owned `remote-send-never` file lists. None when it is there but unsafe (then nothing may be
    typed: an unreadable refusal list refuses everything)."""
    text = _read_trusted(path)
    if text is None:
        return None
    return {w for line in text.splitlines() for w in line.split("#", 1)[0].split() if SESSION_RE.match(w)}


class _TwoOfOneKey(ValueError):
    """An object that names one key twice: Python would keep the last and say nothing."""


def _one_of_each(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise _TwoOfOneKey("a key is there twice")
        d[k] = v
    return d


def _session_name_ok(name):
    """A name a real session could have: not empty, no space around it, and no character that cannot be seen (control,
    format, unassigned, a line separator) or read (U+FFFD, a byte that was not UTF-8). Any of those is a slip that matches nothing."""
    return isinstance(name, str) and bool(name) and name == name.strip() \
        and not any(c == "\ufffd" or unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") for c in name)


def parse_personal(text):
    """(names, "") from the text of the operator's personal session list, or (None, reason) when it cannot be relied on.

    ONE PARSER for every path that types: remote send and mid-turn (stemd), the eye and the ssh door. Anything wrong makes the WHOLE
    list unreadable, which refuses, because a slip that is skipped protects nobody and says nothing. `{"sessions": []}` is a good list."""
    if not (text or "").strip():
        return None, "empty"
    try:
        doc = J.loads(text, object_pairs_hook=_one_of_each)
    except (J.TooDeep, RecursionError):
        return None, "too-deep"
    except _TwoOfOneKey:
        return None, "duplicate-key"
    except Exception:                               # noqa: BLE001 - whatever the parser raised, the list was not read
        return None, "not-json"
    plist = doc.get("sessions") if isinstance(doc, dict) else None
    if not isinstance(plist, list):
        return None, "no-sessions-list"
    if not all(isinstance(x, dict) and _session_name_ok(x.get("session")) for x in plist):
        return None, "bad-entry"
    return frozenset(x["session"] for x in plist), ""


def listed(session, names):
    """Is `session` on the personal list? ONE MATCH RULE for every path that types: the whole name, letter case aside."""
    return session.casefold() in {n.casefold() for n in names}


def protected(session, roles, personal, never):
    """The reason code when `session` may never be a remote target, else "". `roles` are the @cc_role values of its panes;
    `personal` and `never` are name sets, None when their file could not be read (which refuses everything)."""
    if session.lower() == "conductor" or any(r for r in (roles or ())):
        return "protected-session"
    if personal is None or never is None:
        return "protected-list-unreadable"
    if listed(session, personal) or session in never:
        return "protected-session"
    return ""


class Seen(object):
    """The claimed request ids: a file in the state dir, appended and flushed before the door is called."""

    def __init__(self, path, max_ids=None):
        self.path = path
        self.max_ids = max_ids or SEEN_MAX
        self.order = []                              # oldest first: what the file holds, de-duplicated
        self.ids = set()
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for l in f:
                    rid = l.strip()
                    if RID_RE.match(rid) and rid not in self.ids:
                        self.ids.add(rid)
                        self.order.append(rid)
        except OSError:
            pass
        if len(self.order) > self.max_ids:
            self._trim()

    def _trim(self):
        """Keep the newest max_ids claims (older ones are long past EXPIRES_S, so a replay of them is refused as expired
        anyway) and rewrite the file to match: written aside, flushed, then renamed over it. A failed rewrite keeps the old file
        (still correct, only longer)."""
        self.order = self.order[-self.max_ids:]
        self.ids = set(self.order)
        tmp = self.path + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, "".join(r + "\n" for r in self.order).encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def claim(self, rid):
        """True when `rid` was not claimed before and is now; False when it was, or when the claim could not be written
        (a request that cannot be recorded is not typed)."""
        if rid in self.ids:
            return False
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, (rid + "\n").encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            return False
        self.ids.add(rid)
        self.order.append(rid)
        if len(self.order) > self.max_ids:
            self._trim()
        return True


def judge(ev, host, allow, now, seen_has=None, verifier=None, texts=None, off="", kill_epoch=0):
    """(verdict, reason, request) for one bus event. verdict is None (not ours: no answer), or "refuse" with the reason, or
    "ok". The `once` check is NOT here: it is a claim, made by the caller at the moment it commits."""
    if not isinstance(ev, dict) or ev.get("state") != REQUESTED:
        return None, "", None
    to_host = str(ev.get("to_host") or "").strip().lower()
    if to_host != host:
        return None, "", None
    rid = str(ev.get("rid") or "")
    session = str(ev.get("session") or "")
    req = {"rid": rid, "session": session, "text": "", "signed": None,
           "origin": str(ev.get("origin") or "").strip().lower(), "claimed": str(ev.get("sender") or "")[:64]}
    if not RID_RE.match(rid):
        return "refuse", "malformed-request", req
    if not SESSION_RE.match(session):
        return "refuse", "malformed-session", req
    if off:
        return "refuse", "switched-off", req
    ts = ev.get("ts")
    if kill_epoch and isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts <= kill_epoch:
        return "refuse", "stopped-by-kill", req          # signed at or before the conductor's last kill: dead for good
    if not req["origin"]:
        return "refuse", "not-carried", req
    if req["origin"] not in allow:
        return "refuse", "host-not-allowed", req
    if session not in allow[req["origin"]] and "*" not in allow[req["origin"]]:
        return "refuse", "session-not-allowed", req
    ts = ev.get("ts")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or now - ts > EXPIRES_S:
        return "refuse", "expired", req
    if ts - now > 60:
        return "refuse", "future-dated", req
    why = verifier(ev) if verifier is not None else "unsigned"
    req["signed"] = not why                  # step() claims the rid only for a signed request
    if why:
        return "refuse", why, req
    # the text: never on the line (only its signed sha256); read from the owner-only record the runner kept
    text = texts(rid) if texts is not None else None
    if not isinstance(text, str):
        return "refuse", "text-unavailable", req
    if text_sha256(text) != ev.get("text_sha256"):
        return "refuse", "text-mismatch", req
    why, req["text"] = text_problem(text)
    if why:
        return "refuse", why, req
    return "ok", "", req


class Watch(object):
    """The SENDER side's open requests: what this machine asked another host to type and nobody has answered. Pure over bus
    lines; the caller emits what `due` returns. A request is this machine's own `send-requested` line (no `origin`); any
    ACCEPTED, REFUSED or OUTCOME line for its rid, from anywhere, answers it; and a `send-lost` line for it (no `origin`)
    means it was already declared, so a restart that re-reads the bus does not declare it twice."""

    def __init__(self):
        self.open = {}

    def feed(self, lines):
        for raw in lines:
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            if '"rid"' not in text:
                continue
            try:
                ev = json.loads(text)
            except ValueError:
                continue
            if not isinstance(ev, dict) or not isinstance(ev.get("rid"), str):
                continue
            state, rid, origin = ev.get("state"), ev["rid"], ev.get("origin")
            if state == REQUESTED and not origin and isinstance(ev.get("ts"), (int, float)):
                self.open[rid] = {"ts": ev["ts"], "host": str(ev.get("to_host") or ""),
                                  "session": str(ev.get("session") or ""), "sender": str(ev.get("sender") or "")}
            elif state in (ACCEPTED, REFUSED, OUTCOME) or (state == LOST and not origin):
                self.open.pop(rid, None)

    def due(self, now):
        """[(rid, request)] unanswered for LOST_AFTER_S or more, oldest first; they leave the watch."""
        out = sorted(((r, q) for r, q in self.open.items() if now - q["ts"] >= LOST_AFTER_S), key=lambda x: x[1]["ts"])
        for rid, _q in out:
            self.open.pop(rid, None)
        return out


def lost_event(rid, req, now):
    """The `send-lost` line for an unanswered request: under the TARGET session's name, as the request was."""
    mins = int(LOST_AFTER_S // 60)
    return {"ts": int(now), "session": req["session"], "window": "", "state": LOST, "source": SOURCE, "rid": rid,
            "to_host": req["host"], "sender": req["sender"],
            "msg": "remote send %s to %s on %s: NO ANSWER SEEN in %d min. %s never answered the request: its intake may be "
                   "off, the host name may not be the one it answers to, or its stemd may be down. Check before sending it again."
                   % (rid, req["session"], req["host"], mins, req["host"]),
            "cwd": "", "ntype": "", "last_msg": ""}


def lost_alert(rid, req):
    """The text queued to the sender's session when its request is declared lost."""
    return ("(stemd) Your remote send %s to %s on %s: no answer seen in %d min. Do not assume it landed; check with that "
            "machine (the Conductor's route to it) before sending it again." % (rid, req["session"], req["host"],
                                                                                int(LOST_AFTER_S // 60)))


#: What the door's refusal becomes on the way back: a fixed code, never the door's own words (they can carry pane text, such
#: as a dialog's question read off the screen; condition 7).
DOOR_CODES = (("no such session", "no-such-session"), ("text too long", "too-long"), ("ids", "ambiguous-target"))


def door_code(reply):
    err = str((reply or {}).get("error") or "")
    if (reply or {}).get("ids_collide"):
        return "ambiguous-target"
    for needle, code in DOOR_CODES:
        if err.startswith(needle):
            return code
    return "door-refused"


def result_event(state, req, host, reason="", mid=""):
    """An answer to the requester. `reason` is a fixed code (REFUSED only); no text of the request or of the pane is in it."""
    ev = {"ts": int(time.time()), "session": req["session"], "window": "", "state": state, "source": SOURCE,
          "rid": req["rid"], "to_host": req["origin"], "from_host": host,
          "msg": ("remote send %s: %s" % ("accepted" if state == ACCEPTED else "refused", reason or "queued")),
          "last_msg": ""}
    if state == REFUSED:
        ev["reason"] = reason or "door-refused"
    if mid:
        ev["mid"] = mid
    return ev


def step(lines, host, allow, seen, door, emit, now=None, outcomes=None, guard=None, verifier=None, texts=None, off="",
         kill_epoch=0, claimed=None):
    """Process complete bus lines (bytes or str). `door(session, text, actor)` is the local enqueue and returns its reply
    dict (`queued` or `error`); `emit(event)` appends to the bus. `guard(session)` is the protected-session check (a reason
    code, or ""); None refuses every session, so a caller that forgets it types nothing. Returns {"accepted": n, "refused": n}.
    `claimed`, when a list, gets the id of every request THIS call claimed (a signed request, answered once): the caller
    drops the kept text for those and no others (finding F4 of the #2 review of 8f23ba31)."""
    now = time.time() if now is None else now
    n = {"accepted": 0, "refused": 0}
    for raw in lines:
        try:
            ev = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
        except ValueError:
            continue
        verdict, why, req = judge(ev, host, allow, now, verifier=verifier, texts=texts, off=off, kill_epoch=kill_epoch)
        if verdict is None:
            continue
        if not RID_RE.match(req["rid"]):
            emit(result_event(REFUSED, req, host, why))     # nothing to claim: answered as it comes (one line, no id)
            n["refused"] += 1
            continue
        if verdict == "refuse" and req.get("signed") is None:
            # refused before judge reached the signature: is it the conductor's own request at all?
            req["signed"] = verifier is not None and not verifier(ev)
        if verdict == "refuse" and not req.get("signed"):
            # AN UNSIGNED (or badly signed) LINE NEVER CLAIMS ITS rid: anything that can write this bus could otherwise burn a
            # real request's id before it arrives. It is answered (a reason code) and left unclaimed; nothing is typed.
            emit(result_event(REFUSED, req, host, why))
            n["refused"] += 1
            continue
        if not seen.claim(req["rid"]):
            continue                      # already answered once (or cannot be recorded): never typed, never answered twice
        if claimed is not None:
            claimed.append(req["rid"])
        if verdict == "refuse":
            emit(result_event(REFUSED, req, host, why))
            n["refused"] += 1
            continue
        why = guard(req["session"]) if guard is not None else "protected-list-unreadable"
        if why:
            emit(result_event(REFUSED, req, host, why))
            n["refused"] += 1
            continue
        actor = "remote:%s:%s" % (req["origin"], req["claimed"] or "?")
        reply = door(req["session"], req["text"], actor) or {}
        queued = reply.get("queued") or {}
        if queued:
            emit(result_event(ACCEPTED, req, host, mid=str(queued.get("id") or "")))
            if outcomes is not None:
                outcomes.add(str(queued.get("id") or ""), req)
            n["accepted"] += 1
        else:
            emit(result_event(REFUSED, req, host, door_code(reply)))
            n["refused"] += 1
    return n


class Outcomes(object):
    """The last leg: the sender waits for what became of the message the target queued, and the queue's own `sent` or `send-refused`
    line stays on the target's bus (it carries no address, so nothing carries it back). So the target watches the message ids it
    accepted, and when the queue's first terminal line for one appears, writes ONE `send-request-outcome` addressed to the requester
    (`to_host`), carrying the request id and the queue's verdict. In memory only: a target that restarts between accepting and
    the verdict simply never answers, and the sender's `--wait` ends as "not confirmed" (exit 3), which is the honest state."""

    def __init__(self):
        self.watch = {}                     # mid -> request

    def add(self, mid, req):
        if mid:
            self.watch[mid] = req

    def pending(self):
        return bool(self.watch)

    def step(self, lines, host, emit):
        """Scan bus lines for terminal verdicts on watched messages; emit one outcome each. Returns how many."""
        n = 0
        for raw in lines:
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            if not any(m in text for m in self.watch):
                continue
            try:
                ev = json.loads(text)
            except ValueError:
                continue
            mid = ev.get("mid") if isinstance(ev, dict) else None
            if mid not in self.watch or ev.get("state") not in TERMINAL:
                continue
            req = self.watch.pop(mid)
            out = {"ts": int(time.time()), "session": req["session"], "window": "", "state": OUTCOME, "source": SOURCE,
                   "rid": req["rid"], "to_host": req["origin"], "from_host": host, "mid": mid,
                   "outcome": ev.get("state"), "msg": "remote send %s: %s" % (req["rid"], ev.get("state")), "last_msg": ""}
            if "verified" in ev:
                out["verified"] = ev["verified"]
            emit(out)
            n += 1
        return n
