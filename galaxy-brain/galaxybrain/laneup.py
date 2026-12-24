"""`gb lane up` for `push: none` lanes (LN-05): open a copy on a node and start the lane's session.

A lane session is a gb session (design decision 2). `up` composes two signed requests that already
exist, a project open (`projectops.request_open`) and a session request
(`dispatch.request_session`), and records the lane's progress as `lane-*` events.

    plan(project, name, node, task, deps)  ->  a plan, or a refusal; appends nothing
    run(plan, deps)                        ->  a result; appends `lane-requested` then `lane-up`,
                                               or `lane-up-failed` with a step and a closed rule

Every side effect goes through `deps` (see `default_deps`), so the tests run the whole of `up`
with fakes and no runner.

REFUSALS (`plan`, nothing appended; the CLI exits 2): `REFUSALS`. A role `model` that does not
start with an ASCII letter or digit is `pinned-file`: no harness may read a model as a flag.

STEPS (`run`; a failure appends `lane-up-failed` and the CLI exits 1):

1. `policy`: `lanepolicy.choose`; the rule is its reason. The worker class's `isolation` must equal
   the lane's (rule `isolation-mismatch`).
2. `lane-requested` is appended (`spec_sha8` from the pinned file's sha256; `clearance_id` "").
3. `open` (only when `worktree_owner` is `self`): a signed open request, then a wait on its
   `req_id` for `project-opened` / `project-open-refused`. The answer must come from the chosen node
   (its `origin` when mirrored, its `source` when local) and name the lane's own copy, else rule
   `bad-answer`. A team lane (`worktree_owner` names its lead) sends no open: it runs on the
   owner's node, in the owner's recorded `path`, and its `sha` is the owner's.
4. `repo-config`: every name in the answer's `repo_config` must be in the registration's
   `repo_config_ack`, else rule `unacknowledged`. Skipped for a team lane (no answer to read; the
   owner's own `up` ran it).
5. `session`: a session request for `<project>--<name>` on the node, then a wait for its
   `session-started` or a final `session-refused`. See "MATCHING THE SESSION" below.
6. `lane-up` is appended.

ROLLBACK. When the open step of this run answered `project-opened` with `created: true`, a failure
at `repo-config` or `session` sends `request_evict` for that copy and waits for the answer by its
`req_id`. Evict has its own safety checks and no force path, so a copy that is dirty, holds commits
or has a live session stays where it is; the result says so. A copy this run did not create (the
open found it already there) is never evicted by a rollback: it holds someone's earlier work.

MATCHING THE SESSION. `session-requested` has no `req_id` and `sessions.create` writes
`session-started` with a fixed payload, so neither answer can echo one without changing gb's
session path. The wait therefore matches `session-started` on the session name, the node
(`sess.runner`, and `origin` when mirrored) and the request's `spec_sha256`, and reads only the bus
past the offset taken just before the request was appended, so an answer to an earlier request is
never taken for this one. A `session-refused` (which carries no spec hash) is matched on name and
node past the same offset, and only when `events.is_final_session_refusal` says it is final.

WHAT REACHES THE BUS. Ids, slugs, numbers, hashes and closed codes. A runner's own refusal rule and
`git` detail never ride a `lane-*` line: the CLI prints the runner's rule on stderr only.

The folder-trust dialog is not cleared here: a new directory raises it and the session reads
`dialog` until it is accepted (EPIC-lanes, Revision 2). `--resume` is not built.
"""
from __future__ import annotations

import re
import time

from . import bus, events, lanepolicy, lanes, projectfile, projects, projectops

#: Refusal codes of `plan`. `pinned-file` (the pinned copy has problems, including a sha that
#: no longer matches the registration, or a role model that starts with punctuation) and `owner-node` (`--node` names a node other than the
#: owner lane's) are added to the spec's list.
REFUSALS = ("unknown-project", "unknown-lane", "pinned-file", "project-state", "already",
            "not-built", "owner-not-running", "owner-node", "bad-task")

