"""Admission-envelope submission: a session names an OPERATION, the fabric admits it under a
conductor-local lock and posts it. The cooperative-bound + audit half of OQ4 (see the security
note in `envelope.py` and docs/notes/PROPOSALS-ADMISSION-ENVELOPE.md).

THE LOCK closes the check-then-act race (Codex HIGH 6): fold usage -> check -> append the audit
event -> post all happen while holding a conductor-local `flock`, so N concurrent posters cannot
each fold `concurrent=0` and all slip past a budget of one. THE ORDER matters too (Codex MEDIUM
8): the `envelope-admitted` audit event is appended BEFORE the job, bound to the job_id it
authorises, and if that append fails the job is not posted.

Impure by nature (bus, lock, git, post) but every side effect is injected, so the orchestration
is tested without any of them.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os

from . import bus as bus_mod
from . import dispatch as dispatch_mod
from . import envelope as envelope_mod
from . import events as events_mod
from . import ids
from . import labels as labels_mod
from . import spec as spec_mod
from . import state_home

LOCK_NAME = "admission.lock"
SOURCE = "conductor"
#: A bounded cap on a refusal reason on the bus, so a refusal loop cannot inflate the
#: append-only log (Codex HIGH 7). The operation name and rule are already short.
_REASON_CAP = 300


@contextlib.contextmanager
def _flock(path):
    """A conductor-local exclusive lock. Best-effort: where `fcntl` is absent (win32, not a
    conductor), it degrades to no lock — the conductor is POSIX."""
    fd = None
    try:
        import fcntl
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            fd = None
    try:
        yield
    finally:
        if fd is not None:
            try:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


#: Fold the bus this many bytes at a time. The concurrency budget is a property of the WHOLE
#: history (net in-flight jobs by this requester), so this still scans it — but a chunk at a time,
#: so a large bus never lands in memory as one string (readiness gap #4, a maintainer's ruling).
_BUS_CHUNK_BYTES = 1 << 20


def _events_from_bus(read_from):
    out = []
    offset = 0
    while True:
        text, new_offset = read_from(offset, _BUS_CHUNK_BYTES)
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        if new_offset <= offset:
            break
        offset = new_offset
    return out


def _refuse(requester, project, operation, rule, reason, append):
    ev = events_mod.envelope_event(
        "envelope-refused", requester,
        {"project": project, "operation": operation, "rule": rule,
         "reason": reason[:_REASON_CAP]},
        # `operation` is the caller's argv, unmatched on a resolve/operation refusal: a plain token
        # or "?" in the msg, which crosses machines (federation.foreign_line); the payload keeps it
        "envelope refused %s for %s: %s" % (labels_mod.msg_token(operation), requester, rule), SOURCE)
    append(ev)
    return {"outcome": "refused", "rule": rule, "reason": reason,
            "requester": requester, "operation": operation}


def submit(requester, operation_name, *, envelopes_dir=None, resolve_ref, now,
           post_fn=None, read_from=None, append=None, lock_path=None,
           health=None, inventory=None):
    """Admit and post `operation_name` as `requester`. Returns a result dict.

    Injected: `resolve_ref(repo, ref) -> (sha, err)`, `now` (epoch int), and (defaulting to the
    real ones) `post_fn`=dispatch.post, `read_from`=bus.read_from, `append`=bus.append. `health`
    and `inventory` are passed through to `post_fn` for placement.
    """
    home = state_home()
    envelopes_dir = envelopes_dir or envelope_mod.envelopes_dir(home)
    post_fn = post_fn or dispatch_mod.post
    read_from = read_from or bus_mod.read_from
    append = append or bus_mod.append
    lock_path = lock_path or os.path.join(home, LOCK_NAME)

    if not spec_mod.is_valid_requester(requester) or requester == spec_mod.CONDUCTOR:
        return {"outcome": "refused", "rule": "requester",
                "reason": "not a session subject: %r" % (requester,),
                "requester": requester, "operation": operation_name}

    env, reason = envelope_mod.resolve(requester, envelopes_dir)
    if env is None:
        return _refuse(requester, "", operation_name, "resolve", reason, append)

    with _flock(lock_path):
        events = _events_from_bus(read_from)
        usage = envelope_mod.usage_for(events, env.requesters, now)
        decision = envelope_mod.check(env, requester, operation_name, usage)
        if not decision.admitted:
            return _refuse(requester, env.project, operation_name, decision.rule,
                           decision.reason, append)

        op = env.operations[operation_name]
        kw = envelope_mod.expand(op)
        sha, err = resolve_ref(kw["repo"], kw["ref"])
        if err:
            return _refuse(requester, env.project, operation_name, "ref", err, append)
        kw["ref"] = sha

        job_id = ids.new_job_id()
        targets = kw.pop("targets")
        auth_sha = hashlib.sha256(
            json.dumps({"op": op.name, "repo": kw["repo"], "ref": sha,
                        "command": kw["command"], "needs": kw["needs"],
                        "requires": kw["requires"], "targets": targets},
                       sort_keys=True).encode("utf-8")).hexdigest()

        # Append the audit event BEFORE the job, bound to the job_id it authorises. If the
        # append fails, do not post (Codex MEDIUM 8).
        admit_ev = events_mod.envelope_event(
            "envelope-admitted", requester,
            {"project": env.project, "operation": op.name, "job_id": job_id,
             "auth_sha256": auth_sha, "targets": len(targets)},
            "envelope admitted %s for %s -> job %s" % (op.name, requester, job_id), SOURCE)
        if not append(admit_ev):
            return {"outcome": "error", "rule": "audit",
                    "reason": "the envelope-admitted event could not be appended; job not posted",
                    "requester": requester, "operation": operation_name}

        result = post_fn(job_id=job_id, requester=requester, targets=targets,
                         health=health, inventory=inventory, **kw)
        result["outcome_envelope"] = "admitted"
        result["job_id"] = result.get("job_id") or job_id
        result["auth_sha256"] = auth_sha
        result["operation"] = op.name
        result["project"] = env.project
        return result
