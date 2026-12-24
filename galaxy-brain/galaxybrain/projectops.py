"""Signed open and evict requests for a project's working copy, and the runner's handlers.

THE THREAT. A line on the conductor's bus makes a runner clone a remote, or delete a directory.
Three enforcement points, none of which a request can waive:

(a) the conductor's signature, verified by the runner before anything else, exactly as for
    `session-requested` (`remotesig.sign_exec` here, `Runner.exec_signature_problem` there);
(b) the path, computed on the runner from two slugs by `rehydrate.work_path` and confined to
    `<state_home>/projects-work`; a request cannot name a path;
(c) `evict.check`, which has no force path.

THE REMOTE RECORD. Whoever works in a copy can point its origin anywhere, itself included. So
after an open succeeds the runner writes the signed request's remote beside the copy, not inside
it (`remote_record_path`), and evict requires origin to equal it. No record, or one that cannot
be read as a remote, is `origin-untrusted`. A record that cannot be written fails the open
(`clone-failed`); the copy stays, and opening it again writes the record.

CONDUCTOR SIDE. `request_open` / `request_evict` build a `project-open-requested` /
`project-evict-requested` event, sign it and append it. Each carries `req_id` (`r-` + 12 hex)
inside the signed body; every answer the runner writes echoes it, and callers match on it.

RUNNER SIDE. `handle(runner, ev)` is called by `Runner.handle_event`. It mirrors
`Runner.handle_session_request` step for step (for_me, slug check, seen-set, signature,
freshness, seen-set room), then validates the request again, marks it seen BEFORE acting (so a
replay during a long clone is dropped) and hands the act to a worker thread, returning at once:
the runner's loop is never blocked by git. One worker per `(project, name)` and at most
`MAX_WORKERS` in the process; anything beyond is answered `rule: busy`.

THREADS AND `Runner.emit`. Workers answer through `runner.emit`. `Runner.emit` is
`events.validate` (pure) followed by `bus.append`, which holds the process-wide
`threading.Lock` of `bus.bus_lock` and the OS lock on `<bus>.lock` around the write. It is
therefore safe to call from a worker thread, and no further lock is taken here.

WHAT REACHES THE BUS. Only ids, slugs, shas, numbers and closed codes (`rule`, `rules`). Never
git's stderr (`RehydrateError.detail` goes to the runner's log only) and never the remote URL
in an event the runner writes (`evict.stamp()["remote"]` may embed credentials).
"""
from __future__ import annotations

import os
import re
import secrets
import sys
import threading

from . import bus, events, evict, labels, proc, rehydrate, remotesig, state_home, transport

try:                                              # a jobs-only install has no sessions module
    from . import sessions as sessions_mod
except ImportError:                               # pragma: no cover
    sessions_mod = None

SOURCE = "conductor"
OPEN = "project-open-requested"
EVICT = "project-evict-requested"

#: Must equal `projects.REPO_CONFIG_NAMES` (PR-02). Kept here so this module does not import
#: `galaxybrain.projects`; a test in PR-02's gate compares the two.
REPO_CONFIG_NAMES = (".codex", ".claude", "AGENTS.md", ".mcp.json")

#: PR-01's remote rule (`projectfile._REMOTE_RE`, a private name there), copied.
#: URL remotes are printable ASCII without `?` or `#`: a query or fragment can carry a token.
REMOTE_RE = re.compile(r'''git@[A-Za-z0-9.-]+:[A-Za-z0-9._/-]+|(?:ssh|https)://[!"$->@-~]+''')
MAX_REMOTE_LEN = 300
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
REQ_ID_RE = re.compile(r"^r-[0-9a-f]{12}$")

#: At most this many open/evict workers run at once in one process.
MAX_WORKERS = 2

# Closed codes this module adds to rehydrate.CODES and evict.CHECKS.
BUSY = "busy"
BAD_REQUEST = "bad-request"
DRY_RUN = "dry-run"
NO_ISOLATION_PRINCIPAL = "no-isolation-principal"

_lock = threading.Lock()
_active = {}          # (project, name) -> threading.Thread


class ProjectOpsError(Exception):
    """A request could not be written. `code` is a closed code: unknown-node, unsigned,
    bad-request, not-recorded."""

    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


def new_req_id():
    return "r-" + secrets.token_hex(6)


def _log(message):
    try:
        sys.stderr.write("gb projectops: %s\n" % message)
        sys.stderr.flush()
    except Exception:                             # noqa: BLE001
        pass


def _ref_ok(ref):
    return isinstance(ref, str) and (ref == "HEAD" or bool(SHA_RE.fullmatch(ref)) or bool(REF_RE.fullmatch(ref)))


