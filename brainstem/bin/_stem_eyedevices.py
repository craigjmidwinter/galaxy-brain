"""_stem_eyedevices: stemd's side of the eye's device credentials (eye plan SC-03).

galaxy-brain owns the device store and its verifier (galaxybrain.eyedevices, written only by
`gb peer-token accept-device` and `revoke`). This module is what stemd does about that store,
so that what reaches the coordinating agent never depends on the CLI that wrote it (the security
review's C15), and so that a revoked device can never answer (the C4 ruling of 2026-12-23):

  * EVERY CHANGE WAKES. The CLI announces its own change with a `device-*` line.
    stemd re-reads the store whenever its stat key changes (C5: inode, size, mtime_ns,
    ctime_ns, mode, owner), diffs it against what it last saw, and writes
    `eye-device-changed {device, change, via: file}` for any change no announcement covered
    within ANNOUNCE_GRACE_S: an agent that appends a record by hand is reported, not trusted.
    An announcement covers a change ONLY when it is a local (un-mirrored) `device-*` line whose
    device AND kind both match that change, stamped no earlier than the store's previous read;
    any other change is reported. Every such line wakes by itself, so covering a change never
    makes it silent.
  * C5'S STATED LIMIT, AND ITS CLOSER. The stat key cannot see an edit made in place (no
    rename), of exactly the same size, inside one coarse ctime tick of the previous one. So
    every HASH_EVERY_S (5 min) the watch hashes the whole store (sha256 over both files); a
    hash that moved while the stat key did not re-reads the store, and the edit is reported as
    its device changes, or as `change: hash` when no device changed. Such an edit is seen
    within 5 minutes, not within a second.
  * A STORE THAT CANNOT BE CONSULTED FAILS CLOSED. Untrusted (a symlink, group or other bits,
    another owner, too large) or, while a labelled answer key depends on it, no store reader
    importable: one waking `eye-device-store-unavailable {reason}` per state change, and every
    labelled answer key is refused meanwhile (`_stem_operator`, at verify time).
  * A REVOKED DEVICE'S ANSWER KEY GOES. When a device is removed, rotated, or loses eye-act,
    stemd removes every answer-keys.json entry labelled with its name, as the file's owner,
    atomically (`_stem_operator.remove_labelled`), and writes `answer-key-removed`. It acts on
    what the STORE says, never on the line: a forged `device-revoked` with no tombstone behind
    it removes nothing. Until the entry is gone the key already reads as revoked at verify time
    (`_stem_operator.answer_keys`). `stem-keys remove LABEL` is the operator's manual path and
    writes the same line.
  * FOR THE DOOR (SC-02 calls these; nothing here serves a request): `first_use()` writes one
    waking `eye-device-first-use` for the first accepted request of each digest (C15), and
    `refused()` writes a waking `eye-auth-refused` for a refused bearer of the known format, at
    most one per device per minute and REFUSAL_PER_MINUTE in all (C16).

Every line carries identifiers only (a device name, a digest id, a closed code, a key id) and
WAKES: none of these kinds is in any _stem quiet set, which the selftest asserts with
C.quiet_info for these six and for galaxy-brain's four device kinds. `add_key()` writes a waking
`answer-key-changed` (change "added") for a device key enrolled by hand (`stem-keys add-device`).

What was last seen is kept in <state>/eye-devices.seen.json (0600: names, digest ids, scopes,
expiries and the digest ids already used; never a digest), so a change made while stemd was down
is reported and acted on when it starts. A missing seen file is an empty one: every device then
present is reported as added unless the bus shows it announced, which is loud and never quiet.

WHICH STORE READER. `gb_devices()` returns galaxybrain.eyedevices when it imports (a monorepo
or galaxy-brain install), else the vendored copy, _stem_vendor_eyedevices (a standalone brainstem
install: the security review chose vendoring the reader over trusting a key alone). The first one
that imports is kept for the life of the process, so the watch and the verify-time check never mix
the two; the watch logs once which it is, by name. The copy is byte-identical to upstream but for
its state_home(), which resolves the state home as galaxybrain.state_home does. brainstem only
READS the store: nothing here or in _stem_operator calls a writer (accept, revoke, note_seen and
the helpers behind them), and the selftest asserts it. With neither importable the store fails
closed as above.
"""
import json
import os
import re
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

CHANGED = "eye-device-changed"
FIRST_USE = "eye-device-first-use"
REFUSED = "eye-auth-refused"
KEY_REMOVED = "answer-key-removed"
#: An enrolment (`stem-keys add-device`): the D-12 kind, written here with change "added".
KEY_CHANGED = "answer-key-changed"
UNAVAILABLE = "eye-device-store-unavailable"
KINDS = (CHANGED, FIRST_USE, REFUSED, KEY_REMOVED, KEY_CHANGED, UNAVAILABLE)
#: galaxy-brain's announcing kinds, and the change each one announces (galaxybrain.events).
ANNOUNCED_BY = {"device-accepted": "added", "device-rotated": "rotated",
                "device-scope-granted": "scope-added", "device-revoked": "removed"}
GB_KINDS = tuple(sorted(ANNOUNCED_BY))
#: A change in the store after which the device may hold eye-act no longer.
LOSES_ACT = ("removed", "rotated", "scope-removed")
#: What the store must say of a device before its answer key is removed.
KEY_GONE_STATES = ("revoked", "live-read", "ambiguous")
#: verify_detail's reasons a refusal line may carry (C16: a known-format bearer only).
REFUSAL_REASONS = ("unknown", "revoked", "expired", "wrong-device", "store-unsafe")
REFUSAL_EVERY_S = 60
REFUSAL_PER_MINUTE = 10
SEEN_FILE = "eye-devices.seen.json"
ANNOUNCE_GRACE_S = 10
ANNOUNCE_KEEP_S = 600
#: How often the whole store is hashed, to catch what the stat key cannot (C5's stated limit).
HASH_EVERY_S = 300
FIRST_TAIL = 1 << 20
_MARK = re.compile(rb'"state": "(device-accepted|device-rotated|device-scope-granted|device-revoked)"')
_NAME_RE = re.compile(r"[a-z0-9-]{3,32}\Z")
_DIGEST_ID_RE = re.compile(r"d-[0-9a-f]{12}\Z")


#: The two store readers, by the name the watch logs. REAL is the package's module (the import
#: boundary allows this one module: tools/boundaries.json); VENDORED is brainstem's own copy of it.
READER_REAL = "galaxybrain.eyedevices"
READER_VENDORED = "_stem_vendor_eyedevices"
#: The store's writers (and the helpers only they reach). brainstem never calls one; the selftest
#: asserts it over bin/.
STORE_WRITERS = ("accept", "revoke", "note_seen", "_commit", "_write_lines", "_lock", "_writable_store")
#: The selftests that write a SCRATCH store (a temp GB_STATE) through a reader: the only writer calls allowed.
SCRATCH_STORE_SELFTESTS = ("_selftest_real", "_selftest_unknown_refuses")
#: The line in the vendored copy's header after which its body (the upstream file, one change) starts.
VENDOR_MARKER = b"# ---- vendored body below this line ----\n"
_reader = []                    # [(name, module)] once one imported: kept for the process
_reader_lock = threading.Lock()


