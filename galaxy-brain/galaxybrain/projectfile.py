"""The project file: a repo-native declaration of what a project puts on the fabric.

`.fabric.yml` (or `.fabric.json`) DESCRIBES a project's fabric surface — its long-lived
`sessions` and its `jobs` — as declarations over primitives that ALREADY EXIST (`gb session
request` and `gb post`). It may also describe `roles`, a `remote`, a `runbook`, custom `lifecycle`
states and `kind: lane` sessions; those are requests only, and anything that is authority (branches,
budget, keys, a host) is refused by name. It provisions nothing, owns no resources, and grants no authority:
`needs` entries are NAMES the runner must already hold (never values), `requires` are stable
host-prerequisite probes, and jobs are pinned to an immutable commit. See docs/notes/PROPOSALS-FAB-UP.md,
and the manifest ruling (docs/notes/PROPOSALS-PROJECT-MANIFEST.md §7) for why this is the shape that
survives rather than the provisioning system that was ruled "not yet".

TOTAL AND SIDE-EFFECT-FREE. `load`/`loads`/`parse` never raise on bad input — they collect
`problems` a human reads, exactly like `spec.parse` and `events.validate`. Nothing here touches
the bus, the network, or git: `.session_requests()` and `.job_posts()` return the kwargs for
`dispatch.request_session` / `dispatch.post`, and the caller (the `fab up` CLI) is what resolves
a job's ref to a sha and submits. That keeps every side effect in one place and this module
testable without a fabric.

FORMAT (ruled 2026-08-18: subset-YAML + JSON). JSON is parsed natively — a `.fabric.json`, or a
`.fabric.yml` whose content is JSON — and anything else goes through the strict subset-YAML
loader (`yamlsubset`), which parses the small fixed shape this schema needs and refuses every
other construct by name rather than guessing.
"""
from __future__ import annotations

import os
import re

from . import json_or_yaml
from . import sessions as sessions_mod

VERSION = 1
#: A project name is the same safe slug a session name is (letters/digits/-/_), because it is
#: used to namespace session names on the bus and to tag the project's jobs.
PROJECT_RE = sessions_mod.NAME_RE
SESSION_KINDS = ("pinned", "job", "lane")
DEFAULT_TIMEOUT_S = 3600
MAX_TIMEOUT_S = 86400
#: Searched in order when no explicit file is given.
DEFAULT_FILENAMES = (".fabric.yml", ".fabric.yaml", ".fabric.json")

_TOP_KEYS = {"version", "project", "sessions", "jobs", "remote", "runbook", "roles",
             "lifecycle"}
_SESSION_KEYS = {"name", "kind", "select", "labels", "requires", "needs", "cwd", "command",
                 "role", "lane"}
_JOB_KEYS = {"name", "repo", "ref", "select", "labels", "requires", "needs", "artifact",
             "timeout", "command", "prompt", "agent"}
_ROLE_KEYS = {"instructions", "harness", "model", "worker_class", "priority"}
_LANE_KEYS = {"push", "template", "ref", "worktree_owner", "ttl", "idle_reap", "on_merged",
              "isolation"}
_STATE_KEYS = ("places", "reaps_idle", "evicts", "quiet")
_BUILTIN_STATES = ("active", "dormant", "archived")
#: Keys that would be authority. They come from a grant or the operator's policy files, so a role
#: or a lane that carries one is refused by name rather than as a merely unknown key.
_AUTHORITY_KEYS = {"branches", "budget", "may_run", "permission_mode", "worker", "host", "node",
                   "key", "deploy_key"}
# All of these are used with `fullmatch`: `$` alone would let a trailing newline through.
_SLUG_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
_MODEL_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_DURATION_RE = re.compile(r"[1-9][0-9]{0,3}[hd]")
#: URL remotes are printable ASCII without `?` or `#`: a query or fragment can carry a token.
#: rehydrate.py and projectops.py copy this pattern; the three copies must agree.
_REMOTE_RE = re.compile(r'''git@[A-Za-z0-9.-]+:[A-Za-z0-9._/-]+|(?:ssh|https)://[!"$->@-~]+''')
#: A value matching this is never quoted in a problem. Whitespace is left to the pattern check.
_UNQUOTABLE_RE = re.compile(r"[?#]|[^\x20-\x7e\t\r\n]")
MAX_REMOTE_LEN = 300
MAX_RELPATH_LEN = 200
MAX_LANE_SESSION_LEN = 64


