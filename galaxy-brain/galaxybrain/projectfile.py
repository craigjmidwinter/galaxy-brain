"""The project file: a repo-native declaration of what a project puts on the fabric.

`.fabric.yml` (or `.fabric.json`) DESCRIBES a project's fabric surface — its long-lived
`sessions` and its `jobs` — as declarations over primitives that ALREADY EXIST (`gb session
request` and `gb post`). It provisions nothing, owns no resources, and grants no authority:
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

from . import json_or_yaml
from . import sessions as sessions_mod

VERSION = 1
#: A project name is the same safe slug a session name is (letters/digits/-/_), because it is
#: used to namespace session names on the bus and to tag the project's jobs.
PROJECT_RE = sessions_mod.NAME_RE
SESSION_KINDS = ("pinned", "job")
DEFAULT_TIMEOUT_S = 3600
MAX_TIMEOUT_S = 86400
#: Searched in order when no explicit file is given.
DEFAULT_FILENAMES = (".fabric.yml", ".fabric.yaml", ".fabric.json")

_TOP_KEYS = {"version", "project", "sessions", "jobs"}
_SESSION_KEYS = {"name", "kind", "select", "labels", "requires", "needs", "cwd", "command"}
_JOB_KEYS = {"name", "repo", "ref", "select", "labels", "requires", "needs", "artifact",
             "timeout", "command", "prompt", "agent"}


class ProjectFile(object):
    """A parsed, validated project file. `ok` is True only when `problems` is empty.

    `sessions` and `jobs` hold the validated declarations (normalised dicts); the two mapping
    methods turn them into the exact kwargs the dispatch layer expects.
    """

    def __init__(self, project="", sessions=None, jobs=None, problems=None, path=""):
        self.project = project
        self.sessions = list(sessions or [])
        self.jobs = list(jobs or [])
        self.problems = list(problems or [])
        self.path = path

    @property
    def ok(self):
        return not self.problems

    def session_requests(self):
        """One kwargs dict per session, ready to splat into `dispatch.request_session`."""
        out = []
        for s in self.sessions:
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

    sessions = _parse_items(data.get("sessions"), "sessions", _validate_session, problems)
    jobs = _parse_items(data.get("jobs"), "jobs", _validate_job, problems)

    if not sessions and not jobs and not problems:
        problems.append("nothing to do: declare at least one session or job")

    return ProjectFile(project=project, sessions=sessions, jobs=jobs,
                       problems=problems, path=path)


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