def _load_real():
    from galaxybrain import eyedevices
    return eyedevices


def _load_vendored():
    import _stem_vendor_eyedevices
    return _stem_vendor_eyedevices


def pick_reader(loaders=None):
    """(name, module) of the first loader that imports, real before vendored; (None, None) when
    neither does. Uncached: gb_devices() keeps the first answer."""
    for name, load in loaders or ((READER_REAL, _load_real), (READER_VENDORED, _load_vendored)):
        try:
            return name, load()
        except Exception:       # noqa: BLE001 - not installed, or a version without it
            continue
    return None, None


def gb_devices():
    """The device store reader: galaxybrain.eyedevices when it imports, else the vendored copy;
    None when neither does (then every labelled key fails closed). The first reader that imports
    is kept for the process, so its callers never mix the two."""
    with _reader_lock:
        if not _reader:
            name, mod = pick_reader()
            if mod is None:
                return None
            _reader.append((name, mod))
        return _reader[0][1]


def reader_name():
    """READER_REAL or READER_VENDORED once gb_devices() has chosen, else None."""
    return _reader[0][0] if _reader else None


def line(state, payload_key, payload, msg, now=None):
    """One bus line for this module: no session (as answer-keys-mismatch), source stemd."""
    return {"ts": int(time.time() if now is None else now), "session": "", "window": "", "state": state,
            "msg": msg, "cwd": "", "ntype": "", "source": "stemd", "mid": "", "last_msg": "",
            payload_key: payload}


def key_removed_line(label, kids, via, now=None):
    return line(KEY_REMOVED, "answer_key", {"label": label, "kids": list(kids), "via": via},
                "answer key(s) %s labelled %s removed (%s)" % (",".join(kids), label, via), now)


def key_added_line(label, kid, via, now=None, assurance="click"):
    return line(KEY_CHANGED, "answer_key", {"change": "added", "label": label, "kids": [kid], "alg": "es256",
                                            "assurance": assurance, "via": via},
                "answer key %s (es256, %s) enrolled for device %s (%s)" % (kid, assurance, label, via), now)


def add_key(label, pub, credential_id, via, append=None, home=None, now=None, assurance="click"):
    """Enrol one device key (_stem_operator.add_device_key) and write the waking line. Returns the
    kid. Raises ValueError, with nothing written and no line, when the enrolment is refused. An
    enrolment nobody hears of is not made (S-4): when the bus append reports failure (False), the
    key is removed again and ValueError says so."""
    import _stem_operator as O
    kid = O.add_device_key(label, pub, credential_id, home=home, assurance=assurance)
    if (append or C.append_event)(key_added_line(label, kid, via, now, assurance)) is False:
        O.remove_labelled(label, home=home, kid=kid)       # this key alone: the device may hold another
        raise ValueError("the waking line could not be written; the key was removed again")
    return kid


def set_send_auth(label, value, via, append=None, home=None, now=None):
    """Set how `label`'s sends must be signed (_stem_operator.set_send_auth) and, when it changed, write one
    waking line. Returns the value it had. LOWERING it to `device` with no line written is undone and
    refused, as an enrolment is (S-4); raising it to `presence` stands either way."""
    import _stem_operator as O
    was = O.set_send_auth(label, value, home=home)
    if was != value:
        said = (append or C.append_event)(line(
            KEY_CHANGED, "answer_key", {"change": "send-auth", "label": label, "send_auth": value, "via": via},
            "eye device %s: sends now need %s (%s)" % (
                label, "presence every time" if value == "presence" else "its device key only", via), now))
        if said is False and value == "device":
            O.set_send_auth(label, was, home=home)
            raise ValueError("the waking line could not be written; the policy is unchanged")
    return was


def remove_keys(label, via, append=None, home=None, now=None, kid=None):
    """Remove every answer-keys.json entry labelled `label` (only `kid` when given) and, when one went, write the
    waking line. Returns the kids removed. Raises ValueError when the file cannot be rewritten
    (it is unsafe or malformed): the verify-time refusal still holds then."""
    import _stem_operator as O
    kids = O.remove_labelled(label, home=home, kid=kid)
    if kids:
        (append or C.append_event)(key_removed_line(label, kids, via, now))
    return kids