def _copy_branch(value):
    """A branch name read from the copy, or "": an agent in the copy may have chosen it."""
    return value if isinstance(value, str) and REF_RE.fullmatch(value) else ""


def _copy_sha(value):
    return value if isinstance(value, str) and SHA_RE.fullmatch(value) else ""


def _has_credentials(remote):
    """True for userinfo in an http(s) URL, or a password in an ssh one.

    Copied in projectfile.py, rehydrate.py and projectops.py; the three copies must agree.
    """
    found = re.search(r"(?i)(https?|ssh)://([^/]*)@", remote)
    return bool(found) and (found.group(1).lower() != "ssh" or ":" in found.group(2))


def open_problem(remote, ref, branch):
    """"" when `remote`, `ref` and `branch` are acceptable, else BAD_REQUEST."""
    if (not isinstance(remote, str) or len(remote) > MAX_REMOTE_LEN or remote.startswith("-")
            or not REMOTE_RE.fullmatch(remote) or _has_credentials(remote)):
        return BAD_REQUEST
    if not _ref_ok(ref):
        return BAD_REQUEST
    if not isinstance(branch, str) or (branch and not REF_RE.fullmatch(branch)):
        return BAD_REQUEST
    return ""


# ----- the remote record ------------------------------------------------------------------------

def remote_record_path(project, name, home):
    """`<work_root>/<project>/.<name>.remote`: beside the copy, never inside it. A slug cannot start
    with a dot, so no copy can have this path. ValueError as `rehydrate.work_path`."""
    copy = rehydrate.work_path(project, name, home)
    return os.path.join(os.path.dirname(copy), "." + name + ".remote")


def write_remote_record(project, name, home, remote):
    """Record, owner-only and atomically, the remote this copy was opened from."""
    transport._write_private(remote_record_path(project, name, home), remote + "\n")


def _recorded_remote(project, name, home):
    """The recorded remote, or "" (which no origin equals) if there is none to be trusted."""
    try:
        with open(remote_record_path(project, name, home), "r", encoding="ascii", newline="") as fh:
            text = fh.read(MAX_REMOTE_LEN + 3)     # one past the longest good record, "\r\n" included
    except (OSError, ValueError):
        return ""
    if not text.endswith("\n"):
        return ""
    # transport._write_private writes in text mode and takes no newline option, so on Windows the
    # line ends "\r\n". Remove that one line ending only; the remote rule refuses any other.
    remote = text[:-1]
    if remote.endswith("\r"):
        remote = remote[:-1]
    if open_problem(remote, "HEAD", ""):
        return ""
    return remote


# ----- conductor side ---------------------------------------------------------------------------

def _assignee(node, inventory):
    inv = labels.read_inventory() if inventory is None else inventory
    for fingerprint, entry in sorted((inv or {}).items()):
        if isinstance(entry, dict) and entry.get("name") == node:
            return {"name": node, "fingerprint": fingerprint}
    raise ProjectOpsError("unknown-node")


def _slugs_ok(project, name):
    try:
        rehydrate.work_path(project, name, state_home())
    except ValueError:
        raise ProjectOpsError(BAD_REQUEST)


def _sign_and_append(ev):
    prose = remotesig.sign_exec(ev)
    if prose:
        _log("could not sign %s: %s" % (ev.get("state"), prose))
        raise ProjectOpsError("unsigned")
    if not bus.append(ev):
        raise ProjectOpsError("not-recorded")
    return ev


def request_open(project, name, remote, ref, branch, assignee, inventory=None):
    """Append a signed `project-open-requested` for runner `assignee`; return the event."""
    _slugs_ok(project, name)
    branch = branch or ""
    if open_problem(remote, ref, branch):
        raise ProjectOpsError(BAD_REQUEST)
    who = _assignee(assignee, inventory)
    payload = {"id": project, "name": name, "req_id": new_req_id(), "assignee": who,
               "remote": remote, "ref": ref, "branch": branch, "requested_by": "dispatch"}
    ev = events.project_event(OPEN, project, payload, "open %s/%s requested on %s" % (project, name, who["name"]),
                              SOURCE)
    return _sign_and_append(ev)


def request_evict(project, name, assignee, inventory=None, dry=False):
    """Append a signed `project-evict-requested` for runner `assignee`; return the event.
    With `dry=True` the runner removes nothing and answers with what `evict.check` found."""
    _slugs_ok(project, name)
    who = _assignee(assignee, inventory)
    payload = {"id": project, "name": name, "req_id": new_req_id(), "assignee": who,
               "requested_by": "dispatch"}
    if dry:
        payload["dry"] = True
    ev = events.project_event(EVICT, project, payload, "%sevict %s/%s requested on %s"
                              % ("dry " if dry else "", project, name, who["name"]), SOURCE)
    return _sign_and_append(ev)


