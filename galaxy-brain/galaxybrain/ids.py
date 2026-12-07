"""Identifiers and hashes.

A job id is the spine of every acceptance chain in PLAN D-18: it names the bus events, the
claim record, the log file, and the worktree path, so an outside observer with `ps` can bind
a running process to a posted spec without trusting anything the runner says about itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

JOB_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


def now():
    """Epoch seconds as an int — the bus's `ts` unit, matching the cockpit's hooks."""
    return int(time.time())


def new_job_id(when=None):
    """`<yyyymmdd>-<hhmmss>-<6 hex>`, UTC.

    Sortable, greppable, filename-safe, and collision-free from a single assigning conductor
    (D-10: the conductor assigns, so there is no cross-machine id race to lose). UTC rather
    than local time because the id is compared across machines in different places and a
    DST fold would reorder it.
    """
    t = time.gmtime(when if when is not None else time.time())
    return "%s-%s" % (time.strftime("%Y%m%d-%H%M%S", t),
                      os.urandom(3).hex())


def is_job_id(value):
    return bool(isinstance(value, str) and JOB_ID_RE.match(value))


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path, chunk=1 << 20):
    """Streamed, so a hundreds-of-megabyte artifact does not have to fit in memory.

    Returns "" when the file is missing — a missing artifact is a job result to report, not
    an exception to raise inside a reporting path.
    """
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                block = f.read(chunk)
                if not block:
                    break
                h.update(block)
    except OSError:
        return ""
    return h.hexdigest()


def spec_sha256(spec_obj):
    """A stable hash of a job spec, for the claim record.

    `sort_keys` + compact separators so the same spec hashes identically on both machines;
    the claim record carries it so a replayed or duplicated dispatch can be recognised as
    the same work rather than merely the same id.
    """
    return sha256_text(json.dumps(spec_obj, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False))
