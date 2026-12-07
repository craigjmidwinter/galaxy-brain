"""The fab bus index: `busfold`'s one pass, kept between runs instead of redone.

`fab sessions --json` used to read the whole bus (`bus.read_from(0)`) and fold it on every call.
Measured on fabric 2026-11-05: 100.9 s and 1.85 GB peak RSS per call on a 358 MB bus, run by `eye
pick` each time the Hop panel opens. The fold only ever needs 9% of the lines (78,201 of 889,579:
the `runner/`, `job/` and `fsession/` sessions and the project lifecycle states).

So the pass's six accumulators are persisted beside the bus they were folded from, with the byte
offset they cover, and each run folds only what was appended. Spec:
~/shared-agent-docs/brainstem/DESIGN-2026-11-05-fab-bus-index.md (rev 2, a maintainer's GO on the design).

  * IDENTITY. The index belongs to one bus file: its path, inode, the sha256 of its first HEAD
    bytes, and the sha256 of the TAIL bytes just before `offset`. A rotate (new inode), a truncate
    (size below offset), a rewrite in place (head), and a truncate-then-regrow or a restored older
    copy (tail) each reset it to a cold fold from 0. Nothing about a reset is trusted partway.
  * STREAMED, ALWAYS. The bus is read line by line from `offset`, never `read()` to EOF, and only
    up to `bus.committed_size()`, so no record a peer has not made durable is folded. A
    half-written last line is left for the next run. A byte filter skips every line that cannot
    feed the fold before it is parsed; it is unanchored, so it is a superset whatever the
    writer's spacing or slash escaping.
  * PERSISTED AS JSON, never pickle: the file must never be code. Written atomically (temp +
    replace) at 0600. A corrupt, foreign or unreadable file is a cold fold, never fatal. A
    directory that cannot be written still gets a streamed fold; it is just not saved.
  * Two fabs at once: each loads, folds the tail, writes. Last writer wins and both are right,
    because the bus is append-only and each file's offset matches its own accumulators.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile

from .. import bus
from . import busfold

SCHEMA = "fab-bus-index/1"
HEAD = 64 * 1024
TAIL = 4096
INDEX_NAME = "fab-index.json"
# The byte filter. Every line the pass can use has one of these somewhere in it.
MARKS = (b"runner/", b"job/", b"fsession/", b"runner\\/", b"job\\/", b"fsession\\/",
         b"project-snoozed", b"project-woken")


_MARKS_RE = re.compile(b"|".join(re.escape(m) for m in MARKS))


def _keep(line):
    return _MARKS_RE.search(line) is not None


# ----- JSON that round-trips the accumulators --------------------------------
# The accumulators are dicts of plain values, except `lifecycle`, whose values are tuples holding
# a frozenset. Tagged so decode gives back exactly the types the pass built.

def _enc(v):
    if isinstance(v, frozenset):
        return {"__t": "fs", "v": sorted(_enc(x) for x in v)}
    if isinstance(v, set):
        return {"__t": "set", "v": sorted(_enc(x) for x in v)}
    if isinstance(v, tuple):
        return {"__t": "tu", "v": [_enc(x) for x in v]}
    if isinstance(v, list):
        return [_enc(x) for x in v]
    if isinstance(v, dict):
        if "__t" in v:
            return {"__t": "d", "v": [[k, _enc(x)] for k, x in v.items()]}
        return {k: _enc(x) for k, x in v.items()}
    return v


def _dec(v):
    if isinstance(v, list):
        return [_dec(x) for x in v]
    if isinstance(v, dict):
        t = v.get("__t")
        if t == "fs":
            return frozenset(_dec(x) for x in v["v"])
        if t == "set":
            return set(_dec(x) for x in v["v"])
        if t == "tu":
            return tuple(_dec(x) for x in v["v"])
        if t == "d":
            return {k: _dec(x) for k, x in v["v"]}
        return {k: _dec(x) for k, x in v.items()}
    return v


def _sha(f, start, length):
    if length <= 0:
        return ""
    f.seek(start)
    return hashlib.sha256(f.read(length)).hexdigest()


class FabIndex:
    """`refresh()` brings the accumulators up to the committed end of `bus_path`;
    `fold_state(...)` is the `FoldState` `busfold.fold(whole_bus)` would return."""

    def __init__(self, bus_path=None, index_path=None, size_fn=None):
        self.bus_path = bus_path or bus.bus_path()
        self.index_path = index_path or os.path.join(os.path.dirname(self.bus_path), INDEX_NAME)
        self.size_fn = size_fn or bus.committed_size
        self.resets = 0                       # cold folds, for the selftest
        self.saved = False
        self._empty()

    def _empty(self):
        self.inode, self.offset, self.head, self.tail = None, 0, "", ""
        self.accs = busfold.new_accs()

    # -- the file ---------------------------------------------------------------

    def load(self):
        try:
            with open(self.index_path, encoding="utf-8") as f:
                doc = json.load(f)
            if (not isinstance(doc, dict) or doc.get("schema") != SCHEMA
                    or doc.get("path") != os.path.realpath(self.bus_path)):
                raise ValueError("foreign index")
            accs = _dec(doc["accs"])
            if set(accs) != set(busfold.ACC_NAMES):
                raise ValueError("unknown accumulators")
            self.inode, self.offset = int(doc["inode"]), int(doc["offset"])
            self.head, self.tail, self.accs = str(doc["head"]), str(doc["tail"]), accs
            return True
        except (OSError, ValueError, KeyError, TypeError):
            self._empty()
            return False

    def save(self):
        try:
            doc = {"schema": SCHEMA, "path": os.path.realpath(self.bus_path), "inode": self.inode,
                   "offset": self.offset, "head": self.head, "tail": self.tail,
                   "accs": _enc(self.accs)}
            json.dumps(doc)                   # an unencodable value skips the save, never crashes fab
        except (TypeError, ValueError):
            self.saved = False
            return False
        d = os.path.dirname(self.index_path) or "."
        try:
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".fab-index.")
        except OSError:
            self.saved = False                # not writable: folded, just not kept
            return False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, separators=(",", ":"))
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.index_path)
            self.saved = True
            return True
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            self.saved = False
            return False

    # -- the pass ---------------------------------------------------------------

    def refresh(self):
        """Fold the committed bytes past `offset`. Returns the number of bytes folded."""
        try:
            f = open(self.bus_path, "rb")
        except OSError:
            self._empty()
            return 0
        with f:
            st = os.fstat(f.fileno())
            size = min(st.st_size, self.size_fn(self.bus_path))
            if self.offset and (st.st_ino != self.inode or size < self.offset
                                or _sha(f, 0, min(HEAD, self.offset)) != self.head
                                or _sha(f, max(0, self.offset - TAIL),
                                        min(TAIL, self.offset)) != self.tail):
                self._empty()
                self.resets += 1
            self.inode = st.st_ino
            start = self.offset
            f.seek(start)
            pos = start
            events = []
            for line in f:
                if pos + len(line) > size or not line.endswith(b"\n"):
                    break                     # past the committed end, or a half-written line
                pos += len(line)
                if _keep(line):
                    events.append(bus.parse(line.decode("utf-8", "replace")))
                if len(events) >= 4096:
                    busfold.fold_events(self.accs, events)
                    events = []
            busfold.fold_events(self.accs, events)
            self.offset = pos
            self.head = _sha(f, 0, min(HEAD, pos))
            self.tail = _sha(f, max(0, pos - TAIL), min(TAIL, pos))
        return pos - start

    def fold_state(self, inventory, admitted, now=None, pins=(), observed=()):
        return busfold.finish(self.accs, inventory, admitted, now=now, pins=pins,
                              observed=observed)


def load_fold(inventory, admitted, now=None, pins=(), observed=(), bus_path=None,
              index_path=None):
    """The `FoldState` for the bus, through the index: load, fold the tail, save, finish."""
    idx = FabIndex(bus_path=bus_path, index_path=index_path)
    idx.load()
    idx.refresh()
    idx.save()
    return idx.fold_state(inventory, admitted, now=now, pins=pins, observed=observed)
