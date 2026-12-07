"""`gb up` — submit a project's declared fabric surface (docs/notes/PROPOSALS-FAB-UP.md).

Over `projectfile`: request each declared session (tagged with a `project` label so `fabric
down` and the TUI's project view can find it later) and post each declared job (its ref
resolved to an immutable sha first). Jobs are fire-and-forget — the requester wall (CONTRACT
§4.1: `requester` must be `conductor`) means a job cannot carry a project identity on the bus,
so only sessions are project-managed; jobs return their ids and then belong to the fleet like
any other.

The orchestration is pure but for two injected side-effects — a ref RESOLVER (git) and the two
dispatch calls — so it is tested without git or a bus. `resolve_ref` is the only thing here that
runs a subprocess.
"""
from __future__ import annotations

import subprocess

from . import spec as spec_mod

#: The label key every `fab up` session is tagged with, so `gb down`/`fab ps` can select a
#: project's sessions. Jobs cannot be tagged (the requester wall), so they are not selectable
#: this way — a deliberate limitation, stated rather than worked around.
PROJECT_LABEL = "project"
_RESOLVE_TIMEOUT_S = 30


def resolve_ref(local_repo, ref):
    """`(sha, error)` — a full 40-hex sha passes through unchanged; anything else (a branch,
    `HEAD`) is resolved with `git -C <local_repo> rev-parse --verify <ref>^{commit}`.

    Resolution is against the LOCAL project repo (where `fab up` runs), because `dispatch.post`
    requires a full sha (D-18) and the immutable-commit rule says the sha the operator submitted
    is the sha the acceptance chain compares against. The runner's copy of `repo` must contain
    that commit (the fabric does not clone) — the same discipline every posted job already has.
    """
    ref = (ref or "").strip()
    if spec_mod.SHA_RE.match(ref):
        return ref, ""
    try:
        proc = subprocess.run(
            ["git", "-C", local_repo, "rev-parse", "--verify", "--quiet", "%s^{commit}" % ref],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=_RESOLVE_TIMEOUT_S)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return "", "could not run git to resolve %r in %s: %s" % (ref, local_repo, exc)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip() or "no such commit-ish"
        return "", "git could not resolve %r in %s (%s)" % (ref, local_repo, detail)
    sha = proc.stdout.decode("utf-8", "replace").strip()
    if not spec_mod.SHA_RE.match(sha):
        return "", "git resolved %r to %r, which is not a full commit sha" % (ref, sha)
    return sha, ""


def submit(pf, local_repo, request_session, post_job, resolver=resolve_ref,
           only=None, extra_selectors=None, dry_run=False):
    """Bring `pf` up. Returns a list of result rows (one per session/job).

    `request_session(**kwargs)` and `post_job(**kwargs)` are injected — the CLI passes the real
    `dispatch.request_session` / `dispatch.post` (the latter wired with a health fetcher and the
    admitted set); a test passes fakes. `only` limits to `"sessions"` or `"jobs"`;
    `extra_selectors` augments every entry's placement selectors (the CLI's `--select`);
    `dry_run` resolves and formats everything but submits nothing.

    Each row is `{"kind", "name", "outcome", "target", "detail"}`. Outcomes:
    `requested`/`queued` (submitted), `unassigned`/... (placement declined), `refused`
    (validation), `ref-error` (a job ref would not resolve), or `dry-run`.
    """
    extra = dict(extra_selectors or {})
    rows = []

    if only in (None, "sessions"):
        for kw in pf.session_requests():
            kw = dict(kw)
            kw["selectors"] = dict(kw["selectors"], **extra)
            kw["labels"] = dict(kw["labels"])
            kw["labels"].setdefault(PROJECT_LABEL, pf.project)
            rows.append(_do("session", kw["name"], kw, request_session, dry_run))

    if only in (None, "jobs"):
        for kw in pf.job_posts():
            kw = dict(kw)
            kw["selectors"] = dict(kw["selectors"], **extra)
            name = kw.pop("_name", None) or _job_label(kw)
            sha, err = resolver(local_repo, kw["ref"])
            if err:
                rows.append({"kind": "job", "name": name, "outcome": "ref-error",
                             "target": "", "detail": err})
                continue
            kw["ref"] = sha
            rows.append(_do("job", name, kw, post_job, dry_run))

    return rows


def _do(kind, name, kwargs, call, dry_run):
    if dry_run:
        return {"kind": kind, "name": name, "outcome": "dry-run", "target": "",
                "detail": _summary(kind, kwargs)}
    try:
        result = call(**kwargs)
    except Exception as exc:  # DispatchRefused and any transport/validation error
        problems = getattr(exc, "problems", None)
        detail = "; ".join(problems) if problems else str(exc)
        return {"kind": kind, "name": name, "outcome": "refused", "target": "", "detail": detail}
    outcome = result.get("outcome", "?")
    target = ""
    if kind == "session":
        target = result.get("runner", "")
        name = result.get("name", name)
    else:
        target = (result.get("assignee") or {}).get("name", "")
        if result.get("job_id"):
            name = result["job_id"]
    detail = result.get("reason") or result.get("note") or ""
    return {"kind": kind, "name": name, "outcome": outcome, "target": target, "detail": detail}


def project_sessions(list_fn, project):
    """The local gb session records whose `project` label matches `project`, newest first.

    `list_fn` is `sessions.list_sessions` (injected so this tests without a sessions dir). It
    reads the fabric's OWN records on THIS machine — `gb down` is a local act, exactly like
    `gb session end`, because the tmux server a session lives on is on its runner. A project
    whose sessions run on another runner is torn down THERE (CONTRACT §16.28: there is no
    `session-end-requested` state to pull).
    """
    out = []
    for rec in list_fn() or []:
        if (rec.get("labels") or {}).get(PROJECT_LABEL) == project:
            out.append(rec)
    return out


def teardown(records, end_fn, reason="gb down"):
    """End each record's session via `end_fn(name, reason)` (injected `sessions.end`). Returns a
    result row per session. Ending emits `session-ended` and kills the tmux session; the bus
    keeps the record, so the session stays FOLDED AS ENDED — it is not removed (append-only)."""
    rows = []
    for rec in records:
        name = rec.get("name")
        try:
            closing = end_fn(name, reason)
        except Exception as exc:
            rows.append({"name": name, "outcome": "error", "detail": str(exc)})
            continue
        rows.append({
            "name": closing.get("name", name),
            "outcome": "already-ended" if closing.get("already_ended") else "ended",
            "target": closing.get("runner", ""),
            "detail": "killed" if closing.get("killed") else "already gone",
        })
    return rows


def _job_label(kw):
    argv = kw.get("command")
    if argv:
        return argv[0]
    return "agent-job"


def _summary(kind, kw):
    if kind == "session":
        return "%s %s" % (kw.get("kind", "pinned"),
                          " ".join(kw.get("command") or []) or "(idle shell)")
    what = " ".join(kw.get("command") or []) if kw.get("command") else "claude"
    return "%s @ %s -> %s" % (what, (kw.get("ref") or "")[:12], kw.get("artifact") or "")