#: Closed rule sets of `lane-up-failed`, per step.
POLICY_RULES = ("no-policy", "no-class", "no-node-matches") + lanepolicy.EXCLUSIONS + (
    "isolation-mismatch",)
OPEN_RULES = ("no-answer", "refused", "bad-answer", "unknown-node", "unsigned", "bad-request",
              "not-recorded")
REPO_CONFIG_RULES = ("unacknowledged",)
SESSION_RULES = ("no-answer", "refused", "unassigned", "not-recorded", "bad-request")
RULES = {"policy": POLICY_RULES, "open": OPEN_RULES, "repo-config": REPO_CONFIG_RULES,
         "session": SESSION_RULES}

DEFAULT_WAIT_S = 180
NOTE = ('note: a new directory raises the harness\'s folder-trust dialog; the session will read '
        '"dialog" until it is accepted')

_RULE_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}$")
_MODEL_START_RE = re.compile(r"[A-Za-z0-9]")


def branch_for(name):
    return "lane/%s/work" % name


def prompt_for(project, name, instructions, runbook="", task=""):
    """The session's first prompt: one fixed sentence of pointers (design decision 9)."""
    text = "You are lane %s of project %s. Read %s" % (name, project, instructions)
    if runbook:
        text += ", then %s" % runbook
    if task:
        text += ", then %s" % task
    return text + (". Work on branch %s. This lane does not push; hand work back as the runbook "
                   "says." % branch_for(name))


def harness_argv(harness, model, permission_mode, prompt):
    # One argument, so a model is never parsed as an option of its own.
    model_args = ["--model=%s" % model] if model else []
    if harness == "codex":
        return ["codex"] + model_args + [prompt]
    return (["claude"] + model_args
            + ["--permission-mode", permission_mode] + [prompt])


def task_problem(task):
    """"" when `task` is a safe relative path (the rule `runbook` follows), else a problem."""
    problems = []
    projectfile._relpath(task, "", "task", problems)
    return problems[0] if problems else ""


# ----- the default side effects -----------------------------------------------------------------

def _read_health(inventory):
    """`{node: runner-health payload + ts}` from each node's newest health line."""
    from . import dispatch
    out = {}
    for fingerprint, entry in sorted((inventory or {}).items()):
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        ev = dispatch.last_runner_health(entry["name"], fingerprint=fingerprint, whole=True)
        if isinstance(ev, dict) and isinstance(ev.get("fab"), dict):
            out[entry["name"]] = dict(ev["fab"], ts=ev.get("ts"))
    return out


def _request_session(**kwargs):
    from . import dispatch
    return dispatch.request_session(**kwargs)


def _append(ev):
    if not bus.append(ev):
        raise OSError("could not append %s to the bus" % ev.get("state"))


def _from_node(ev, node):
    """True when an answer was written by `node`: by `origin` when it was mirrored here, else by
    the runner its `source` names."""
    if "origin" in ev or "origin_offset" in ev:
        return ev.get("origin") == node
    return ev.get("source") == events.runner_subject(node)


def session_answer(ev, session, node, spec_sha256):
    """`"started"`, `"refused"` or None: whether `ev` answers this session request."""
    if not isinstance(ev, dict):
        return None
    state = ev.get("state")
    sess = ev.get("sess")
    if state not in ("session-started", "session-refused") or not isinstance(sess, dict):
        return None
    if sess.get("name") != session or sess.get("runner") != node:
        return None
    if ("origin" in ev or "origin_offset" in ev) and ev.get("origin") != node:
        return None
    if state == "session-started":
        return "started" if spec_sha256 and sess.get("spec_sha256") == spec_sha256 else None
    return "refused" if events.is_final_session_refusal(ev) else None


