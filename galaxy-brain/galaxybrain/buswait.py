"""Wait on the bus for the answer to a request, matched by its `req_id`.

No timestamp is ever compared (review H2): an answer may come from a machine whose clock
disagrees with this one, and the request id alone says which request it answers.
"""
from __future__ import annotations

import time

from . import bus

#: How far before the bus's size at the call the wait starts reading, so an answer appended
#: between the request and the call is still seen.
LOOKBACK_BYTES = 64 * 1024

_PAYLOADS = ("proj", "lane", "sess")


def _match(text, states, req_id):
    for _raw, ev in bus.iter_events(text):
        if ev is None or ev.get("state") not in states:
            continue
        for key in _PAYLOADS:
            payload = ev.get(key)
            if isinstance(payload, dict) and payload.get("req_id") == req_id:
                return ev
    return None


def wait_for(states, req_id, timeout_s, poll_s=2.0, sleep=time.sleep, read=None, now=time.time):
    """The first event whose `state` is in `states` and whose `proj`, `lane` or `sess` payload
    has this `req_id`, or None once `timeout_s` has passed. The bus is read at least once.

    `read(offset) -> (text, new_offset)` defaults to `bus.read_from`. `now` measures only the
    timeout. A `req_id` that is None, empty or not a str raises ValueError before any read: it names
    no request, and must not match an event whose payload has no `req_id`.
    """
    if not isinstance(req_id, str) or not req_id:
        raise ValueError("req_id must be a non-empty str, not %r" % (req_id,))
    states = (states,) if isinstance(states, str) else tuple(states)
    if read is None:
        read = bus.read_from
    offset = max(0, bus.size() - LOOKBACK_BYTES)
    deadline = now() + timeout_s
    while True:
        text, offset = read(offset)
        found = _match(text, states, req_id)
        if found is not None:
            return found
        left = deadline - now()
        if left <= 0:
            return None
        sleep(min(poll_s, left))