class Watch(object):
    """The watch. `step()` is one cycle; `loop()` runs it once a second. Thread-safe: the
    door's request threads call `first_use` and `refused` while the loop runs."""

    def __init__(self, home=None, ed=None, append=None, events_path=None, log=None, importer=None):
        self.home = home                    # the cockpit state home (None: C.state_home())
        self._ed = ed                       # a stand-in for galaxybrain.eyedevices (selftests)
        self._tried = float("-inf")
        self._import = importer or gb_devices   # a seam: the selftest makes the import fail
        self.append = append or C.append_event
        self.path_fn = events_path or C.events_path
        self.log = log or (lambda m: sys.stderr.write("stemd: eye-devices: %s\n" % m))
        self.lock = threading.RLock()
        self.ino, self.offset, self.head = None, 0, b""
        self.announced = []                 # [device, change, ts of the announcing line]
        self.pending = []                   # [device, change, noticed_at, previous read at]
        self.key = ("unset",)
        self.prev = None                    # {name: {digest_id, scopes, expires_at}}
        self.prev_at = 0                    # when `prev` was read from the store
        self.first = set()                  # digest ids already used at the door
        self.unavailable = None             # why the store cannot be consulted, or None
        self.hash = None                    # the store's sha256 when its stat key was last processed
        self.hash_at = None                 # when the store was last hashed
        self.key_checks = set()
        self.refusals = {}                  # device -> last ts
        self.refusal_times = []
        self.started = False
        self.seen_loaded = False
        self.said = set()

    def ed(self):
        if self._ed is None and time.time() - self._tried >= 60:
            self._tried = time.time()   # a failed import is retried once a minute
            self._ed = self._import()
            if self._ed is not None and self._import is gb_devices:
                self._say_once("device store reader: %s" % reader_name())
        return self._ed

    def _home(self):
        return self.home or C.state_home()

    def seen_path(self):
        return os.path.join(self._home(), SEEN_FILE)

    def _say_once(self, what):
        if what not in self.said:
            self.said.add(what)
            self.log(what)

    # -- the seen file --------------------------------------------------------------

    def _ensure_seen(self):
        """Load the seen file once: the last view of the store, when it was read, and the
        digest ids already used. Absent or unreadable is empty (so every device is news)."""
        if self.seen_loaded:
            return
        self.seen_loaded = True
        try:
            with open(self.seen_path(), encoding="utf-8") as f:
                doc = json.loads(f.read(1 << 20))
        except (OSError, ValueError):
            doc = None
        if not isinstance(doc, dict) or not isinstance(doc.get("devices"), dict):
            self.prev, self.prev_at = {}, 0
            return
        self.prev = dict((k, v) for k, v in doc["devices"].items()
                         if isinstance(k, str) and _NAME_RE.match(k) and isinstance(v, dict))
        at = doc.get("at")
        self.prev_at = at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0
        self.first |= set(x for x in doc.get("first_use") or []
                          if isinstance(x, str) and _DIGEST_ID_RE.match(x))

    def _save(self):
        doc = {"v": 1, "at": self.prev_at, "devices": self.prev or {}, "first_use": sorted(self.first)}
        target = self.seen_path()
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".tmp-eye-seen-")
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(json.dumps(doc, sort_keys=True) + "\n")
            os.replace(tmp, target)
        except OSError as e:
            self._say_once("could not write %s (%s)" % (SEEN_FILE, type(e).__name__))

    # -- the bus: which changes the CLI announced -------------------------------------

    def poll_bus(self, now):
        """Fold local `device-*` lines (never a mirrored one) appended since the last poll.
        The first poll reads only the last FIRST_TAIL bytes."""
        try:
            with open(self.path_fn(), "rb") as f:
                st = os.fstat(f.fileno())
                head = f.read(4096)
                if self.ino is None:
                    self.ino, self.offset = st.st_ino, max(0, st.st_size - FIRST_TAIL)
                    self.head = b""
                    if self.offset:
                        f.seek(self.offset - 1)
                        skip = f.readline()                 # finish the partial line
                        self.offset += len(skip) - 1
                elif (st.st_ino != self.ino or st.st_size < self.offset
                      or head[:len(self.head)] != self.head):
                    self.ino, self.offset = st.st_ino, 0    # replaced or rewritten: read it again
                f.seek(self.offset)
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break
                    self.offset += len(raw)
                    m = _MARK.search(raw)
                    if m:
                        self._fold(raw, now)
                self.head = head[:min(len(head), self.offset)]
        except OSError:
            pass
        self.announced = [a for a in self.announced if now - a[2] <= ANNOUNCE_KEEP_S]

    def _fold(self, raw, now):
        ev = C.parse_event(raw.decode("utf-8", "replace"))
        # Any local writer's line counts, not only the CLI's: a device-* line WAKES whoever wrote
        # it, so letting it cover a change can never make that change silent, only one line
        # instead of two. A mirrored line (it has `origin`) is another machine's store: never.
        if not ev or "origin" in ev:
            return
        change = ANNOUNCED_BY.get(ev.get("state"))
        dev = ev.get("dev")
        if change and isinstance(dev, dict) and isinstance(dev.get("device"), str):
            ts = ev.get("ts")
            ts = ts if isinstance(ts, int) and not isinstance(ts, bool) else int(now)
            self.announced.append([dev["device"], change, ts])
            if change in LOSES_ACT or dev.get("dropped_eye_act"):
                self.key_checks.add(dev["device"])

    def _covered(self, device, change, since):
        """True (and the announcement spent) when a line announced this change no earlier than
        the store was last read (`since`, two seconds of slack): an old line never covers a new
        change, so a restart that finds a change does not excuse it with history."""
        for i, a in enumerate(self.announced):
            if a[0] == device and a[1] == change and a[2] >= since - 2:
                del self.announced[i]
                return True
        return False

    # -- one cycle --------------------------------------------------------------------

    def _start(self, ed, now):
        self._ensure_seen()
        self.started = True
        snap = ed.snapshot(now)
        for name in snap.get("revoked") or []:
            if ed.device_state(name, now) == "revoked":
                self.key_checks.add(name)

    def _set_unavailable(self, reason, now, out):
        """One waking line when the store cannot be consulted, once per state change: a new
        reason writes again, the store coming back resets (labelled keys are refused meanwhile
        by _stem_operator, which never writes the line: it runs on every verify)."""
        if reason is None:
            self.unavailable = None
            return
        if self.unavailable == reason:
            return
        self.unavailable = reason
        out.append(self._write(line(
            UNAVAILABLE, "eyedev", {"device": "", "reason": reason},
            "the eye device store cannot be consulted (%s): every labelled answer key is refused"
            % reason, now)))

    def _hash_due(self, ed, key, now):
        """C5's stated limit closed cheaply: a same-size edit in place, inside one ctime tick and
        with no rename, leaves the stat key equal. Every HASH_EVERY_S the whole store is hashed;
        a hash that moved while the stat key did not means a missed edit. True then, with the
        store's cache dropped so the next read sees the bytes."""
        store_hash = getattr(ed, "store_hash", None)
        if store_hash is None or (self.hash_at is not None and now - self.hash_at < HASH_EVERY_S):
            return False
        self.hash_at = now
        h = store_hash()
        missed = self.hash is not None and h != self.hash and key == self.key
        self.hash = h
        if missed:
            forget = getattr(ed, "forget", None)
            if forget is not None:
                forget()
            self.key = ("unset",)
        return missed

    def step(self, now=None):
        """One cycle. Returns the lines it wrote."""
        now = time.time() if now is None else now
        ed = self.ed()
        out = []
        if ed is None:
            self._say_once("no device store reader is importable here (%s or %s): no eye device watch"
                           % (READER_REAL, READER_VENDORED))
            import _stem_operator as O
            if O.has_device_labels(self.home):
                with self.lock:
                    self._set_unavailable("import", now, out)
            return out
        with self.lock:
            if not self.started:
                self._start(ed, now)
            self.poll_bus(now)
            key = ed.stat_key()
            missed = self._hash_due(ed, key, now)
            if key != self.key:
                self.key = key
                snap = ed.snapshot(now)
                if not snap["ok"]:
                    self._set_unavailable(_closed(snap["why"]), now, out)
                else:
                    self._set_unavailable(None, now, out)
                    changes = ed.diff(self.prev, snap["devices"])
                    for c in changes:
                        self.pending.append([c["device"], c["change"], now, self.prev_at])
                        if c["change"] in LOSES_ACT:
                            self.key_checks.add(c["device"])
                    if missed and not changes:
                        out.append(self._write(line(
                            CHANGED, "eyedev", {"device": "", "change": "hash", "via": "file"},
                            "the eye device store's bytes changed with no change the stat key or a "
                            "device line showed", now)))
                    self.prev, self.prev_at = snap["devices"], now
                    store_hash = getattr(ed, "store_hash", None)
                    if store_hash is not None:
                        self.hash = store_hash()
                    self._save()
            keep = []
            for device, change, at, since in self.pending:
                if self._covered(device, change, since):
                    continue
                if now - at < ANNOUNCE_GRACE_S:
                    keep.append([device, change, at, since])
                    continue
                out.append(self._write(line(
                    CHANGED, "eyedev", {"device": device, "change": change, "via": "file"},
                    "eye device %s %s by a change to the store that no device line announced"
                    % (device, change), now)))
            self.pending = keep
            checks, self.key_checks = sorted(self.key_checks), set()
        for device in checks:
            if ed.device_state(device, now) not in KEY_GONE_STATES:
                continue
            try:
                kids = remove_keys(device, "stemd", append=self._write_quiet, home=self.home, now=now)
            except ValueError as e:
                self._say_once("could not remove %s's answer key: %s" % (device, e))
                continue
            if kids:
                out.append(key_removed_line(device, kids, "stemd", now))
        return out

    def _write(self, ev):
        self.append(ev)
        return ev

    def _write_quiet(self, ev):
        self.append(ev)

    # -- for the door (SC-02) ----------------------------------------------------------

    def first_use(self, device, digest_id, now=None):
        """True, and one waking line, the first time a digest is accepted at the door."""
        now = time.time() if now is None else now
        if not (_NAME_RE.match(device or "") and _DIGEST_ID_RE.match(digest_id or "")):
            return False
        with self.lock:
            self._ensure_seen()
            if digest_id in self.first:
                return False
            self.first.add(digest_id)
            self._save()
        self._write(line(FIRST_USE, "eyedev", {"device": device, "digest_id": digest_id},
                         "eye device %s used for the first time (%s)" % (device, digest_id), now))
        return True

    def refused(self, device, reason, now=None):
        """True, and one waking line, for a refused bearer of the known format: at most one per
        device per minute and REFUSAL_PER_MINUTE across devices. `device` is the name the
        bearer claims (its format is already checked); `reason` a verify_detail reason."""
        now = time.time() if now is None else now
        if reason not in REFUSAL_REASONS or not _NAME_RE.match(device or ""):
            return False
        with self.lock:
            self.refusal_times = [t for t in self.refusal_times if now - t < 60]
            if now - self.refusals.get(device, -REFUSAL_EVERY_S) < REFUSAL_EVERY_S:
                return False
            if len(self.refusal_times) >= REFUSAL_PER_MINUTE:
                return False
            self.refusals[device] = now
            self.refusal_times.append(now)
        self._write(line(REFUSED, "eyedev", {"device": device, "reason": reason, "door": "port"},
                         "eye door refused a bearer naming %s (%s)" % (device, reason), now))
        return True

    def loop(self, stop, every=1.0):
        while not stop.is_set():
            try:
                self.step()
            except Exception as e:      # noqa: BLE001 - never take stemd down
                self._say_once("cycle failed: %s" % type(e).__name__)
            stop.wait(every)


