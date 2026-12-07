"""The rendered screen of a gb session: the escape filter, the size cap and the rate gate.

`GET /api/sessions/<name>/screen` (api.py) answers with what a session's pane SHOWS right now,
as tmux renders it (`sessions.capture_screen`). It exists because the byte stream cannot answer
that question for a full-screen TUI: a Claude Code session repaints with cursor moves and almost
no newlines, so `/stream`, which frames newline-terminated output, serves 0 bytes from a full
ring (measured 2026-10-06: a 211 kB ring gave 0 bytes).

Everything in this module is a guard on that route, from the security review of the design
(REVIEW-brainstem-design-H2-remote-screen-2026-11-28, conditions C2 and C4):

* **`sanitize`** (C2) keeps SGR colour (`ESC [ <digits ; :> m`) and nothing else. Every other
  escape is removed: OSC (hyperlinks `OSC 8`, clipboard `OSC 52`, window titles), DCS, SOS/PM/APC,
  every other CSI (cursor moves, erases, mode sets), two-byte escapes, the 8-bit C1 forms of all
  of them, and every C0 control except `\\n` and `\\t`. A pane can hold anything a child printed,
  including a sequence that would set the reader's clipboard or title if a terminal replayed it,
  so the filter runs on the server and a client never has to be trusted to apply it.
* **`cap_json_bytes`** bounds the response: the text's JSON-encoded size, which is what goes on
  the wire, never exceeds `SCREEN_MAX_BYTES` (256 KiB). An SGR sequence is never split.
* **`ScreenGate`** (C4) bounds what the route can make the daemon fork: one capture per client
  per session per second, at most `GLOBAL_PER_S` captures per second across the whole daemon,
  and at most `MAX_INFLIGHT` at once. Over any of them is `429` with `retry_after`.

It also keeps N1's counters: how many screens were served and refused, per caller name, and
nothing about what was on them.

This module has no tmux, no I/O and no input path. It never sees a session's keystrokes because
there are none to see: the route is a read (CONTRACT §7).
"""
from __future__ import annotations

import collections
import json
import re
import threading
import time
import unicodedata

#: The most a `text` field may weigh, JSON-encoded. A visible screen with SGR is ~10-40 KB, so
#: this is a ceiling for a pathological pane, not a working size.
SCREEN_MAX_BYTES = 256 * 1024

#: C4: the per-client per-session minimum interval, the daemon-wide rate and concurrency caps.
PER_CLIENT_S = 1.0
GLOBAL_PER_S = 10
MAX_INFLIGHT = 2

#: How many (client, session) keys the gate remembers before it prunes expired ones, and how
#: many caller names the N1 counter tracks before folding the rest into "(other)".
MAX_KEYS = 4096
MAX_PEERS = 64

#: The longest SGR parameter string kept. Anything longer is not colour; it is dropped.
SGR_PARAMS_MAX = 64

_SGR_PARAMS = re.compile(r"\A[0-9;:]{0,%d}\Z" % SGR_PARAMS_MAX)

#: Every escape or control the filter removes, as one alternation, in an order that matters:
#: the specific introducers (CSI `[`, OSC `]`, DCS `P`, SOS `X`, PM `^`, APC `_`) come before the
#: generic two-byte escape, because each of those bytes is also a legal final byte there. An
#: unterminated OSC/DCS consumes to the end of the text, which drops more rather than less.
_ESCAPES = re.compile(
    "\x1b\\[([0-?]*)([ -/]*)([@-~])"                 # CSI: kept only when it is SGR (below)
    "|\x1b\\][^\x07\x1b\x9c]*(?:\x07|\x1b\\\\|\x9c)?"  # OSC ... BEL or ST
    "|\x1b[PX^_][^\x1b\x9c]*(?:\x1b\\\\|\x9c)?"         # DCS / SOS / PM / APC ... ST
    "|\x1b[ -/]*[0-~]"                               # every other escape sequence
    "|\x1b"                                          # a lone ESC
    "|\x9b[0-?]*[ -/]*[@-~]"                         # 8-bit CSI (never kept)
    "|\x9d[^\x07\x1b\x9c]*(?:\x07|\x9c)?"            # 8-bit OSC
    "|[\x90\x98\x9e\x9f][^\x1b\x9c]*\x9c?"           # 8-bit DCS / SOS / PM / APC
    "|[\x00-\x08\x0b-\x1f\x7f-\x9f]")                # C0 except \t \n, DEL, C1


def _keep_sgr(match):
    params, inter, final = match.group(1), match.group(2), match.group(3)
    if final == "m" and not inter and params is not None and _SGR_PARAMS.match(params):
        return match.group(0)
    return ""


