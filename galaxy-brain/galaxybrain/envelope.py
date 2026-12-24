"""The admission envelope: a project's operator-defined bound on what its manager may submit.

THE NARROW OQ4 ANSWER, AND WHAT IT IS NOT. A project's manager session may submit its OWN jobs,
but only by NAMING an operator-authored OPERATION — it never supplies a repo, ref, command,
credential, probe, or target itself. The operator writes the operations; the session picks one
off the menu. Every admission and refusal lands on the bus, bound to the resulting job.

READ THIS ABOUT THE TRUST MODEL (it is a finding, not a caveat). On a single-UID deployment —
everything running as one Unix user, as today — this is a COOPERATIVE bound plus a full AUDIT
trail, NOT a security boundary against a hostile or runaway session. A process under the same
UID as the daemon can post as `conductor`, call `dispatch` directly, or append the bus file
itself; no file mode separates two processes of one user (Codex round, 2026-08-18, CRITICAL 3).
So the envelope bounds a manager that WANTS to be bounded (a buggy loop is caught by the budget,
an unlisted operation is refused, every post is recorded) and it does nothing against one that
does not. Real enforcement needs privilege separation (a distinct UID / a peer-credentialed
posting door / unforgeable per-session capabilities) — a separate, larger piece. This module is
honest about being the policy-and-audit half, and names the missing half rather than pretending
to be it.

The operation model is what makes even the cooperative bound safe against the accidental:
because the session supplies ONLY an operation name, it cannot smuggle a hostile repo/ref
(CRITICAL 2), and cannot attach a `requires:` shell probe that would run arbitrary code before
the claim (CRITICAL 1) — `requires`/`needs`/`command`/`repo`/`ref`/`targets` are all the
operator's, expanded here, never taken from the request.

TOTAL AND SIDE-EFFECT-FREE. Loading, resolving, folding usage, and checking never raise on bad
input. The bus read, the ref resolution (git), and the post are the caller's.
"""
from __future__ import annotations

import collections
import os
import re

from . import events as events_mod
from . import json_or_yaml
from . import sessions as sessions_mod

