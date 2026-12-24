"""Main protection (S2): the rulesets a template repository needs, and a verifier.

Pure data and one pure function: nothing here reaches the forge or applies anything.

WHAT THE RULESETS DO NOT DO. There is no per-lane scoping inside `lane/**`: lane A's key can push
`lane/B/*` in the same repository (it cannot force-push or delete there). The mitigations are one
key per lane and the orphan audit. Rulesets on a private repository need a GitHub plan that
enforces them, and `ruleset-check` cannot detect a plan that silently does not enforce, so the live
drill (a deploy-key push to `main` rejected, one to `lane/x/y` accepted) is part of KA-A4.
`galaxy-brain-private` carries self-hosted runners today, so it is not a valid template repository
while they are registered; the verifier says so with `self-hosted-runner-present`.

THE PUSH RULESET. A `target: "push"` ruleset applies to every push to the repository and takes no
`ref_name` condition, so `gb-lane-workflows` has no `conditions` and `verify` does not look for
any on it.

It blocks new or changed `.github/**` files only. It does not stop a lane key from pushing code to
`lane/**` that an EXISTING workflow (triggered on push or pull_request for `lane/**`) then runs with
the repository's secrets and token; `verify` does not read workflow files. Unverified: with an empty
bypass list it likely freezes `.github/**` for humans too (a change then needs the operator to
disable the ruleset temporarily). See docs/KEYS.md.

INPUTS. `rulesets` is a list of full ruleset details, as `GET /repos/{r}/rulesets/{id}` returns
them (the list endpoint alone has no rules). It must have been read with a login that can see
`bypass_actors`. `actions` is one object in GitHub's own field names:

    {"enabled": bool,                              GET /repos/{r}/actions/permissions
     "default_workflow_permissions": "read"|"write",   GET .../actions/permissions/workflow
     "can_approve_pull_request_reviews": bool,         (the same answer)
     "self_hosted_runners": int}                   total_count of GET /repos/{r}/actions/runners

The last three are required. `enabled` may be absent, which counts as enabled. The runner count is
the repository's own; runners registered on an organization are not in it.

PROBLEMS. `verify` returns `<phrase>: <ruleset name>` for each of
    ruleset missing
    ruleset not active
    wrong target on ruleset
    bypass actor on ruleset                (a `gb-lane-*` ruleset)
    deploy key bypass on ruleset           (any ruleset in the repository)
    bypass actors not readable on ruleset  (any ruleset)
    rule missing (<rule type>) on ruleset
    wrong include list on ruleset
    wrong exclude list on ruleset
    wrong restricted paths on ruleset
the fixed phrase `unreadable ruleset entry` for an entry that is not an object, and, when
`actions` is given, the codes `actions-write-token`, `actions-can-approve-prs` and
`self-hosted-runner-present`.

An empty answer with `actions=None` is not a pass: S2 is never passed on rulesets alone.
"""
from __future__ import annotations

PREFIX = "gb-lane-"
WORKFLOWS = "gb-lane-workflows"
WORKFLOW_PATHS = (".github/**",)

MISSING = "ruleset missing"
NOT_ACTIVE = "ruleset not active"
WRONG_TARGET = "wrong target on ruleset"
BYPASS = "bypass actor on ruleset"
DEPLOY_KEY_BYPASS = "deploy key bypass on ruleset"
BYPASS_UNREADABLE = "bypass actors not readable on ruleset"
RULE_MISSING = "rule missing (%s) on ruleset"
WRONG_INCLUDE = "wrong include list on ruleset"
WRONG_EXCLUDE = "wrong exclude list on ruleset"
WRONG_PATHS = "wrong restricted paths on ruleset"
UNREADABLE = "unreadable ruleset entry"

ACTIONS_WRITE_TOKEN = "actions-write-token"
ACTIONS_CAN_APPROVE = "actions-can-approve-prs"
RUNNER_PRESENT = "self-hosted-runner-present"


def _ruleset(name, target, rules, include=None, exclude=()):
    doc = {"name": name, "target": target, "enforcement": "active", "bypass_actors": [],
           "rules": rules}
    if include is not None:
        doc["conditions"] = {"ref_name": {"include": list(include), "exclude": list(exclude)}}
    return doc


def _rules(*types):
    return [{"type": t} for t in types]