# ----- runner side ------------------------------------------------------------------------------

def _answer(runner, state, project, name, req_id, fields, msg):
    payload = {"id": project, "name": name}
    if req_id:
        payload["req_id"] = req_id
    payload.update(fields)
    ev = events.project_event(state, project, payload, msg, "runner/%s" % runner.name)
    return runner.emit(ev)


def _refuse(runner, kind, project, name, req_id, rule, rules=None, dry=False):
    state = "project-open-refused" if kind == OPEN else "project-evict-refused"
    fields = {"rule": rule, "rules": list(rules) if rules is not None else [rule]}
    if dry:
        fields["dry"] = True
    verb = "open" if kind == OPEN else "evict"
    _answer(runner, state, project, name, req_id, fields,
            "%s %s/%s refused on %s: %s" % (verb, project, name, runner.name, rule))
    return True


def session_live_in(path):
    """A callable for `evict.check`: True when any gb session record on this runner that has
    not ended and is not known dead has its cwd inside `path`."""
    root = os.path.join(os.path.normcase(os.path.realpath(path)), "")

    def live():
        if sessions_mod is None:
            return False
        for rec in sessions_mod.list_sessions():
            if rec.get("ended_at") or rec.get("live") is False:
                continue
            cwd = rec.get("cwd")
            if (isinstance(cwd, str) and cwd
                    and os.path.join(os.path.normcase(os.path.realpath(cwd)), "").startswith(root)):
                return True
        return False
    return live


def _protect_work_root(path):
    """Windows only, where mode 0700 means nothing: make the work root above the working copy
    `path` owner-only by ACL, so every clone below it inherits that. False when it could not.
    Here and not in `rehydrate`, which imports nothing from this package."""
    if os.name != "nt":
        return True
    root = os.path.dirname(os.path.dirname(path))       # <work_root>/<project>/<name>
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        return False
    return proc.restrict_windows_acl(root)


def _open_worker(runner, project, name, path, payload, req_id):
    if not _protect_work_root(path):
        runner.log("project %s/%s: open refused: the work root could not be made owner-only" % (project, name))
        return _refuse(runner, OPEN, project, name, req_id, "clone-failed")
    try:
        got = rehydrate.open_copy(payload["remote"], payload["ref"], path, payload.get("branch") or "")
        write_remote_record(project, name, state_home(), payload["remote"])
    except rehydrate.RehydrateError as exc:
        runner.log("project %s/%s: open refused: %s" % (project, name, exc))       # detail: local log only
        code = exc.code if exc.code in rehydrate.CODES else "clone-failed"
        return _refuse(runner, OPEN, project, name, req_id, code)
    except Exception as exc:                                                         # noqa: BLE001
        runner.log("project %s/%s: open failed: %s" % (project, name, type(exc).__name__))
        return _refuse(runner, OPEN, project, name, req_id, "clone-failed")
    present = sorted(n for n in REPO_CONFIG_NAMES if os.path.lexists(os.path.join(path, n)))
    sha = _copy_sha(got.get("sha"))
    _answer(runner, "project-opened", project, name, req_id,
            {"sha": sha, "created": bool(got["created"]), "branch": _copy_branch(got.get("branch")),
             "path": path, "repo_config": present},
            "%s/%s opened at %s on %s" % (project, name, sha[:12], runner.name))
    return True


def _evict_worker(runner, project, name, path, payload, req_id):
    dry = payload.get("dry") is True
    absent = not os.path.lexists(path)
    # Never None, which would skip the comparison: "" refuses.
    remote = _recorded_remote(project, name, state_home())
    if dry:
        try:
            rules = [] if absent else evict.check(path, session_live=session_live_in(path), fetch=True,
                                                  expected_remote=remote)
        except Exception as exc:                                                     # noqa: BLE001
            runner.log("project %s/%s: dry evict check failed: %s" % (project, name, type(exc).__name__))
            rules = ["git-failed"]
        return _refuse(runner, EVICT, project, name, req_id, DRY_RUN, rules, dry=True)
    if absent:
        result = {"evicted": True, "problems": [], "stamp": {}, "freed_bytes": 0}
    else:
        try:
            result = evict.evict(path, session_live=session_live_in(path), expected_remote=remote)
        except Exception as exc:                                                     # noqa: BLE001
            runner.log("project %s/%s: evict failed: %s" % (project, name, type(exc).__name__))
            result = {"evicted": False, "problems": ["git-failed"]}
    if not result.get("evicted"):
        problems = [p for p in (result.get("problems") or []) if p in evict.CHECKS] or ["git-failed"]
        return _refuse(runner, EVICT, project, name, req_id, problems[0], problems)
    try:
        os.remove(remote_record_path(project, name, state_home()))
    except FileNotFoundError:
        pass
    except OSError as exc:      # the copy is gone all the same; the next open overwrites the record
        runner.log("project %s/%s: remote record not removed: %s" % (project, name, type(exc).__name__))
    taken = result.get("stamp") or {}
    # Never the stamp's `remote`: it is the raw origin URL and may embed a credential.
    _answer(runner, "project-evicted", project, name, req_id,
            {"sha": _copy_sha(taken.get("sha")), "branch": _copy_branch(taken.get("branch")),
             "freed_bytes": int(result.get("freed_bytes") or 0)},
            "%s/%s evicted on %s" % (project, name, runner.name))
    return True