def wait_session(session, node, spec_sha256, mark, timeout_s, poll_s=2.0, sleep=time.sleep,
                 read=None, now=time.time):
    """The first answer to this session request on the bus past `mark`, or None at the timeout.
    The bus is read at least once."""
    read = bus.read_from if read is None else read
    offset = mark
    deadline = now() + timeout_s
    while True:
        text, offset = read(offset)
        for _raw, ev in bus.iter_events(text):
            if session_answer(ev, session, node, spec_sha256):
                return ev
        left = deadline - now()
        if left <= 0:
            return None
        sleep(min(poll_s, left))


def default_deps():
    from . import buswait, labels
    return {
        "get_project": projects.get,
        "read_states": projects.read_states,
        "read_lanes": lambda: lanes.read(),
        "load_policy": lanepolicy.load,
        "read_inventory": labels.read_inventory,
        "read_health": _read_health,
        "request_open": projectops.request_open,
        "request_session": _request_session,
        "request_evict": projectops.request_evict,
        "wait_for": buswait.wait_for,
        "wait_session": wait_session,
        "bus_mark": bus.size,
        "append": _append,
        "now": lambda: int(time.time()),
        "new_req_id": projectops.new_req_id,
    }


def _deps(deps):
    merged = default_deps()
    merged.update(deps or {})
    return merged


# ----- plan -------------------------------------------------------------------------------------

def _refusal(code, detail=""):
    return {"refused": code, "detail": detail}


def plan(project, name, node, task, deps, by="conductor"):
    """A plan dict, or `{"refused": code, "detail": text}`. Reads only; appends nothing."""
    deps = _deps(deps)
    found = deps["get_project"](project)
    if found is None:
        return _refusal("unknown-project", "no registered project %s" % project)
    record, pf = found
    if not pf.ok:
        return _refusal("pinned-file", "the pinned project file has problems; re-register it")
    decl = next((entry for entry in pf.lanes() if entry["name"] == name), None)
    if decl is None:
        return _refusal("unknown-lane", "%s declares no lane session %s" % (project, name))

    state_name = deps["read_states"]().get(project, {}).get("state", projects.DEFAULT_STATE_NAME)
    try:
        places = projects.effects(state_name, pf)["places"]
    except projects.ProjectRefused:
        places = False
    if not places:
        return _refusal("project-state", "project %s is %s, which places nothing"
                        % (project, state_name))

    lane = lanes.lane_id(project, name)
    folded = deps["read_lanes"]()
    current = folded.get(lane)
    if current is not None and current["state"] in lanes.LIVE_STATES:
        return _refusal("already", "%s is %s" % (lane, current["state"]))

    spec = decl["lane"]
    if spec["push"] != "none" or spec["isolation"] != "none":
        return _refusal("not-built", "push %s, isolation %s: key-bearing and isolated lanes are "
                        "LN-12, not built" % (spec["push"], spec["isolation"]))

    owner = None
    if spec["worktree_owner"] != "self":
        owner = folded.get(lanes.lane_id(project, spec["worktree_owner"]))
        if owner is None or owner["state"] != "running" or not owner.get("path") \
                or not owner.get("node"):
            return _refusal("owner-not-running", "owner lane %s/%s is not running"
                            % (project, spec["worktree_owner"]))
        if node and node != owner["node"]:
            return _refusal("owner-node", "a team lane runs on its owner's node, %s"
                            % owner["node"])

    if task:
        problem = task_problem(task)
        if problem:
            return _refusal("bad-task", problem)

    role = pf.roles[decl["role"]]
    if role["model"] and not _MODEL_START_RE.match(role["model"]):
        return _refusal("pinned-file", "role %s: model must start with an ASCII letter or digit"
                        % decl["role"])
    return {
        "project": project, "name": name, "lane": lane,
        "session": lanes.session_name(project, name),
        "node": owner["node"] if owner else (node or None),
        "task": task or "", "by": by,
        "role_name": decl["role"], "role": dict(role), "decl": spec,
        "owner": ({"lane": owner["lane"], "node": owner["node"], "path": owner["path"],
                   "sha": owner.get("sha") or ""} if owner else None),
        "remote": record.get("remote") or pf.remote,
        "spec_sha8": record["file_sha256"][:8],
        "repo_config_ack": list(record.get("repo_config_ack") or []),
        "runbook": pf.runbook,
        "live_counts": lanes.counts_by_node(folded),
    }