class ProjectFile(object):
    """A parsed, validated project file. `ok` is True only when `problems` is empty.

    `sessions` and `jobs` hold the validated declarations (normalised dicts); the two mapping
    methods turn them into the exact kwargs the dispatch layer expects. `roles` maps a role name
    to its defaulted dict; `lifecycle` is `{}` or `{"states": {name: {four booleans}}}`.
    """

    def __init__(self, project="", sessions=None, jobs=None, problems=None, path="",
                 remote="", runbook="", roles=None, lifecycle=None):
        self.project = project
        self.remote = remote
        self.runbook = runbook
        self.roles = dict(roles or {})
        self.lifecycle = dict(lifecycle or {})
        self.sessions = list(sessions or [])
        self.jobs = list(jobs or [])
        self.problems = list(problems or [])
        self.path = path

    @property
    def ok(self):
        return not self.problems

    def session_requests(self):
        """One kwargs dict per session, ready to splat into `dispatch.request_session`.
        `kind: lane` entries are skipped: a lane is started by `gb lane up`, never by `gb up`."""
        out = []
        for s in self.sessions:
            if s.get("kind") == "lane":
                continue
            out.append({
                "name": s["name"],
                "kind": s.get("kind", "pinned"),
                "command": list(s.get("command") or []),
                "cwd": s.get("cwd", ""),
                "labels": dict(s.get("labels") or {}),
                "needs": list(s.get("needs") or []),
                "selectors": dict(s.get("select") or {}),
                "requires": list(s.get("requires") or []),
            })
        return out

    def lanes(self):
        """One dict per `kind: lane` session, with a fully defaulted `lane` mapping. `session`
        is the tmux and gb session name, `<project>--<name>`."""
        out = []
        for s in self.sessions:
            if s.get("kind") != "lane":
                continue
            out.append({
                "name": s["name"],
                "session": _lane_session_name(self.project, s["name"]),
                "role": s.get("role", ""),
                "select": dict(s.get("select") or {}),
                "labels": dict(s.get("labels") or {}),
                "requires": list(s.get("requires") or []),
                "needs": list(s.get("needs") or []),
                "lane": dict(s.get("lane") or {}),
            })
        return out

    def job_posts(self):
        """One kwargs dict per job, ready for `dispatch.post` — EXCEPT `ref`, which is the
        declared value (`HEAD`, a branch, or a sha). The caller resolves it to a full sha
        (`git rev-parse`) before submitting, because `dispatch.post` requires one (D-18) and
        resolving it here would be a side effect this pure module must not have."""
        out = []
        for j in self.jobs:
            post = {
                "repo": j.get("repo", "."),
                "ref": j.get("ref", "HEAD"),
                "selectors": dict(j.get("select") or {}),
                "requires": list(j.get("requires") or []),
                "needs": list(j.get("needs") or []),
                "artifact": j["artifact"],
                "timeout_s": j.get("timeout", DEFAULT_TIMEOUT_S),
            }
            if "command" in j:
                post["command"] = list(j["command"])
            else:
                post["prompt"] = j.get("prompt", "")
                if j.get("agent"):
                    post["agent"] = j["agent"]
            out.append(post)
        return out


def default_path(start=None):
    """The first of `DEFAULT_FILENAMES` that exists in `start` (default: cwd), or "" if none."""
    base = start or os.getcwd()
    for name in DEFAULT_FILENAMES:
        candidate = os.path.join(base, name)
        if os.path.isfile(candidate):
            return candidate
    return ""