def _closed(why):
    """galaxybrain.eyedevices' `why` is "<file>: <code>"; keep it only in that closed shape."""
    m = re.match(r"(eye-devices(?:\.tombstones)?): ([a-z-]{1,32})\Z", why or "")
    return "%s: %s" % m.groups() if m else "unreadable"


#: The one watch stemd runs (set by stemd's main), for the door to call.
WATCH = None


# --- selftest ------------------------------------------------------------------------

class _FakeStore(object):
    """A stand-in for galaxybrain.eyedevices: the selftest moves its devices by hand."""

    def __init__(self):
        self.devices, self.revoked, self.ok, self.why, self.n = {}, [], True, "", 0
        self.content, self.forgotten = "h0", 0
        self.states = {}

    def touch(self):
        self.n += 1

    def stat_key(self):
        return (self.n,)

    def snapshot(self, now=None):
        if not self.ok:
            return {"ok": False, "why": self.why, "devices": {}, "revoked": []}
        return {"ok": True, "why": "", "devices": json.loads(json.dumps(self.devices)),
                "revoked": list(self.revoked)}

    def device_state(self, name, now):
        return self.states.get(name, "unknown")

    def store_hash(self):
        return self.content

    def forget(self):
        self.forgotten += 1

    @staticmethod
    def diff(prev, cur):
        out = []
        prev, cur = prev or {}, cur or {}
        for name in sorted(set(prev) | set(cur)):
            a, b = prev.get(name), cur.get(name)
            if a is None:
                out.append({"device": name, "change": "added"})
            elif b is None:
                out.append({"device": name, "change": "removed"})
            elif a["digest_id"] != b["digest_id"]:
                out.append({"device": name, "change": "rotated"})
            elif set(b["scopes"]) - set(a["scopes"]):
                out.append({"device": name, "change": "scope-added"})
            elif set(a["scopes"]) - set(b["scopes"]):
                out.append({"device": name, "change": "scope-removed"})
        return out