def _run(key, worker, args):
    try:
        worker(*args)
    except Exception as exc:                                                         # noqa: BLE001
        args[0].log("project worker %s/%s crashed: %s" % (key[0], key[1], type(exc).__name__))
    finally:
        with _lock:
            _active.pop(key, None)


def join_workers(timeout=None):
    """Wait for every running worker (tests; a clean shutdown). True when none is left."""
    while True:
        with _lock:
            threads = list(_active.values())
        if not threads:
            return True
        for t in threads:
            t.join(timeout)
            if t.is_alive():
                return False


def handle(runner, ev):
    """One open or evict request, in `Runner.handle_session_request`'s order. True when it was
    this runner's to decide; the act itself runs on a worker thread."""
    kind = ev.get("state")
    if kind not in (OPEN, EVICT):
        return False
    payload = ev.get("proj")
    if not isinstance(payload, dict) or not runner.for_me(payload.get("assignee")):
        return False
    project, name = payload.get("id"), payload.get("name")
    try:
        path = rehydrate.work_path(project, name, state_home())
    except ValueError:
        # Refused without an event: a value that cannot be a path segment is not quoted back.
        runner.log("refusing an unsafe project/name from the bus: %r/%r" % (project, name))
        return False

    seen = runner.exec_seen()
    key = remotesig.exec_seen_key(ev)
    if key in seen:
        runner.replays_dropped += 1
        return True

    req_id = payload.get("req_id")
    req_id = req_id if isinstance(req_id, str) and REQ_ID_RE.match(req_id) else ""

    unsigned = runner.exec_signature_problem(ev)
    if unsigned:
        return runner.refuse_unverified(kind, unsigned, name=name)
    if remotesig.exec_freshness(ev):
        limited = getattr(runner, "_limited_refusal", None)       # the runner's N4 rate limit, when it has one
        if limited is not None and limited(kind, remotesig.STALE_SIGNATURE) is None:
            return True
        return _refuse(runner, kind, project, name, req_id, remotesig.STALE_SIGNATURE)
    if not seen.has_room():
        runner.log("ALARM: the seen-set holds %d requests inside the replay window; refusing %s %s/%s (%s)"
                   % (remotesig.EXEC_SEEN_MAX, kind, project, name, remotesig.SEEN_SET_FULL))
        return _refuse(runner, kind, project, name, req_id, remotesig.SEEN_SET_FULL)

    # Decided from here on: every outcome below is final for this signed line.
    runner.mark_seen(ev)
    if not req_id:
        return _refuse(runner, kind, project, name, "", BAD_REQUEST)
    if kind == OPEN:
        if "run_as" in payload or "keygen" in payload:
            return _refuse(runner, kind, project, name, req_id, NO_ISOLATION_PRINCIPAL)
        if open_problem(payload.get("remote"), payload.get("ref"), payload.get("branch") or ""):
            return _refuse(runner, kind, project, name, req_id, BAD_REQUEST)
        worker = _open_worker
    else:
        if "dry" in payload and not isinstance(payload.get("dry"), bool):
            return _refuse(runner, kind, project, name, req_id, BAD_REQUEST)
        worker = _evict_worker

    pair = (project, name)
    with _lock:
        busy = pair in _active or len(_active) >= MAX_WORKERS
        if not busy:
            thread = threading.Thread(target=_run, args=(pair, worker, (runner, project, name, path, payload, req_id)),
                                      name="gb-project-%s-%s" % pair)
            # Not a daemon: a clone or a removal cut off at exit leaves a half-made directory.
            _active[pair] = thread
            thread.start()
    if busy:
        return _refuse(runner, kind, project, name, req_id, BUSY, dry=kind == EVICT and payload.get("dry") is True)
    return True