def _strip_format(text):
    """Unicode format controls (category Cf: the bidi embeddings, overrides and isolates
    U+202A-202E and U+2066-2069, the marks U+200E/U+200F, and the rest) removed, except the
    zero-width joiner U+200D that emoji sequences need. A text node stops script, not display
    spoofing; this stops the spoofing (review N2)."""
    return "".join(ch for ch in text
                   if ch == "\u200d" or not (ch >= "\u00ad" and unicodedata.category(ch) == "Cf"))


def sanitize(raw):
    """`raw` with every escape and control removed except SGR, `\\n` and `\\t` (C2), and
    Unicode format controls removed except the zero-width joiner (N2)."""
    if not raw:
        return ""
    return _strip_format(_ESCAPES.sub(_keep_sgr, str(raw)))


_SGR_SPLIT = re.compile("(\x1b\\[[0-9;:]*m)")


def _json_cost(s):
    return len(json.dumps(s, ensure_ascii=False).encode("utf-8")) - 2


def cap_json_bytes(text, limit=SCREEN_MAX_BYTES):
    """`(text, truncated)`: the longest prefix of `text` whose JSON-encoded size is <= `limit`.

    Measured the way `api._json` writes it (`ensure_ascii=False`), so the cap is a cap on the
    wire and not on a count of characters. An SGR sequence is atomic: it is kept whole or cut
    whole, never left half-written for a renderer to trip on.
    """
    if _json_cost(text) <= limit:
        return text, False
    out, used = [], 0
    for part in _SGR_SPLIT.split(text):
        if not part:
            continue
        if part.startswith("\x1b["):
            cost = _json_cost(part)
            if used + cost > limit:
                break
            out.append(part)
            used += cost
            continue
        for i, ch in enumerate(part):
            cost = 2 if ch in '"\\\n\t' else len(ch.encode("utf-8", "replace"))
            if used + cost > limit:
                out.append(part[:i])
                return "".join(out), True
            used += cost
        out.append(part)
    return "".join(out), True


class ScreenGate(object):
    """C4's three limits plus N1's counters, under one lock. Thread-safe; never blocks.

    `admit(client, session)` returns `(True, 0.0, "")` and takes an in-flight slot, or
    `(False, retry_after_seconds, scope)` and takes nothing; `scope` is `client`, `global` or
    `inflight`. Every admission must be paired with `release()`. A refusal does not move the
    client's clock, so a client that retries too fast is refused, not starved forever.
    """

    def __init__(self, per_client_s=PER_CLIENT_S, global_per_s=GLOBAL_PER_S,
                 max_inflight=MAX_INFLIGHT, clock=time.monotonic):
        self.per_client_s = float(per_client_s)
        self.global_per_s = int(global_per_s)
        self.max_inflight = int(max_inflight)
        self.clock = clock
        self._lock = threading.Lock()
        self._last = {}
        self._recent = collections.deque()
        self._inflight = 0
        self.served = 0
        self.refused = 0
        self.failed = 0
        self.by_peer = {}

    def admit(self, client, session):
        with self._lock:
            now = self.clock()
            key = (client, session)
            last = self._last.get(key)
            if last is not None and now - last < self.per_client_s:
                self.refused += 1
                return False, round(self.per_client_s - (now - last), 3), "client"
            while self._recent and now - self._recent[0] >= 1.0:
                self._recent.popleft()
            if len(self._recent) >= self.global_per_s:
                self.refused += 1
                return False, round(max(0.001, 1.0 - (now - self._recent[0])), 3), "global"
            if self._inflight >= self.max_inflight:
                self.refused += 1
                return False, 0.25, "inflight"
            self._inflight += 1
            self._recent.append(now)
            self._last[key] = now
            if len(self._last) > MAX_KEYS:
                for k in [k for k, t in self._last.items() if now - t >= self.per_client_s]:
                    del self._last[k]
            return True, 0.0, ""

    def release(self, client="", ok=True):
        """Give the slot back and count the outcome (`ok` = a screen was served)."""
        with self._lock:
            self._inflight = max(0, self._inflight - 1)
            if ok:
                self.served += 1
                peer = client if (client in self.by_peer or len(self.by_peer) < MAX_PEERS) \
                    else "(other)"
                self.by_peer[peer] = self.by_peer.get(peer, 0) + 1
            else:
                self.failed += 1

    def counters(self):
        """N1: counts only. No session name, no screen content, no timing of who read what."""
        with self._lock:
            return {"served": self.served, "refused": self.refused, "failed": self.failed,
                    "in_flight": self._inflight, "by_peer": dict(self.by_peer),
                    "limits": {"per_client_s": self.per_client_s,
                               "global_per_s": self.global_per_s,
                               "max_inflight": self.max_inflight,
                               "max_bytes": SCREEN_MAX_BYTES}}


#: The daemon's one gate. Module-level because the HTTP server is threaded and every handler
#: must share the same counts; tests replace it.
GATE = ScreenGate()