def selftest():
    """The watch against a fake store, a scratch bus and a scratch answer-keys.json, all under a
    temp dir passed explicitly (never the state home); appends are caught in memory. Then the
    same against the real galaxybrain.eyedevices when it is importable. Returns the number of
    checks."""
    import shutil
    import _stem_answersig as A
    import _stem_operator as O
    import _stem_winacl as WACL
    n = [0]

    def check(cond, what):
        n[0] += 1
        assert cond, what

    tmp = tempfile.mkdtemp(prefix="stem-eyedev-")
    bus = os.path.join(tmp, "events.jsonl")
    got, logs = [], []
    saved_dev = O.OVERRIDE_DEVICE_STATE
    try:
        def gb_line(state, device, ts, **dev):
            dev["device"] = device
            ev = {"ts": int(ts), "session": "device/" + device, "window": "", "state": state, "msg": "x",
                  "cwd": "", "ntype": "", "source": "cli-fixture", "mid": "", "last_msg": "", "dev": dev}
            with open(bus, "a", encoding="utf-8", newline="") as f:
                f.write(json.dumps(ev) + "\n")

        def rec(did, scopes=("eye-read",), exp=2000000000):
            return {"digest_id": did, "scopes": list(scopes), "expires_at": exp}

        st = _FakeStore()
        w = Watch(home=tmp, ed=st, append=got.append, events_path=lambda: bus, log=logs.append)
        open(bus, "w").close()
        T = 1000000.0

        # 1. an announced accept writes nothing; the same change unannounced is reported once
        st.devices["laptop-eye"] = rec("d-000000000001")
        st.touch()
        gb_line("device-accepted", "laptop-eye", T)
        check(w.step(T) == [] and w.step(T + ANNOUNCE_GRACE_S + 1) == [] and got == [], got)
        st.devices["tablet-eye"] = rec("d-000000000002")             # a hand edit, no line
        st.touch()
        check(w.step(T + 20) == [], "not before the grace")
        out = w.step(T + 20 + ANNOUNCE_GRACE_S)
        check([e["eyedev"] for e in out] == [{"device": "tablet-eye", "change": "added", "via": "file"}], out)
        check(w.step(T + 60) == [], "reported once")
        # 2. a line that arrives after the file change still covers it, within the grace
        st.devices["laptop-eye"] = rec("d-000000000001", ("eye-read", "eye-act"))
        st.touch()
        check(w.step(T + 70) == [], "noticed, waiting")
        gb_line("device-scope-granted", "laptop-eye", T + 75, clearance_id="c-0123456789ab")
        check(w.step(T + 75) == [] and w.step(T + 90) == [], "covered by the late line")
        # 3. a hand-added eye-act is reported
        st.devices["tablet-eye"] = rec("d-000000000002", ("eye-read", "eye-act"))
        st.touch()
        w.step(T + 100)
        out = w.step(T + 100 + ANNOUNCE_GRACE_S)
        check([e["eyedev"]["change"] for e in out] == ["scope-added"], out)
        # 4. a mirrored announcement (another machine's store) covers nothing, nor does a line
        # announcing a different change for the device
        st.devices["phone-eye"] = rec("d-000000000003")
        st.touch()
        with open(bus, "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps({"ts": int(T + 200), "session": "device/phone-eye", "state": "device-accepted",
                                "source": "cli-fixture", "origin": "peer", "dev": {"device": "phone-eye"}}) + "\n")
        gb_line("device-revoked", "phone-eye", T + 200)
        w.step(T + 200)
        out = w.step(T + 200 + ANNOUNCE_GRACE_S)
        check([e["eyedev"]["device"] for e in out] == ["phone-eye"], out)

        # 5. C4: revoke removes the device's labelled key, from the STORE, never from the line
        raw1, raw2 = bytes.fromhex(A.RFC8032[0][0]), bytes.fromhex(A.RFC8032[1][0])
        k1, k2 = A.kid_of(raw1), A.kid_of(raw2)
        e1 = {"alg": "ed25519", "status": "active", "pub": A._b64url(raw1), "label": "laptop-eye"}
        e2 = {"alg": "ed25519", "status": "active", "pub": A._b64url(raw2), "label": "phone-eye"}
        kp = os.path.join(tmp, O.KEYS_FILE)

        def put_keys(keys):
            with open(kp + ".new", "w", encoding="utf-8") as f:
                f.write(json.dumps({"version": 1, "keys": keys}))
            os.chmod(kp + ".new", 0o600)
            os.replace(kp + ".new", kp)
            WACL.fixture_owner_only(kp)

        def keys_now():
            with open(kp, encoding="utf-8") as f:
                return set(json.load(f)["keys"])

        put_keys({k1: e1, k2: e2})
        del got[:]
        gb_line("device-revoked", "phone-eye", T + 300)               # forged: the store says live, eye-act
        st.states["phone-eye"] = "live-act"
        w.step(T + 300)
        check(keys_now() == {k1, k2} and got == [], "a forged line removes nothing")
        st.devices.pop("laptop-eye")
        st.revoked.append("laptop-eye")
        st.states["laptop-eye"] = "revoked"
        st.touch()
        gb_line("device-revoked", "laptop-eye", T + 310)
        out = w.step(T + 310)
        check(keys_now() == {k2}, "laptop-eye's key is gone")
        rm = [e for e in got if e["state"] == KEY_REMOVED]
        check(len(rm) == 1 and rm[0]["answer_key"] == {"label": "laptop-eye", "kids": [k1], "via": "stemd"}
              and rm[0] in out, rm)
        check(w.step(T + 320 + ANNOUNCE_GRACE_S) == [], "the announced removal is not reported again")
        # a rotation that drops eye-act removes the key too
        put_keys({k1: e1, k2: e2})
        st.devices["laptop-eye"] = rec("d-000000000009")
        st.states["laptop-eye"] = "live-read"
        st.touch()
        gb_line("device-rotated", "laptop-eye", T + 400, dropped_eye_act=True)
        w.step(T + 400)
        check(keys_now() == {k2}, "rotated: the key goes")
        # 6. a restart: a revoke made while stemd was down is found and acted on, and the old
        # device-revoked line in the history does not excuse the change (it predates the last read)
        put_keys({k1: e1, k2: e2})
        st.devices.pop("laptop-eye")
        st.states["laptop-eye"] = "revoked"
        st.touch()
        w2 = Watch(home=tmp, ed=st, append=got.append, events_path=lambda: bus, log=logs.append)
        del got[:]
        w2.step(T + 500)
        out = w2.step(T + 500 + ANNOUNCE_GRACE_S)
        check(keys_now() == {k2}, "removed at start")
        check([e["eyedev"] for e in out if e["state"] == CHANGED]
              == [{"device": "laptop-eye", "change": "removed", "via": "file"}], out)
        # 7. an untrusted store cannot be consulted: one waking eye-device-store-unavailable per
        # reason (labelled keys are refused meanwhile by _stem_operator), the last good view kept
        st.ok, st.why = False, "eye-devices: symlink"
        st.touch()
        out = w2.step(T + 600)
        check([(e["state"], e["eyedev"]) for e in out]
              == [(UNAVAILABLE, {"device": "", "reason": "eye-devices: symlink"})], out)
        st.touch()
        check(w2.step(T + 601) == [], "once per reason")
        st.why = "eye-devices: group-or-other-mode"
        st.touch()
        check([e["eyedev"]["reason"] for e in w2.step(T + 602)] == ["eye-devices: group-or-other-mode"],
              "a new reason is a new state")
        st.ok = True
        st.touch()
        check(w2.step(T + 603 + ANNOUNCE_GRACE_S) == [], "back, and nothing moved")
        st.ok, st.why = False, "eye-devices: symlink"
        st.touch()
        check(len(w2.step(T + 620)) == 1, "back then gone again: a new state, a new line")
        st.ok = True
        st.touch()
        w2.step(T + 621)
        check(_closed("eye-devices.tombstones: too-large") == "eye-devices.tombstones: too-large"
              and _closed("some text with a /path") == "unreadable", "the reason stays closed")
        # 7b. galaxybrain does not import: one line, only while a labelled key depends on it
        # (the keys file here holds phone-eye's labelled key); none without a labelled key
        wi = Watch(home=tmp, ed=None, append=got.append, events_path=lambda: bus, log=logs.append,
                   importer=lambda: None)
        del got[:]
        out = wi.step(T + 700)
        check([(e["state"], e["eyedev"]) for e in out] == [(UNAVAILABLE, {"device": "", "reason": "import"})], out)
        check(wi.step(T + 701) == [] and len(got) == 1, "once per state change, not per cycle")
        unlabelled = os.path.join(tmp, "unlabelled")
        os.makedirs(unlabelled)
        wu = Watch(home=unlabelled, ed=None, append=got.append, events_path=lambda: bus, log=logs.append,
                   importer=lambda: None)
        check(wu.step(T + 702) == [], "no labelled key: an unimportable store matters to nothing")

        # 7c. CONDITION 3: an announcement covers a change only when its device AND kind match
        st.devices["tablet-eye"]["scopes"] = ["eye-read"]
        st.touch()
        gb_line("device-scope-granted", "phone-eye", T + 800)      # right kind, wrong device
        gb_line("device-revoked", "tablet-eye", T + 800)           # right device, wrong kind
        w2.step(T + 800)
        out = w2.step(T + 800 + ANNOUNCE_GRACE_S)
        check([e["eyedev"] for e in out if e["state"] == CHANGED]
              == [{"device": "tablet-eye", "change": "scope-removed", "via": "file"}], out)

        # 7d. C5's STATED LIMIT, closed by the hash: an edit the stat key cannot see (same size,
        # in place, one ctime tick: here, the fake's key is simply not touched) is found by the
        # whole-store sha256 every HASH_EVERY_S, on a fake clock
        wh = Watch(home=os.path.join(tmp, "hash"), ed=st, append=got.append, events_path=lambda: bus,
                   log=logs.append)
        os.makedirs(wh._home())
        H = T + 1000
        wh.step(H)
        wh.step(H + ANNOUNCE_GRACE_S)                                # first start: devices reported
        del got[:]
        st.devices["ghost-eye"] = rec("d-00000000000f")
        st.content = "h1"                                           # no touch(): the stat key is equal
        check(wh.step(H + 60) == [] and wh.step(H + HASH_EVERY_S - 1) == [], "not before the hash is due")
        forgotten = st.forgotten
        wh.step(H + HASH_EVERY_S)
        check(st.forgotten == forgotten + 1, "the store's cache is dropped so the bytes are re-read")
        out = wh.step(H + HASH_EVERY_S + ANNOUNCE_GRACE_S)
        check([e["eyedev"] for e in out] == [{"device": "ghost-eye", "change": "added", "via": "file"}], out)
        st.content = "h2"                                           # bytes moved, no device change
        out = wh.step(H + 2 * HASH_EVERY_S)
        check([e["eyedev"] for e in out] == [{"device": "", "change": "hash", "via": "file"}], out)
        check(wh.step(H + 3 * HASH_EVERY_S) == [], "an unchanged hash is quiet")
        st.devices.pop("ghost-eye")
        st.content = "h3"
        st.touch()                                                  # a change the stat key DOES see
        gb_line("device-revoked", "ghost-eye", H + 3 * HASH_EVERY_S + 1)
        wh.step(H + 3 * HASH_EVERY_S + 1)
        check(wh.step(H + 4 * HASH_EVERY_S) == [], "a seen, announced change never reads as a missed hash")

        # 8. the door's helpers: first use once per digest, refusals capped (C15, C16)
        del got[:]
        check(w2.first_use("laptop-eye", "d-00000000000a", T) is True, "first")
        check(w2.first_use("laptop-eye", "d-00000000000a", T + 1) is False, "once")
        w3 = Watch(home=tmp, ed=st, append=got.append, events_path=lambda: bus, log=logs.append)
        check(w3.first_use("laptop-eye", "d-00000000000a", T + 2) is False, "remembered across a restart")
        check(w2.first_use("laptop-eye", "not-an-id", T) is False, "ids only")
        check(w2.refused("laptop-eye", "revoked", T) is True, "refused")
        check(w2.refused("laptop-eye", "unknown", T + 59) is False, "one per device per minute")
        check(w2.refused("laptop-eye", "unknown", T + 60) is True, "and again after it")
        check(w2.refused("laptop-eye", "malformed", T + 200) is False, "not a known-format bearer")
        check(w2.refused("Bad Name", "unknown", T + 200) is False, "ids only")
        burst = [w2.refused("dev-%03d" % i, "unknown", T + 300) for i in range(REFUSAL_PER_MINUTE + 5)]
        check(burst.count(True) == REFUSAL_PER_MINUTE, "capped across devices too")
        kinds = [e["state"] for e in got]
        check(kinds.count(FIRST_USE) == 1 and kinds.count(REFUSED) == 2 + REFUSAL_PER_MINUTE, kinds)
        with open(w2.seen_path(), encoding="utf-8") as f:
            seen = f.read()
        check("d-00000000000a" in seen and (os.name == "nt" or os.stat(w2.seen_path()).st_mode & 0o077 == 0),
              "the seen file: ids only, owner-only")

        # 9. every kind here, and galaxy-brain's device kinds, WAKE: none is quiet
        samples = [line(k, "eyedev", {"device": "laptop-eye"}, "x") for k in KINDS]
        samples += [dict(line(k, "dev", {"device": "laptop-eye"}, "x"), source="cli-fixture", session="device/laptop-eye")
                    for k in GB_KINDS]
        for ev in samples:
            check(C.quiet_info(ev) == "", "%s must wake" % ev["state"])
            check(ev["state"] not in C.QUIET_STATES, ev["state"])
            check(C.event_noise(ev) is None, "%s is shown in the digest" % ev["state"])
        # identifiers only: no line carries text beyond names, ids and closed codes
        for ev in got:
            payload = ev.get("eyedev") or ev.get("answer_key") or {}
            check(set(payload) <= {"device", "change", "via", "reason", "digest_id", "door", "label", "kids"},
                  payload)

        # 10. which reader: real before vendored, the first kept, neither is None
        def nope():
            raise ImportError("absent")
        check(pick_reader(((READER_REAL, lambda: "r"), (READER_VENDORED, lambda: "v"))) == (READER_REAL, "r"),
              "the real reader first")
        check(pick_reader(((READER_REAL, nope), (READER_VENDORED, lambda: "v"))) == (READER_VENDORED, "v"),
              "the vendored copy when the real one does not import")
        check(pick_reader(((READER_REAL, nope), (READER_VENDORED, nope))) == (None, None), "neither: None")
        try:
            _load_real()
            real_here = True
        except Exception:       # noqa: BLE001
            real_here = False
        ed = gb_devices()
        check(ed is not None and reader_name() == (READER_REAL if real_here else READER_VENDORED),
              ("the reader in use", real_here, reader_name()))
        check(not real_here and ed is _load_vendored() or real_here and ed is _load_real(),
              "gb_devices() returns the chosen module itself")
        check(gb_devices() is ed and reader_name() == _reader[0][0], "kept: one reader for the process")
        rlogs = []
        wr = Watch(home=os.path.join(tmp, "reader-log"), append=got.append, events_path=lambda: bus,
                   log=rlogs.append)
        check(wr.ed() is ed and wr.ed() is ed and rlogs == ["device store reader: %s" % reader_name()],
              ("the watch logs once which reader, by name", rlogs))
        # 11. the vendored copy: unchanged since vendoring, its state_home, and nothing here writes
        _selftest_vendor(check)
        here = os.path.dirname(os.path.realpath(__file__))
        mono = os.path.join(os.path.dirname(os.path.dirname(here)), "galaxy-brain")
        real = None
        if os.path.isdir(os.path.join(mono, "galaxybrain")):
            if mono not in sys.path:
                sys.path.insert(0, mono)
            try:
                real = _load_real()
            except Exception:   # noqa: BLE001
                real = None
        vend = _load_vendored()
        if real is not None and _in_monorepo():   # a sibling checkout at another version proves nothing
            _selftest_state_home(vend, real.state_home, check)
        check(_writer_calls(here) == [], ("brainstem never calls a store writer", _writer_calls(here)))
        fx = os.path.join(tmp, "writer-fixture")      # ...and the scan fires: each form it knows
        os.makedirs(fx)
        with open(os.path.join(fx, "_stem_fx.py"), "w", encoding="utf-8") as f:
            f.write("import _stem_eyedevices as ED\nimport _stem_vendor_eyedevices\n"
                    "def a():\n    ED.gb_devices().accept('x', 'd', 'eye-read', 0)\n"
                    "def b(w):\n    ed = w.ed()\n    ed.revoke('x', 0)\n"
                    "def c(self):\n    self._ed.note_seen('x', 0)\n"
                    "def d(sock):\n    sock.accept()\n")
        check(sorted((ln, what) for _f, ln, what in _writer_calls(fx))
              == [(2, "imports a store reader"), (4, "calls accept on the store reader"),
                  (7, "calls revoke on the store reader"), (9, "calls note_seen on the store reader")],
              ("the writer scan fires, and not on a socket's accept", _writer_calls(fx)))
        # 12. the real store, through each reader present
        if os.name != "nt":                        # the store's owner-only check is the ACL there
            for name, mod in ((READER_REAL, real), (READER_VENDORED, vend)):
                if mod is not None:
                    _selftest_real(mod, tmp, check, sub=name)
    finally:
        O.OVERRIDE_DEVICE_STATE = saved_dev
        shutil.rmtree(tmp, ignore_errors=True)
    return n[0]