# ----- run --------------------------------------------------------------------------------------

def _work_path_ok(path, project, name):
    if not isinstance(path, str) or not path:
        return False
    norm = path.replace("\\", "/").rstrip("/")
    if not (norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm)):
        return False
    return norm.endswith("/projects-work/%s/%s" % (project, name)) and "/../" not in norm + "/"


def _evict_rollback(p, node, deps, wait_s):
    """Evict the copy this run created; a closed code saying how it went."""
    try:
        ev = deps["request_evict"](p["project"], p["name"], node)
    except projectops.ProjectOpsError as exc:
        return "not-requested:%s" % exc.code
    answer = deps["wait_for"](("project-evicted", "project-evict-refused"),
                              ev["proj"]["req_id"], wait_s)
    if answer is None:
        return "no-answer"
    if answer.get("state") == "project-evicted":
        return "evicted"
    rule = (answer.get("proj") or {}).get("rule")
    return "refused:%s" % (rule if isinstance(rule, str) and _RULE_RE.match(rule) else "refused")


def run(p, deps, dry_run=False, wait_s=DEFAULT_WAIT_S):
    """Carry out a plan. Returns a result dict: `exit` (0 up, 1 a step failed), `lane`, `node`,
    `step`, `rule`, `detail`, `session`, `path`, `sha`, `argv`, `ttl_until`, `rollback`,
    `appended` (the states appended, in order) and, with `dry_run`, `dry_run`."""
    deps = _deps(deps)
    result = {"exit": 0, "lane": p["lane"], "node": p["node"] or "", "step": "", "rule": "",
              "detail": "", "session": p["session"], "path": "", "sha": "", "argv": [],
              "ttl_until": 0, "rollback": "", "appended": [], "dry_run": bool(dry_run)}
    req_id = deps["new_req_id"]()
    result["req_id"] = req_id

    def append(ev):
        deps["append"](ev)
        result["appended"].append(ev["state"])

    def fail(step, rule, detail=""):
        if rule not in RULES[step]:
            raise ValueError("not a closed %s rule: %r" % (step, rule))
        result.update(exit=1, step=step, rule=rule, detail=detail)
        if not dry_run:
            append(lanes.up_failed_event(p["lane"], node=result["node"], step=step, rule=rule,
                                         req_id=req_id))
        return result

    # 1. policy
    now = deps["now"]()
    policy, _problems = deps["load_policy"]()
    inventory = deps["read_inventory"]()
    health = deps["read_health"](inventory)
    node, why = lanepolicy.choose(p["decl"], p["role"], policy, inventory, health,
                                  p["live_counts"], now, node=p["node"])
    if node is None:
        return fail("policy", why["reason"])
    result["node"] = node
    cls = policy["classes"][p["role"]["worker_class"]]
    if cls["isolation"] != p["decl"]["isolation"]:
        return fail("policy", "isolation-mismatch")
    ttl_s, idle_reap_s = lanepolicy.effective_ttl(p["decl"], policy)
    result["ttl_until"] = now + ttl_s
    role = p["role"]
    prompt = prompt_for(p["project"], p["name"], role["instructions"], p["runbook"], p["task"])
    result["argv"] = harness_argv(role["harness"], role["model"], cls["permission_mode"], prompt)
    if p["owner"]:
        result["path"] = p["owner"]["path"]
        result["sha"] = p["owner"]["sha"]
    if dry_run:
        return result

    # 2. lane-requested
    append(lanes.requested_event(
        p["lane"], node=node, role=p["role_name"], push=p["decl"]["push"],
        isolation=p["decl"]["isolation"], template=p["decl"]["template"],
        spec_sha8=p["spec_sha8"], ttl_until=result["ttl_until"], idle_reap_s=idle_reap_s,
        on_merged=p["decl"]["on_merged"], worktree_owner=p["decl"]["worktree_owner"],
        by=p["by"], req_id=req_id, clearance_id=""))

    created = False

    def rollback():
        if created:
            result["rollback"] = _evict_rollback(p, node, deps, wait_s)

    # 3. open
    if not p["owner"]:
        try:
            ev = deps["request_open"](p["project"], p["name"], p["remote"], p["decl"]["ref"],
                                      branch_for(p["name"]), node)
        except projectops.ProjectOpsError as exc:
            rule = exc.code if exc.code in OPEN_RULES else "refused"
            return fail("open", rule)
        answer = deps["wait_for"](("project-opened", "project-open-refused"),
                                  ev["proj"]["req_id"], wait_s)
        if answer is None:
            return fail("open", "no-answer")
        proj = answer.get("proj") if isinstance(answer.get("proj"), dict) else {}
        if not _from_node(answer, node):
            return fail("open", "bad-answer", "the answer did not come from %s" % node)
        if answer.get("state") == "project-open-refused":
            rule = proj.get("rule")
            return fail("open", "refused", "runner rule: %s" % (
                rule if isinstance(rule, str) and _RULE_RE.match(rule) else "?"))
        if not _work_path_ok(proj.get("path"), p["project"], p["name"]):
            return fail("open", "bad-answer", "the answer names another directory")
        created = proj.get("created") is True
        result["path"] = proj["path"]
        sha = proj.get("sha")
        result["sha"] = sha if isinstance(sha, str) else ""

        # 4. repo-config
        present = proj.get("repo_config")
        if not isinstance(present, list):
            present = list(projectops.REPO_CONFIG_NAMES)          # unreadable: fail closed
        unacked = sorted(set(n for n in present if n not in p["repo_config_ack"]))
        if unacked:
            fail("repo-config", "unacknowledged", "not acknowledged at registration: %s"
                 % ", ".join(n for n in unacked if n in projectops.REPO_CONFIG_NAMES))
            rollback()
            return result

    # 5. session
    from . import dispatch
    mark = deps["bus_mark"]()
    try:
        placed = deps["request_session"](
            name=p["session"], kind="pinned", command=result["argv"], cwd=result["path"],
            labels={"project": p["project"], "lane": "1", "role": p["role_name"]},
            selectors={"node": node}, harness=role["harness"])
    except dispatch.DispatchRefused:              # a malformed request; nothing was appended
        fail("session", "bad-request")
        rollback()
        return result
    if placed.get("outcome") != "requested" or placed.get("runner") != node:
        fail("session", "unassigned" if placed.get("outcome") == "unassigned"
             or placed.get("runner") != node else "not-recorded")
        rollback()
        return result
    answer = deps["wait_session"](p["session"], node, placed.get("spec_sha256") or "", mark,
                                  wait_s)
    if answer is None or answer.get("state") != "session-started":
        fail("session", "no-answer" if answer is None else "refused")
        rollback()
        return result

    # 6. lane-up
    append(lanes.up_event(p["lane"], node=node, session=p["session"], path=result["path"],
                          sha=result["sha"], req_id=req_id))
    return result


def path_rule(p):
    """How the session's directory is decided, for `--dry-run`."""
    if p["owner"]:
        return "the owner lane %s's copy: %s" % (p["owner"]["lane"], p["owner"]["path"])
    return "<node state>/projects-work/%s/%s, opened at %s on branch %s" % (
        p["project"], p["name"], p["decl"]["ref"], branch_for(p["name"]))