VERSION = 1
MAX_TIMEOUT_S = 86400
#: A requester is `conductor` (unbounded, no envelope) or a session subject fsession/<runner>/<name>.
REQUESTER_RE = re.compile(r"^fsession/[^/\s]+/[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
DEFAULT_DIRNAME = "envelopes"


def budget_max_timeout_s(budget):
    """The budget's timeout ceiling, or the built-in maximum when it does not set one.

    ONE function because the same expression appeared in three places — the accessor here
    and twice inline in `_validate` — and three copies of a default are three chances to
    change one of them.

    **The fallback itself is defensive, not load-bearing, and that is worth being exact
    about.** `_budget` REQUIRES `max_timeout_s`: a budget without it collects
    "budget.max_timeout_s must be an int 1..86400, got None" and the envelope never becomes
    valid. So `.get`'s default can only be reached on a budget that has already failed
    validation — during the same `_validate` pass that is recording why, or through an
    `Envelope` a caller built directly. No VALID envelope ever uses it.

    I first wrote this docstring claiming a drifted default would let an envelope "be accepted
    at post time under a limit the accessor no longer agreed with". That is not reachable, and
    the test I wrote to prove it failed against the real code — which is how the requirement
    came to light. The de-duplication is still right; the danger it removes is smaller than I
    first claimed.

    The accessor was also DEAD: its siblings `max_concurrent()` and `max_per_hour()` are both
    called from `spend_check`, and it was not called from anywhere. A dead accessor beside two
    live ones reads as an oversight rather than a decision, which is what made the duplicate
    easy to write. `_validate` cannot use the accessor itself — it runs on the raw budget dict
    before any `Envelope` exists — which is precisely why the shared default belongs here and
    not on the class.
    """
    return budget.get("max_timeout_s", MAX_TIMEOUT_S)
_EXTENSIONS = (".yml", ".yaml", ".json")

_TOP_KEYS = {"version", "project", "requesters", "operations", "budget"}
_OP_KEYS = {"repo", "ref", "command", "requires", "needs", "targets", "artifact", "timeout_s"}
_BUDGET_KEYS = {"max_concurrent", "max_per_hour", "max_timeout_s"}

Usage = collections.namedtuple("Usage", "concurrent last_hour")
Decision = collections.namedtuple("Decision", "admitted rule reason")


class Operation(object):
    """One operator-authored job shape. The session names it; the fabric expands it. Every
    field is the OPERATOR's — none is taken from the session's request."""

    def __init__(self, name, repo, ref, command, requires, needs, targets, artifact, timeout_s):
        self.name = name
        self.repo = repo
        self.ref = ref
        self.command = list(command)
        self.requires = list(requires)
        self.needs = list(needs)
        self.targets = list(targets)
        self.artifact = artifact
        self.timeout_s = timeout_s


class Envelope(object):
    def __init__(self, project="", requesters=None, operations=None, budget=None,
                 problems=None, path=""):
        self.project = project
        self.requesters = list(requesters or [])
        self.operations = dict(operations or {})     # name -> Operation
        self.budget = dict(budget or {})
        self.problems = list(problems or [])
        self.path = path

    @property
    def ok(self):
        return not self.problems

    def max_timeout_s(self):
        return budget_max_timeout_s(self.budget)

    def max_concurrent(self):
        return self.budget.get("max_concurrent", 0)

    def max_per_hour(self):
        return self.budget.get("max_per_hour", 0)


def envelopes_dir(state_home):
    return os.path.join(state_home, DEFAULT_DIRNAME)


# ----- loading ---------------------------------------------------------------

def load(path):
    """Read + parse one envelope file. Never raises: a read error is a problem in the result.

    The file must be a REGULAR file (not a symlink or device) so a swapped symlink cannot
    redirect the operator's authority elsewhere (Codex MEDIUM 9). Ownership/mode are not
    enforced here — on single-UID they cannot distinguish anything (see the module docstring);
    the parent `$FABRIC_STATE` is already the operator's 0700 dir on POSIX.
    """
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return Envelope(problems=["%s is not a regular file" % path], path=path)
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        return Envelope(problems=["cannot read %s: %s" % (path, exc)], path=path)
    return loads(text, path=path)


def loads(text, path=""):
    data, err = json_or_yaml.parse(text, path)
    if err:
        return Envelope(problems=[err], path=path)
    return parse(data, path=path)


def parse(data, path=""):
    """Validate a parsed mapping into an Envelope. Total: collects problems, never raises."""
    problems = []
    if not isinstance(data, dict):
        return Envelope(problems=["top level must be a mapping, got %s"
                                  % type(data).__name__], path=path)
    if data.get("version") != VERSION:
        problems.append("version must be %d, got %r" % (VERSION, data.get("version")))
    project = data.get("project", "")
    if not isinstance(project, str) or not sessions_mod.NAME_RE.match(project):
        problems.append("project must be a slug, got %r" % (project,))
        project = project if isinstance(project, str) else ""
    for key in sorted(set(data) - _TOP_KEYS):
        problems.append("unknown key %r (allowed: %s)" % (key, ", ".join(sorted(_TOP_KEYS))))

    requesters = _str_list(data.get("requesters"), "requesters", problems)
    for r in requesters:
        if not REQUESTER_RE.match(r):
            problems.append("requesters: %r is not a session subject "
                            "(fsession/<runner>/<name>)" % (r,))
    if not requesters:
        problems.append("requesters must list at least one session subject")

    operations = _operations(data.get("operations"), problems)
    budget = _budget(data.get("budget"), problems)
    for name, op in operations.items():
        ceiling = budget_max_timeout_s(budget)
        if op.timeout_s > ceiling:
            problems.append("operation %s: timeout_s %d exceeds budget.max_timeout_s %d"
                            % (name, op.timeout_s, ceiling))

    return Envelope(project=project, requesters=requesters, operations=operations,
                    budget=budget, problems=problems, path=path)


def resolve(requester, dir_path):
    """The one Envelope whose `requesters:` lists `requester`, or `(None, reason)`.

    Zero matches -> refuse; more than one -> refuse (never a silent pick). A malformed envelope
    that lists the requester is itself a refusal: absence of a valid bound is never
    default-allow. Binding subject->project through the OPERATOR FILE, not a bus label, is what
    makes a forged `session-started` irrelevant here (Codex HIGH 4).
    """
    try:
        names = sorted(os.listdir(dir_path))
    except OSError:
        return None, "no admission envelope for requester %s (no envelopes dir)" % requester
    matches = []
    for name in names:
        if not name.endswith(_EXTENSIONS):
            continue
        env = load(os.path.join(dir_path, name))
        if requester in env.requesters:
            matches.append(env)
    if not matches:
        return None, "no admission envelope authorises requester %s" % requester
    if len(matches) > 1:
        projects = ", ".join(sorted(e.project or e.path for e in matches))
        return None, ("requester %s is listed in %d envelopes (%s); the operator must make it "
                      "unambiguous" % (requester, len(matches), projects))
    env = matches[0]
    if not env.ok:
        return None, ("the envelope authorising %s (%s) is malformed: %s"
                      % (requester, env.path, "; ".join(env.problems)))
    return env, ""


def expand(op):
    """The operator's spec kwargs for `dispatch.post`, from an Operation. The `ref` is the
    operation's declared ref (`HEAD` or a sha) — the CALLER resolves it to a full sha against
    `op.repo` before posting, exactly as `gb up` does. Placement is pinned to the
    operation's `targets` (Codex HIGH 5): the caller passes them as the allowed-fingerprint set,
    which the requester cannot widen because it never touched them."""
    return {
        "repo": op.repo,
        "ref": op.ref,
        "command": list(op.command),
        "requires": list(op.requires),
        "needs": list(op.needs),
        "artifact": op.artifact,
        "timeout_s": op.timeout_s,
        "targets": list(op.targets),
    }


# ----- usage (budget) folded from the bus ------------------------------------

def usage_for(events, requesters, now):
    """`Usage(concurrent, last_hour)` for jobs whose requester is in `requesters`.

    Deduped by job_id so federation's mirrored copies cannot double-count (Codex "not a break").
    Concurrent = distinct job_ids by these requesters whose LATEST state is non-terminal;
    last_hour = distinct job_ids first `job-queued` within 3600s. Pure over the parsed bus.
    """
    want = set(requesters or [])
    owner = {}
    latest = {}
    queued_ts = {}
    for ev in events or []:
        state = ev.get("state", "")
        if not state.startswith("job-"):
            continue
        job = ev.get("job") or {}
        jid = job.get("job_id")
        if not jid:
            continue
        ts = ev.get("ts", 0)
        if state in events_mod.TERMINAL_JOB_STATES and not events_mod.is_terminal_job_event(ev):
            continue                           # a forgery notice naming a live job ends nothing (A'' C1, N5)
        if state == "job-queued":
            requester = (job.get("spec") or job).get("requester") or job.get("requester")
            if requester in want:
                owner[jid] = True
                if jid not in queued_ts or ts < queued_ts[jid]:
                    queued_ts[jid] = ts
        prev = latest.get(jid)
        if prev is None or ts >= prev[0]:
            latest[jid] = (ts, state)
    concurrent = 0
    for jid in owner:
        _ts, state = latest.get(jid, (0, ""))
        if state not in events_mod.TERMINAL_JOB_STATES:
            concurrent += 1
    last_hour = sum(1 for _jid, ts in queued_ts.items() if ts >= now - 3600)
    return Usage(concurrent=concurrent, last_hour=last_hour)


# ----- the check -------------------------------------------------------------

def check(env, requester, operation_name, usage):
    """Admit a request to run `operation_name` as `requester`? `Decision(admitted, rule, reason)`.

    The session supplies ONLY the operation name and its (cooperative) identity; everything else
    is the operator's, so the check is just: is the requester listed, is the operation defined,
    and is the budget clear. Every refusal names its rule. The budget counts must be folded
    UNDER THE SAME LOCK as the subsequent post (Codex HIGH 6), which is the caller's job — this
    function is pure.
    """
    if requester not in env.requesters:
        return Decision(False, "requester",
                        "requester %s is not listed in the %s envelope" % (requester, env.project))
    if operation_name not in env.operations:
        return Decision(False, "operation",
                        "operation %r is not defined in the %s envelope (defined: %s)"
                        % (operation_name, env.project, sorted(env.operations)))
    if usage.concurrent >= env.max_concurrent():
        return Decision(False, "concurrency",
                        "%s already has %d job(s) in flight; the envelope allows %d"
                        % (env.project, usage.concurrent, env.max_concurrent()))
    if usage.last_hour >= env.max_per_hour():
        return Decision(False, "rate",
                        "%s has posted %d job(s) this hour; the envelope allows %d"
                        % (env.project, usage.last_hour, env.max_per_hour()))
    return Decision(True, "", "admitted by the %s envelope: operation %s"
                    % (env.project, operation_name))


# ----- small validators ------------------------------------------------------

def _str_list(value, key, problems):
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append("%s must be a list, got %s" % (key, type(value).__name__))
        return []
    out = []
    for v in value:
        if not isinstance(v, str) or not v.strip():
            problems.append("%s: every entry must be a non-empty string, got %r" % (key, v))
            continue
        out.append(v)
    return out


def _operations(value, problems):
    if value is None:
        problems.append("operations is required (a mapping of name -> operation)")
        return {}
    if not isinstance(value, dict):
        problems.append("operations must be a mapping, got %s" % type(value).__name__)
        return {}
    out = {}
    for name, spec in sorted(value.items()):
        if not isinstance(name, str) or not sessions_mod.NAME_RE.match(name):
            problems.append("operations: %r is not a valid operation name" % (name,))
            continue
        op = _operation(name, spec, problems)
        if op is not None:
            out[name] = op
    if not out and not problems:
        problems.append("operations must define at least one operation")
    return out


def _operation(name, spec, problems):
    where = "operation %s" % name
    if not isinstance(spec, dict):
        problems.append("%s must be a mapping, got %s" % (where, type(spec).__name__))
        return None
    for key in sorted(set(spec) - _OP_KEYS):
        problems.append("%s: unknown key %r" % (where, key))
    repo = _req_str(spec.get("repo"), where, "repo", problems)
    ref = spec.get("ref", "HEAD")
    if not isinstance(ref, str) or not ref.strip():
        problems.append("%s: ref must be a non-empty string (a sha or HEAD)" % where)
        ref = "HEAD"
    command = _argv(spec.get("command"), where, problems)
    requires = _str_list(spec.get("requires"), "%s.requires" % where, problems)
    needs = _str_list(spec.get("needs"), "%s.needs" % where, problems)
    targets = _str_list(spec.get("targets"), "%s.targets" % where, problems)
    if not targets:
        problems.append("%s: targets must list at least one runner fingerprint (a job with no "
                        "target pin would place anywhere)" % where)
    artifact = _req_str(spec.get("artifact"), where, "artifact", problems)
    timeout_s = spec.get("timeout_s", 3600)
    if not isinstance(timeout_s, int) or isinstance(timeout_s, bool) \
            or not (1 <= timeout_s <= MAX_TIMEOUT_S):
        problems.append("%s: timeout_s must be an int 1..%d, got %r"
                        % (where, MAX_TIMEOUT_S, timeout_s))
        timeout_s = 3600
    return Operation(name, repo, ref.strip(), command, requires, needs, targets,
                     artifact, timeout_s)


def _budget(value, problems):
    if value is None:
        problems.append("budget is required (max_concurrent, max_per_hour, max_timeout_s)")
        return {}
    if not isinstance(value, dict):
        problems.append("budget must be a mapping, got %s" % type(value).__name__)
        return {}
    for key in sorted(set(value) - _BUDGET_KEYS):
        problems.append("budget: unknown key %r" % (key,))
    out = {}
    for key in ("max_concurrent", "max_per_hour"):
        v = value.get(key)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            problems.append("budget.%s must be a non-negative int, got %r" % (key, v))
        else:
            out[key] = v
    tmo = value.get("max_timeout_s")
    if not isinstance(tmo, int) or isinstance(tmo, bool) or not (1 <= tmo <= MAX_TIMEOUT_S):
        problems.append("budget.max_timeout_s must be an int 1..%d, got %r" % (MAX_TIMEOUT_S, tmo))
    else:
        out["max_timeout_s"] = tmo
    return out


def _req_str(value, where, key, problems):
    if not isinstance(value, str) or not value.strip():
        problems.append("%s: %s is required (a non-empty string)" % (where, key))
        return ""
    return value.strip()


def _argv(value, where, problems):
    if not isinstance(value, list) or not value or not all(isinstance(a, str) for a in value):
        problems.append("%s: command must be a non-empty list of strings, got %r"
                        % (where, value))
        return []
    return list(value)