def _vendor_fields(path):
    """(header, body, {field: hex}) of the vendored copy: the header above VENDOR_MARKER, the body
    below it, and the header's upstream-blob and body-sha256."""
    with open(path, "rb") as f:
        data = f.read().replace(b"\r\n", b"\n")     # a CRLF checkout hashes as the LF blob
    head, sep, body = data.partition(VENDOR_MARKER)
    fields = dict((k.decode(), v.decode()) for k, v in
                  re.findall(rb"(?m)^# (upstream-blob|body-sha256): ([0-9a-f]+)$", head))
    return (head if sep else None), body, fields


def _in_monorepo():
    """True when this bin/ is the monorepo's brainstem/bin: the repo root beside it holds the vendoring
    tool and galaxy-brain's eyedevices.py. A standalone brainstem cloned next to some galaxy-brain
    checkout is not, and that checkout's version says nothing about the copy."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    return (os.path.isfile(os.path.join(root, "tools", "vendor_eyedevices.py"))
            and os.path.isfile(os.path.join(root, "galaxy-brain", "galaxybrain", "eyedevices.py")))


def _selftest_vendor(check):
    """The vendored copy is unchanged since vendoring (its body hashes to the header's
    body-sha256: the standalone half of tools/vendor_eyedevices.py --check), it is the copy of the
    upstream blob the header names when that file is here (the monorepo), its one change is
    state_home, and its state_home() resolves as the package's rule says."""
    import hashlib
    here = os.path.dirname(os.path.realpath(__file__))
    head, body, fields = _vendor_fields(os.path.join(here, READER_VENDORED + ".py"))
    check(head is not None and set(fields) == {"upstream-blob", "body-sha256"}, ("the vendoring header", fields))
    check(hashlib.sha256(body).hexdigest() == fields.get("body-sha256"),
          "the vendored copy is unchanged since vendoring: regenerate it, never edit it")
    lines = body.split(b"\n")
    check(b"from . import state_home" not in lines and lines.count(b"def state_home():") == 1,
          "the copy's one change: a local state_home in place of the package import")
    upstream = os.path.join(os.path.dirname(os.path.dirname(here)), "galaxy-brain", "galaxybrain", "eyedevices.py")
    if _in_monorepo():
        with open(upstream, "rb") as f:
            data = f.read().replace(b"\r\n", b"\n")
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        check(blob == fields.get("upstream-blob"),
              "upstream eyedevices.py moved since vendoring: run tools/vendor_eyedevices.py --write")
    vend = _load_vendored()

    def rule():
        return os.path.abspath(os.path.expanduser(
            os.environ.get("GB_STATE") or os.environ.get("FABRIC_STATE") or "~/.fabric"))
    _selftest_state_home(vend, rule, check)