def load(path):
    """Read and parse a project file. Never raises: a read error is a problem in the result."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        return ProjectFile(problems=["cannot read %s: %s" % (path, exc)], path=path)
    return loads(text, path=path)


def loads(text, path=""):
    """Parse project-file text. Never raises."""
    data, err = _parse_text(text, path)
    if err:
        return ProjectFile(problems=[err], path=path)
    return parse(data, path=path)


def _parse_text(text, path):
    """`(data, error)` via the shared JSON-or-subset-YAML door. Exactly one is truthy."""
    return json_or_yaml.parse(text, path or "<text>")


def parse(data, path=""):
    """Validate a parsed mapping into a `ProjectFile`. Total: collects problems, never raises."""
    problems = []
    if not isinstance(data, dict):
        return ProjectFile(problems=["top level must be a mapping, got %s"
                                     % type(data).__name__], path=path)

    version = data.get("version")
    if version != VERSION:
        problems.append("version must be %d, got %r" % (VERSION, version))

    project = data.get("project", "")
    if not isinstance(project, str) or not PROJECT_RE.match(project):
        problems.append("project must be a slug matching %s, got %r"
                        % (PROJECT_RE.pattern, project))
        project = project if isinstance(project, str) else ""

    for key in sorted(set(data) - _TOP_KEYS):
        problems.append("unknown top-level key %r (allowed: %s)"
                        % (key, ", ".join(sorted(_TOP_KEYS))))

    remote = _remote(data.get("remote"), problems)
    runbook = ""
    if data.get("runbook") is not None:
        runbook = _relpath(data.get("runbook"), "", "runbook", problems)
    roles = _parse_roles(data.get("roles"), problems)
    lifecycle = _parse_lifecycle(data.get("lifecycle"), problems)

    raw = data.get("sessions")
    lane_names = [item.get("name") for item in (raw if isinstance(raw, list) else [])
                  if isinstance(item, dict) and item.get("kind") == "lane"]

    def validate_session(item, where, probs):
        out = _validate_session(item, where, probs)
        _validate_role_and_lane(item, out, where, probs, project=project, roles=roles,
                                has_remote=data.get("remote") is not None,
                                lane_names=lane_names)
        return out

    sessions = _parse_items(raw, "sessions", validate_session, problems)
    jobs = _parse_items(data.get("jobs"), "jobs", _validate_job, problems)

    if not sessions and not jobs and not problems:
        problems.append("nothing to do: declare at least one session or job")

    return ProjectFile(project=project, sessions=sessions, jobs=jobs,
                       problems=problems, path=path, remote=remote, runbook=runbook,
                       roles=roles, lifecycle=lifecycle)


def _parse_items(value, where, validate, problems):
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append("%s must be a list, got %s" % (where, type(value).__name__))
        return []
    out = []
    for i, item in enumerate(value):
        label = "%s[%d]" % (where, i)
        if not isinstance(item, dict):
            problems.append("%s must be a mapping, got %s" % (label, type(item).__name__))
            continue
        parsed = validate(item, label, problems)
        if parsed is not None:
            out.append(parsed)
    return out


def _validate_session(item, where, problems):
    for key in sorted(set(item) - _SESSION_KEYS):
        if key in _AUTHORITY_KEYS and item.get("kind") == "lane":
            problems.append(_authority_problem(where, key))
            continue
        problems.append("%s: unknown key %r (allowed: %s)"
                        % (where, key, ", ".join(sorted(_SESSION_KEYS))))
    name = item.get("name")
    if not isinstance(name, str) or not sessions_mod.NAME_RE.match(name):
        problems.append("%s: name must be a slug matching %s, got %r"
                        % (where, sessions_mod.NAME_RE.pattern, name))
    kind = item.get("kind", "pinned")
    if kind not in SESSION_KINDS:
        problems.append("%s: kind must be one of %s, got %r"
                        % (where, list(SESSION_KINDS), kind))
    out = {"name": name if isinstance(name, str) else "", "kind": kind}
    out["select"] = _map(item.get("select"), where, "select", problems)
    out["labels"] = _map(item.get("labels"), where, "labels", problems)
    out["requires"] = _str_list(item.get("requires"), where, "requires", problems)
    out["needs"] = _str_list(item.get("needs"), where, "needs", problems)
    if "cwd" in item:
        out["cwd"] = _str(item.get("cwd"), where, "cwd", problems)
    if "command" in item:
        out["command"] = _argv(item.get("command"), where, problems)
    return out


def _lane_session_name(project, name):
    return "%s--%s" % (project, name)


def _validate_role_and_lane(item, out, where, problems, project, roles, has_remote,
                            lane_names):
    """The `role` / `lane` half of a session entry. Writes into `out` (the normalised dict)."""
    is_lane = out["kind"] == "lane"
    role = item.get("role")
    if role is not None:
        if isinstance(role, str) and role in roles:
            out["role"] = role
        else:
            problems.append("%s: role must name a declared role, got %r" % (where, role))
    elif is_lane:
        problems.append("%s: kind lane needs a role (the name of a declared role)" % where)
    if not is_lane:
        if "lane" in item:
            problems.append("%s: lane is only allowed on a kind lane session" % where)
        return

    if not has_remote:
        problems.append("%s: kind lane needs a top-level remote" % where)
    for key in ("command", "cwd"):
        if key in item:
            problems.append("%s: a lane's command and cwd are derived, remove %r" % (where, key))
            out.pop(key, None)

    name = out["name"]
    session = _lane_session_name(project, name)
    if len(session) > MAX_LANE_SESSION_LEN or "--" in name:
        message = ("%s: lane session name %s must be at most %d characters"
                   % (where, session, MAX_LANE_SESSION_LEN))
        if "--" in name:
            message += " (and a lane name may not contain '--')"
        problems.append(message)
    out["lane"] = _parse_lane(item.get("lane"), where, name, lane_names, problems)


def _parse_lane(value, where, name, lane_names, problems):
    out = {"push": "none", "template": "", "ref": "HEAD", "worktree_owner": "self", "ttl": "",
           "idle_reap": "", "on_merged": "keep", "isolation": "none"}
    if value is None:
        return out
    if not isinstance(value, dict):
        problems.append("%s: lane must be a mapping, got %s" % (where, type(value).__name__))
        return out
    inner = "%s.lane" % where
    _refuse_keys(value, _LANE_KEYS, inner, problems)

    out["push"] = _choice(value, "push", ("none", "branch"), "none", inner, problems)
    out["on_merged"] = _choice(value, "on_merged", ("reap", "keep"), "keep", inner, problems)
    out["isolation"] = _choice(value, "isolation", ("none", "uid", "docker"), "none", inner,
                               problems)

    if "template" in value:
        out["template"] = _matching(value["template"], _SLUG_RE, inner, "template", "", problems)
        if out["push"] != "branch":
            problems.append("%s: template is only allowed with push branch" % where)
    elif out["push"] == "branch":
        problems.append("%s: push branch needs a template" % where)
    if out["push"] == "branch" and out["isolation"] == "none":
        problems.append("%s: push branch needs isolation uid or docker" % where)

    ref = value.get("ref", "HEAD")
    if not isinstance(ref, str) or not ref.strip():
        problems.append("%s: ref must be a non-empty string, got %r" % (inner, ref))
    else:
        out["ref"] = ref.strip()

    owner = value.get("worktree_owner", "self")
    if owner == "self" or (isinstance(owner, str) and owner != name and owner in lane_names):
        out["worktree_owner"] = owner
    else:
        problems.append("%s: worktree_owner must be self or the name of another lane session "
                        "in this file, got %r" % (inner, owner))

    for key in ("ttl", "idle_reap"):
        if key in value:
            out[key] = _matching(value[key], _DURATION_RE, inner, key, "", problems)
    return out


def _has_credentials(remote):
    """True for userinfo in an http(s) URL, or a password in an ssh one.

    Copied in projectfile.py, rehydrate.py and projectops.py; the three copies must agree.
    """
    found = re.search(r"(?i)(https?|ssh)://([^/]*)@", remote)
    return bool(found) and (found.group(1).lower() != "ssh" or ":" in found.group(2))


def _remote(value, problems):
    if value is None:
        return ""
    # Before the pattern check, whose problem quotes the value.
    if _has_credentials(str(value)):
        problems.append("remote must not carry credentials (user:password@ or token@ in the URL)")
        return ""
    text = value if isinstance(value, str) else repr(value)
    # A non-string's repr escapes control characters, so there a backslash counts too.
    if _UNQUOTABLE_RE.search(text) or (not isinstance(value, str) and "\\" in text):
        problems.append("remote must be a plain git URL without a query, fragment or control characters")
        return ""
    if not isinstance(value, str) or len(value) > MAX_REMOTE_LEN \
            or any(c.isspace() for c in value) or not _REMOTE_RE.fullmatch(value):
        problems.append("remote must be a git URL (git@host:path, ssh:// or https://), got %r"
                        % (value,))
        return ""
    return value


def _relpath(value, where, key, problems):
    """A path that stays inside the repo: relative, no drive letter, `..` or backslash."""
    if not isinstance(value, str) or not value or len(value) > MAX_RELPATH_LEN \
            or value.startswith("/") or re.match(r"[A-Za-z]:", value) \
            or "\\" in value or "\0" in value or ".." in value.split("/"):
        prefix = "%s: " % where if where else ""
        problems.append("%s%s must be a relative path inside the repo, got %r"
                        % (prefix, key, value))
        return ""
    return value


def _parse_roles(value, problems):
    """`{name: defaulted role dict}`. A role with problems is still declared, so a session that
    names it is not also reported as naming an unknown role."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.append("roles must be a mapping, got %s" % type(value).__name__)
        return {}
    out = {}
    for name, item in value.items():
        if not isinstance(name, str) or not sessions_mod.NAME_RE.fullmatch(name):
            problems.append("roles: name must be a slug matching %s, got %r"
                            % (sessions_mod.NAME_RE.pattern, name))
            continue
        where = "roles.%s" % name
        role = {"instructions": "", "harness": "claude", "model": "", "worker_class": "agent",
                "priority": "internal"}
        out[name] = role
        if not isinstance(item, dict):
            problems.append("%s must be a mapping, got %s" % (where, type(item).__name__))
            continue
        _refuse_keys(item, _ROLE_KEYS, where, problems)
        if "instructions" in item:
            role["instructions"] = _relpath(item["instructions"], where, "instructions",
                                            problems)
        else:
            problems.append("%s: instructions is required" % where)
        role["harness"] = _choice(item, "harness", ("claude", "codex"), "claude", where,
                                  problems)
        role["priority"] = _choice(item, "priority", ("commercial", "internal"), "internal",
                                   where, problems)
        if "model" in item:
            role["model"] = _matching(item["model"], _MODEL_RE, where, "model", "", problems)
        if "worker_class" in item:
            role["worker_class"] = _matching(item["worker_class"], _SLUG_RE, where,
                                             "worker_class", "agent", problems)
    return out


