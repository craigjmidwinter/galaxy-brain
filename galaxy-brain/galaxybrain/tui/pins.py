"""Pinned rows — the TUI's own small piece of state, and the only thing `fab` writes.

WHAT A PIN IS, AND WHY IT LIVES HERE AND NOT IN THE FABRIC. A pin marks a row worth coming
back to: the manager session you are babysitting, the runner that keeps going stale. It is a
VIEWING preference, not a fabric fact — pinning a session changes nothing about the session,
places nothing, and is invisible to every other machine. So it is deliberately not a bus event
and not a field on any record: the bus is the fabric's shared truth and a note-to-self has no
business in it (and could not be retracted from it, since it is append-only).

NOT TO BE CONFUSED WITH `kind=pinned`. The fabric's session *kinds* are `pinned` and `job`,
where `pinned` means a long-lived session rather than one backing a job. That word is the
fabric's and describes the session's LIFECYCLE. A pin here is the operator's and describes
their ATTENTION. A `kind=pinned` session is usually not pinned, and a `kind=job` session can
be — which is exactly why the table shows both columns and why they must not be conflated.

THE FILE. One key per line under `state_home()`, a key being `<resource>/<row-id>` so a runner
named `laptop` and a session named `laptop` cannot collide. Blank lines and `#` comments are
skipped, duplicates collapse, and an unreadable or absent file reads as "no pins" rather than
raising — losing a preference must never cost you the screen.

Everything except the two I/O functions is pure, so the toggle semantics are tested with no
filesystem at all.
"""
from __future__ import annotations

import os

from .. import ensure_dir
from .. import state_home

#: Filename under `state_home()`. Not dotted: `state_home()` is already a private directory,
#: and a hidden file inside a hidden directory is just harder to find when you want it.
PINS_FILENAME = "fab-pins"

#: A pin key can never be longer than this. A row id comes from the bus, and the bus is
#: append-only input from other machines; a pathological id must not be able to grow this file
#: without bound.
MAX_KEY_LEN = 512

#: Nor may the file grow past this many pins. Pins are a human's attention list — anyone with a
#: thousand of them has stopped using it as one, and the cap keeps a single read cheap.
MAX_PINS = 500


def pins_path(path=None):
    """The pins file, honouring `FABRIC_STATE` through `state_home()` so a sandboxed test or a
    second fabric on one machine keeps its own list."""
    return path or os.path.join(state_home(), PINS_FILENAME)


def pin_key(resource_name, row_id):
    """The stable key for one row. `<resource>/<id>` — namespaced by resource because ids are
    only unique WITHIN a resource, and a runner and a session may legitimately share a name."""
    return "%s/%s" % (resource_name or "", row_id or "")


def is_pinned(pins, resource_name, row_id):
    return pin_key(resource_name, row_id) in pins


def toggle(pins, resource_name, row_id):
    """`(new_pins, now_pinned)` — pin the row if it is not pinned, unpin it if it is.

    Returns a NEW set rather than mutating, so a caller can decide whether the write succeeded
    before believing the change. At `MAX_PINS` a further pin is refused (an unpin always
    succeeds, so the list can never become a trap you cannot get out of).
    """
    key = pin_key(resource_name, row_id)
    if not row_id:
        return (set(pins), False)
    if key in pins:
        return (set(pins) - {key}, False)
    if len(pins) >= MAX_PINS:
        return (set(pins), False)
    return (set(pins) | {key}, True)


def read_pins(path=None):
    """The pinned keys as a set. An absent, unreadable or malformed file is `set()` — a lost
    preference is never worth an exception on the way to drawing a frame."""
    out = set()
    try:
        with open(pins_path(path), "r", encoding="utf-8") as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError):
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or len(line) > MAX_KEY_LEN:
            continue
        out.add(line)
        if len(out) >= MAX_PINS:
            break
    return out


def write_pins(pins, path=None):
    """Persist the pin set. Returns True on success, False on any failure.

    Written to a temp file and renamed, so an interrupted write leaves the previous list intact
    rather than a half-file — the same discipline the fabric's own record writers use. False
    rather than an exception because the caller is a key handler inside a paint loop: a pin that
    could not be saved should leave the screen alive and the pin unmade, not tear the TUI down.
    """
    target = pins_path(path)
    try:
        ensure_dir(os.path.dirname(target) or ".")
    except OSError:
        pass
    tmp = target + ".tmp"
    body = "".join(sorted(k + "\n" for k in pins if k))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