def _selftest_state_home(vend, other, check):
    """vend.state_home() == other() with GB_STATE/FABRIC_STATE unset, each alone, both, empty,
    relative and ~-relative; the two variables restored after."""
    keys = ("GB_STATE", "FABRIC_STATE")
    saved = dict((k, os.environ.get(k)) for k in keys)
    base = tempfile.gettempdir()
    a, b = os.path.join(base, "st-a"), os.path.join(base, "st-b")
    try:
        for env in ({}, {"GB_STATE": a}, {"FABRIC_STATE": b}, {"GB_STATE": a, "FABRIC_STATE": b},
                    {"GB_STATE": "", "FABRIC_STATE": b}, {"GB_STATE": "", "FABRIC_STATE": ""},
                    {"GB_STATE": "rel/st"}, {"FABRIC_STATE": "~/st-f"}):
            for k in keys:
                os.environ.pop(k, None)
            os.environ.update(env)
            check(vend.state_home() == other(), ("state_home parity", env, vend.state_home(), other()))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _writer_calls(bindir):
    """[(file, line, what)]: every place in bindir's python that could write the device store.
    That is (1) an import of either reader module anywhere but this file's _load_* functions, and
    (2) a call of a STORE_WRITERS name on a reader: on gb_devices() / _load_*() / an .ed() call /
    `._ed` or `ed`, or on a name bound from one of those, outside SCRATCH_STORE_SELFTESTS (whose
    scratch store is the selftest's own). Static, so a floor: a reader passed through a container is not seen."""
    import ast
    sources = ("gb_devices", "_load_real", "_load_vendored", "ed", "_import")
    out = []
    for fn in sorted(os.listdir(bindir)):
        p = os.path.join(bindir, fn)
        if fn == READER_VENDORED + ".py" or os.path.islink(p) or not os.path.isfile(p):
            continue
        if not fn.endswith(".py"):
            try:
                with open(p, "rb") as f:
                    first = f.readline()
            except OSError:
                continue
            if not (first.startswith(b"#!") and b"python" in first):
                continue
        try:
            with open(p, encoding="utf-8") as f:
                tree = ast.parse(f.read())
        except (SyntaxError, ValueError, UnicodeDecodeError, OSError):
            continue
        mine = fn == "_stem_eyedevices.py"

        def walk(node, func, bound):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func, bound = node.name, set()
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] + ["%s.%s" % (node.module, a.name) for a in node.names]
                if any(m in (READER_VENDORED, READER_REAL) or m.startswith(READER_VENDORED + ".")
                       for m in mods) and not (mine and func in ("_load_real", "_load_vendored")):
                    out.append((fn, node.lineno, "imports a store reader"))
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _is_reader(node.value, sources):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        bound.add(t.id)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in STORE_WRITERS and func not in SCRATCH_STORE_SELFTESTS:
                v = node.func.value
                if (isinstance(v, ast.Call) and _is_reader(v, sources)) \
                        or (isinstance(v, ast.Name) and (v.id in bound or v.id in ("ed", "eyedevices"))) \
                        or (isinstance(v, ast.Attribute) and v.attr == "_ed"):
                    out.append((fn, node.lineno, "calls %s on the store reader" % node.func.attr))
            for child in ast.iter_child_nodes(node):
                walk(child, func, bound)
        walk(tree, None, set())
    return out


def _is_reader(call, sources):
    """True when `call` (an ast.Call) is a call of one of `sources`, bare or as an attribute."""
    import ast
    f = call.func
    return (isinstance(f, ast.Name) and f.id in sources) or (isinstance(f, ast.Attribute) and f.attr in sources)