def _parse_lifecycle(value, problems):
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.append("lifecycle must be a mapping, got %s" % type(value).__name__)
        return {}
    for key in sorted(set(value) - {"states"}, key=str):
        problems.append("lifecycle: unknown key %r (allowed: states)" % (key,))
    states = value.get("states")
    if not isinstance(states, dict):
        problems.append("lifecycle: states is required and must be a mapping, got %s"
                        % type(states).__name__)
        return {}
    out = {}
    for name, row in states.items():
        if name in _BUILTIN_STATES:
            problems.append("lifecycle.states: %r is built in" % name)
            continue
        if not isinstance(name, str) or not _SLUG_RE.fullmatch(name):
            problems.append("lifecycle.states: name must be a slug matching ^%s$, got %r"
                            % (_SLUG_RE.pattern, name))
            continue
        where = "lifecycle.states.%s" % name
        if not isinstance(row, dict):
            problems.append("%s must be a mapping, got %s" % (where, type(row).__name__))
            continue
        for key in sorted(set(row) - set(_STATE_KEYS), key=str):
            problems.append("%s: unknown key %r (allowed: %s)"
                            % (where, key, ", ".join(_STATE_KEYS)))
        for key in _STATE_KEYS:
            if not isinstance(row.get(key), bool):
                problems.append("%s: %s is required and must be true or false, got %r"
                                % (where, key, row.get(key)))
        if all(isinstance(row.get(k), bool) for k in _STATE_KEYS):
            out[name] = {k: row[k] for k in _STATE_KEYS}
    return {"states": out}