def desired():
    """The five documents, each ready to POST to `/repos/{repo}/rulesets`. Fresh every call."""
    pull_request = {"type": "pull_request", "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": False,
        "require_code_owner_review": False,
        "require_last_push_approval": False,
        "required_review_thread_resolution": False}}
    return [
        _ruleset("gb-lane-main", "branch",
                 [pull_request] + _rules("non_fast_forward", "deletion"),
                 include=["~DEFAULT_BRANCH"]),
        _ruleset("gb-lane-branches", "branch", _rules("creation", "update", "deletion"),
                 include=["~ALL"], exclude=["~DEFAULT_BRANCH", "refs/heads/lane/**"]),
        _ruleset("gb-lane-tags", "tag", _rules("creation", "update", "deletion"),
                 include=["~ALL"]),
        _ruleset("gb-lane-history", "branch", _rules("non_fast_forward", "deletion"),
                 include=["refs/heads/lane/**"]),
        _ruleset(WORKFLOWS, "push", [{"type": "file_path_restriction", "parameters": {
            "restricted_file_paths": list(WORKFLOW_PATHS)}}]),
    ]


def _shown(name):
    """A forge name made harmless for a terminal."""
    name = name if isinstance(name, str) else ""
    return "".join(c if " " <= c <= "~" else "?" for c in name[:120])


def _strings(value):
    """The set of a list of strings, or None if it is not one."""
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return set(value)
    return None


def _bypass_problems(entry):
    actors = entry.get("bypass_actors")
    if not isinstance(actors, list):
        return [BYPASS_UNREADABLE]
    found = []
    name = entry.get("name")
    if actors and isinstance(name, str) and name.startswith(PREFIX):
        found.append(BYPASS)
    if any(isinstance(a, dict) and a.get("actor_type") == "DeployKey" for a in actors):
        found.append(DEPLOY_KEY_BYPASS)
    return found


def _rule_problems(entry, want):
    found = []
    if entry.get("enforcement") != "active":
        found.append(NOT_ACTIVE)
    if entry.get("target") != want["target"]:
        found.append(WRONG_TARGET)
    rules = entry.get("rules")
    by_type = {}
    for rule in rules if isinstance(rules, list) else []:
        if isinstance(rule, dict) and isinstance(rule.get("type"), str):
            by_type[rule["type"]] = rule
    for rule in want["rules"]:
        kind = rule["type"]
        if kind not in by_type:
            found.append(RULE_MISSING % kind)
        elif kind == "file_path_restriction":
            parameters = by_type[kind].get("parameters")
            paths = _strings(parameters.get("restricted_file_paths")
                             if isinstance(parameters, dict) else None)
            if paths is None or not paths.issuperset(WORKFLOW_PATHS):
                found.append(WRONG_PATHS)
    if "conditions" in want:
        conditions = entry.get("conditions")
        ref = conditions.get("ref_name") if isinstance(conditions, dict) else None
        ref = ref if isinstance(ref, dict) else {}
        for side, phrase in (("include", WRONG_INCLUDE), ("exclude", WRONG_EXCLUDE)):
            if _strings(ref.get(side)) != set(want["conditions"]["ref_name"][side]):
                found.append(phrase)
    return found


def verify(rulesets, actions=None):
    """Problem strings (see the module docstring) for the repository's `rulesets`."""
    wanted = {doc["name"]: doc for doc in desired()}
    problems, seen = [], set()
    for entry in rulesets:
        if not isinstance(entry, dict):
            problems.append(UNREADABLE)
            continue
        name = entry.get("name")
        found = _bypass_problems(entry)
        if isinstance(name, str) and name in wanted:
            seen.add(name)
            found += _rule_problems(entry, wanted[name])
        problems.extend("%s: %s" % (phrase, _shown(name)) for phrase in found)
    disabled = actions is not None and actions.get("enabled") is False
    problems.extend("%s: %s" % (MISSING, name) for name in wanted
                    if name not in seen and not (name == WORKFLOWS and disabled))
    if actions is not None:
        # Anything but the safe value, including an absent one, is a problem.
        if actions.get("default_workflow_permissions") != "read":
            problems.append(ACTIONS_WRITE_TOKEN)
        if actions.get("can_approve_pull_request_reviews") is not False:
            problems.append(ACTIONS_CAN_APPROVE)
        runners = actions.get("self_hosted_runners")
        if type(runners) is not int or runners != 0:
            problems.append(RUNNER_PRESENT)
    return problems