def _selftest_real(ed, tmp, check, sub="real"):
    """The watch over a device store reader itself (galaxybrain.eyedevices, or the vendored copy),
    in a scratch GB_STATE restored after."""
    import hashlib
    keys = ("GB_STATE", "FABRIC_STATE")
    saved = dict((k, os.environ.get(k)) for k in keys)
    gbs = os.path.join(tmp, "gb-state-" + sub)
    try:
        for k in keys:
            os.environ[k] = gbs
        ed._cache.update(key=None, where=None, store=None)
        got = []
        bus = os.path.join(tmp, "real-events-%s.jsonl" % sub)
        open(bus, "w").close()
        w = Watch(home=os.path.join(tmp, "real-" + sub), ed=ed, append=got.append, events_path=lambda: bus,
                  log=lambda m: None)
        os.makedirs(w._home())
        now = time.time()
        d1 = hashlib.sha256(("eye1.laptop-eye." + "A" * 43).encode("ascii")).hexdigest()
        ed.accept("laptop-eye", d1, "eye-read", now)                 # unannounced: a hand-run accept
        w.step(now)
        out = w.step(now + ANNOUNCE_GRACE_S)
        check([e["eyedev"] for e in out] == [{"device": "laptop-eye", "change": "added", "via": "file"}], out)
        with open(w.seen_path(), encoding="utf-8") as f:
            seen = f.read()
        check(d1 not in json.dumps(got) and d1 not in seen, "no digest on a line or in the seen file")
        ed.revoke("laptop-eye", now + 1)
        w.step(now + 2)
        out = w.step(now + 2 + ANNOUNCE_GRACE_S)
        check([e["eyedev"]["change"] for e in out if e["state"] == CHANGED] == ["removed"], out)
        _selftest_unknown_refuses(ed, tmp, sub, check)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        ed._cache.update(key=None, where=None, store=None)


def _selftest_unknown_refuses(ed, tmp, sub, check):
    """PRE-ENABLE CONDITION 3 against a store reader itself (`ed`, in a scratch GB_STATE the caller
    restores): a device-labelled key is accepted only while the store says live-act. Each cause of
    "unknown" (no store file, a corrupt store, the device not in it), an unreadable store
    ("unsafe"), no reader ("unavailable") and a revoked device refuse, with the state stated, on
    both paths: the ed25519 answer key and the es256 eye key in answer_keys(), and
    _stem_eyewrite.verify_recorded (stem-ask --verify) given an ACTIVE pin. An unlabelled key is
    never touched; a device that holds eye-act is accepted."""
    import hashlib
    import _stem_answersig as A
    import _stem_eyewrite as EW
    import _stem_eyewrite_testkit as TK
    import _stem_operator as O
    import _stem_winacl as WACL
    gbs = os.path.join(tmp, "gb-unknown-" + sub)
    home = os.path.join(tmp, "keys-unknown-" + sub)
    os.makedirs(home)
    for k in ("GB_STATE", "FABRIC_STATE"):
        os.environ[k] = gbs
    raw1, raw2 = bytes.fromhex(A.RFC8032[0][0]), bytes.fromhex(A.RFC8032[1][0])
    k1, k2 = A.kid_of(raw1), A.kid_of(raw2)
    praw = TK.pub_raw(TK.KEY_D)
    ek = EW.kid_of(praw)
    es = {"alg": "es256", "status": "active", "pub": A._b64url(praw), "credential_id": A._b64url(b"cred-laptop"),
          "rp_id": EW.RP_ID, "label": "laptop-eye", "assurance": "click"}
    kp = os.path.join(home, O.KEYS_FILE)
    with open(kp + ".new", "w", encoding="utf-8") as f:
        f.write(json.dumps({"version": 1, "keys": {
            k1: {"alg": "ed25519", "status": "active", "pub": A._b64url(raw1), "label": "laptop-eye"},
            k2: {"alg": "ed25519", "status": "active", "pub": A._b64url(raw2)},
            ek: es}}))
    os.chmod(kp + ".new", 0o600)
    os.replace(kp + ".new", kp)
    WACL.fixture_owner_only(kp)
    devices = os.path.join(gbs, "eye-devices")

    def put_store(text, mode=0o600):
        os.makedirs(gbs, mode=0o700, exist_ok=True)
        with open(devices, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(devices, mode)

    def expect(what, state):
        """`state` None: accepted on every path; else refused on every path, `state` stated."""
        ed._cache.update(key=None, where=None, store=None)
        ak = O.answer_keys(home)
        e1, e2 = ak["keys"][k1]["status"], ak["keys"][k2]["status"]
        e3 = (ak.get("es256") or {}).get(ek, {}).get("status")
        why = EW.verify_recorded({"kind": "choose"}, {"attest": {"alg": EW.ALG, "kid": ek}}, {"choice": 0},
                                 {ek: dict(es)})[1]
        check(e2 == "active", (what, "an unlabelled key is untouched", e2))
        if state is None:
            check(e1 == "active" and e3 == "active" and not str(why).startswith("device "),
                  (what, "accepted", e1, e3, why))
        else:
            reason = "its device label is %s" % state
            check(e1 == "revoked" and e3 == "revoked" and why == "device " + state,
                  (what, "refused", e1, e3, why))
            check("key %s refused: %s" % (k1, reason) in ak["problems"]
                  and "key %s refused: %s" % (ek, reason) in ak["problems"], (what, "reason stated", ak["problems"]))

    saved = O.OVERRIDE_DEVICE_STATE
    try:
        # no store file at all: through the process's own reader, and through `ed`
        check(not os.path.exists(gbs), "no store yet")
        O.OVERRIDE_DEVICE_STATE = None
        expect("no store file, gb_devices()", "unknown")
        O.OVERRIDE_DEVICE_STATE = ed.device_state
        expect("no store file", "unknown")
        # a corrupt store: its lines are skipped, so the device is not in it
        put_store("not json\n{\"v\": 1, \"name\": \"laptop-eye\"}\n")
        expect("corrupt store", "unknown")
        # an unreadable (untrusted) store: group or other bits
        put_store("", 0o644)
        expect("unreadable store", "unsafe")
        os.unlink(devices)
        # no reader imports
        O.OVERRIDE_DEVICE_STATE = O.UNAVAILABLE
        expect("reader unavailable", "unavailable")
        O.OVERRIDE_DEVICE_STATE = ed.device_state
        now = time.time()
        d1 = hashlib.sha256(("eye1.laptop-eye." + "B" * 43).encode("ascii")).hexdigest()
        d2 = hashlib.sha256(("eye1.other-eye." + "C" * 43).encode("ascii")).hexdigest()
        # the device id is absent: another device holds eye-act, this one is not in the store
        ed.accept("other-eye", d2, "eye-read", now)
        ed.accept("other-eye", d2, "eye-act", now, clearance_id="c-0123456789ab")
        expect("device absent", "unknown")
        # eye-read only is still refused; eye-act is accepted; revoked is refused again
        ed.accept("laptop-eye", d1, "eye-read", now)
        expect("eye-read only", "live-read")
        ed.accept("laptop-eye", d1, "eye-act", now, clearance_id="c-0123456789ac")
        expect("known good (eye-act)", None)
        ed.revoke("laptop-eye", now + 1)
        expect("revoked", "revoked")
    finally:
        O.OVERRIDE_DEVICE_STATE = saved
        ed._cache.update(key=None, where=None, store=None)


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        print("selftest ok — %d checks" % selftest())
        sys.exit(0)
    sys.exit(2)