def _validate_job(item, where, problems):
    for key in sorted(set(item) - _JOB_KEYS):
        problems.append("%s: unknown key %r (allowed: %s)"
                        % (where, key, ", ".join(sorted(_JOB_KEYS))))
    out = {}
    if "name" in item:
        out["name"] = _str(item.get("name"), where, "name", problems)
    out["repo"] = _str(item.get("repo", "."), where, "repo", problems)
    ref = item.get("ref", "HEAD")
    if not isinstance(ref, str) or not ref.strip():
        problems.append("%s: ref must be a non-empty string (a sha, a branch, or HEAD), got %r"
                        % (where, ref))
        ref = "HEAD"
    out["ref"] = ref.strip()
    artifact = item.get("artifact")
    if not isinstance(artifact, str) or not artifact.strip():
        problems.append("%s: artifact is required — the relative path the job must produce"
                        % where)
    else:
        out["artifact"] = artifact.strip()
    timeout = item.get("timeout", DEFAULT_TIMEOUT_S)
    if not isinstance(timeout, int) or isinstance(timeout, bool) \
            or not (1 <= timeout <= MAX_TIMEOUT_S):
        problems.append("%s: timeout must be an int 1..%d seconds, got %r"
                        % (where, MAX_TIMEOUT_S, timeout))
        timeout = DEFAULT_TIMEOUT_S
    out["timeout"] = timeout
    out["select"] = _map(item.get("select"), where, "select", problems)
    out["labels"] = _map(item.get("labels"), where, "labels", problems)
    out["requires"] = _str_list(item.get("requires"), where, "requires", problems)
    out["needs"] = _str_list(item.get("needs"), where, "needs", problems)
    has_command = "command" in item
    has_prompt = "prompt" in item
    if has_command and has_prompt:
        problems.append("%s: give exactly one of command / prompt, not both" % where)
    elif has_command:
        out["command"] = _argv(item.get("command"), where, problems)
    elif has_prompt:
        out["prompt"] = _str(item.get("prompt"), where, "prompt", problems)
    else:
        problems.append("%s: give one of command (an argv list) or prompt (a string)" % where)
    if "agent" in item:
        agent = _str(item.get("agent"), where, "agent", problems)
        if agent and has_command:
            problems.append("%s: agent (%r) belongs on a prompt job, not a command job — a "
                            "command already names its own argv" % (where, agent))
        elif agent:
            out["agent"] = agent
    return out


