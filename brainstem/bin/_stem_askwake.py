"""_stem_askwake — when an ask is resolved, wake the session waiting on it. By hook, not by agent.

The operator, 2026-10-23: "do we have a mechanism for when asks are completed they
trigger work thats waiting?" There was none: a session learned its answer only
if an agent relayed it. A reviewer's guardrail A8 sets the shape:

  * the WAITER registers the wait, in a file it owns:
        <state>/waits/<session>.json      {"asks": ["20261023-a1b2c3", ...]}
    (`stem-wait ASK_ID` writes it for the calling session). The session woken is
    the file's own name, so whoever MINTS an ask cannot steer its answer into
    some other pane;
  * resolution is the ordinary `ask-resolved` bus line, from wherever it came;
  * stemd's hook queues ONE message to the waiter through the normal send queue
    (dialog refusal, typed-composer hold, send-verify), never keystrokes
    outside it, and appends `ask-woke {ask, session, mid}`;
  * `ask-woke` makes the wake exactly-once: on restart the hook re-reads the
    bus, sees which (ask, session) pairs were already woken, and wakes only the
    rest, including any resolution that landed while stemd was down.

The message is a fixed template, `[ask:<id> resolved] <resolution text>`. The
text is the resolver's, which is the point: the waiter is meant to read it.

THE BUS HAS NO AUTHENTICATED SENDER. Anything that can append to it can append
`ask-resolved`, and this hook would wake the waiter with that text. True of every
ask today; P3 (signed decisions) closes it. A wake says "the bus says this was
answered", never "the operator said this".

SHIPS OFF: enabled only by <state>/ask-wake.json {"enabled": true}, and
STEM_ASK_WAKE=off overrides it. Re-read every cycle.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

CONFIG_FILE = "ask-wake.json"
WAITS_DIR = "waits"
WOKE = "ask-woke"
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
MAX_WAITS = 200                 # ask ids one wait file may hold
TEXT_MAX = 1500                 # resolution text carried in the wake message
_MARK = re.compile(rb'"state": "(ask-resolved|ask-woke)"')


def waits_dir(home=None):
    return os.path.join(home or C.state_home(), WAITS_DIR)


def enabled(home=None, env=None):
    """(on, reason_off)."""
    env = os.environ if env is None else env
    if str(env.get("STEM_ASK_WAKE", "")).lower() in ("0", "off", "false", "no"):
        return False, "STEM_ASK_WAKE=off"
    try:
        with open(os.path.join(home or C.state_home(), CONFIG_FILE), encoding="utf-8") as f:
            cfg = json.load(f)
    except OSError:
        return False, "no %s" % CONFIG_FILE
    except ValueError:
        return False, "%s does not parse" % CONFIG_FILE
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
        return False, "enabled is not true"
    return True, None


def read_waits(home=None):
    """{session: [ask ids]} from waits/<session>.json. A file whose name is not
    a session name, that is not a regular file, or that does not parse is
    skipped (and counted by the caller through `problems`)."""
    out, problems = {}, []
    d = waits_dir(home)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out, problems
    for n in names:
        if not n.endswith(".json"):
            continue
        session = n[:-5]
        if not SESSION_RE.match(session):
            problems.append(n)
            continue
        path = os.path.join(d, n)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            problems.append(n)
            continue
        try:
            import stat
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                problems.append(n)
                continue
            if os.name != "nt":          # Windows: no O_NONBLOCK was set, and set_blocking on a regular file is WinError 87
                os.set_blocking(fd, True)
            with os.fdopen(fd, encoding="utf-8") as f:
                fd = None
                doc = json.loads(f.read(64 * 1024))
        except (OSError, ValueError):
            problems.append(n)
            continue
        finally:
            if fd is not None:
                os.close(fd)
        asks = doc.get("asks") if isinstance(doc, dict) else None
        if not isinstance(asks, list):
            problems.append(n)
            continue
        out[session] = [a for a in asks[:MAX_WAITS] if isinstance(a, str) and ASK_ID_RE.match(a)]
    return out, problems


def add_wait(session, ask_id, home=None):
    """Register `session` as waiting on `ask_id` (idempotent). Returns the list."""
    if not SESSION_RE.match(session or "") or not ASK_ID_RE.match(ask_id or ""):
        raise ValueError("bad session or ask id")
    d = waits_dir(home)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, session + ".json")
    try:
        with open(path, encoding="utf-8") as f:
            asks = json.load(f).get("asks") or []
    except (OSError, ValueError, AttributeError):
        asks = []
    if ask_id not in asks:
        asks.append(ask_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"asks": asks[-MAX_WAITS:]}, f)
    os.replace(tmp, path)
    return asks


def wake_text(ask_id, text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:TEXT_MAX]
    return "[ask:%s resolved] %s" % (ask_id, text or "(no text)")


class AskWake(object):
    """The hook's state: which asks are resolved (and with what text) and which
    (ask, session) pairs were already woken, folded from the bus by offset.
    Only `ask-resolved` and `ask-woke` lines are parsed at all."""

    def __init__(self, path_fn=None, home=None, env=None, log=None):
        self.path_fn = path_fn or C.events_path
        self.home, self.env = home, env
        self.log = log or (lambda m: sys.stderr.write("stemd: ask-wake: %s\n" % m))
        self.ino, self.offset, self.head = None, 0, b""
        self.kept = C.KeptFd()  # the bus descriptor, kept between polls (C.KeptFd)
        self.resolved = {}      # ask id -> resolution text
        self.woke = set()       # (ask id, session)
        self.off_reason = None

    def poll(self):
        try:
            with self.kept.open(self.path_fn()) as f:
                st = os.fstat(f.fileno())
                head = f.read(4096)
                if (st.st_ino != self.ino or st.st_size < self.offset
                        or head[:len(self.head)] != self.head):
                    self.ino, self.offset, self.resolved, self.woke = st.st_ino, 0, {}, set()
                f.seek(self.offset)
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    self.offset += len(line)
                    m = _MARK.search(line)
                    if m:
                        self._fold(m.group(1), line)
                self.head = head[:min(len(head), self.offset)]
        except OSError:
            pass

    def _fold(self, state, line):
        ev = C.parse_event(line.decode("utf-8", "replace"))
        ask = ev.get("ask") if ev else None
        if not isinstance(ask, dict) or not isinstance(ask.get("id"), str):
            return
        if state == b"ask-resolved":
            if C.advisory_dismissal(ask):
                # an UNSIGNED "dismissed" closes nothing (card dismiss): the ask is
                # still open, so its waiter is not woken by it
                return
            self.resolved[ask["id"]] = ask.get("text") if isinstance(ask.get("text"), str) else ""
        elif isinstance(ev.get("session"), str):
            self.woke.add((ask["id"], ev["session"]))

    def step(self, enqueue):
        """One cycle. `enqueue(session, text)` returns a message id, or None if
        the session cannot be addressed now (it is then retried next cycle).
        Returns [(ask id, session, mid)] woken this cycle."""
        on, off = enabled(self.home, self.env)
        if not on:
            if off != self.off_reason:
                self.log("off (%s)" % off)
            self.off_reason = off
            return []
        self.off_reason = None
        self.poll()
        waits, problems = read_waits(self.home)
        done = []
        for session, asks in sorted(waits.items()):
            for aid in asks:
                if aid not in self.resolved or (aid, session) in self.woke:
                    continue
                mid = enqueue(session, wake_text(aid, self.resolved[aid]))
                if not mid:
                    continue
                C.append_event({"ts": int(time.time()), "session": session, "window": "",
                                "state": WOKE, "msg": "woke %s for ask %s" % (session, aid),
                                "cwd": "", "ntype": "", "source": "stemd",
                                "ask": {"id": aid}, "mid": mid})
                self.woke.add((aid, session))
                done.append((aid, session, mid))
        return done

    def loop(self, enqueue, stop, every=2.0):
        while not stop.is_set():
            try:
                self.step(enqueue)
            except Exception as e:      # never take stemd down
                self.log("cycle failed: %s" % type(e).__name__)
            stop.wait(every)