# ----- small typed validators (each records a problem and returns a safe default) -----

def _authority_problem(where, key):
    return ("%s: %r is authority and comes from a grant or the operator's policy, not the "
            "project file" % (where, key))


def _refuse_keys(value, allowed, where, problems):
    for key in sorted(set(value) - allowed, key=str):
        if key in _AUTHORITY_KEYS:
            problems.append(_authority_problem(where, key))
        else:
            problems.append("%s: unknown key %r (allowed: %s)"
                            % (where, key, ", ".join(sorted(allowed))))


def _choice(mapping, key, allowed, default, where, problems):
    value = mapping.get(key, default)
    if value not in allowed:
        problems.append("%s: %s must be one of %s, got %r" % (where, key, list(allowed), value))
        return default
    return value


def _matching(value, pattern, where, key, default, problems):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        problems.append("%s: %s must match ^%s$, got %r" % (where, key, pattern.pattern, value))
        return default
    return value

def _str(value, where, key, problems):
    if not isinstance(value, str):
        problems.append("%s: %s must be a string, got %s" % (where, key, type(value).__name__))
        return ""
    return value


def _map(value, where, key, problems):
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.append("%s: %s must be a mapping of string to string, got %s"
                        % (where, key, type(value).__name__))
        return {}
    out = {}
    for k, v in value.items():
        if not isinstance(k, str) or not isinstance(v, (str, int, float)) \
                or isinstance(v, bool):
            problems.append("%s: %s entries must be string: scalar, got %r: %r"
                            % (where, key, k, v))
            continue
        out[k] = str(v)
    return out


def _str_list(value, where, key, problems):
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append("%s: %s must be a list of strings, got %s"
                        % (where, key, type(value).__name__))
        return []
    out = []
    for v in value:
        if not isinstance(v, str) or not v.strip():
            problems.append("%s: every %s entry must be a non-empty string, got %r"
                            % (where, key, v))
            continue
        out.append(v)
    return out


def _argv(value, where, problems):
    """A command is an ARGV LIST, never a shell string (CONTRACT §16.16 for sessions, and the
    same rule for command jobs — no shell is interposed, so a string would be a single argv[0]
    with spaces in it, not a command line)."""
    if isinstance(value, str):
        problems.append("%s: command must be an argv LIST (e.g. [\"npm\", \"test\"]), not a "
                        "shell string %r — no shell is interposed" % (where, value))
        return []
    if not isinstance(value, list) or not value \
            or not all(isinstance(a, str) for a in value):
        problems.append("%s: command must be a non-empty list of strings, got %r"
                        % (where, value))
        return []
    return list(value)
