"""Pluggable agent kinds — the fabric schedules AGENTS, not one vendor's agent.

The fabric is already agent-agnostic mechanically: a COMMAND job runs any argv, so `codex` runs
today. This registry closes the gaps for AGENT (prompt) jobs: an agent job declares its `agent`
(claude, codex, ...), and this table knows, per kind, three facts placement needs —

  * INVOKE  — how to run it non-interactively in a worktree so it can write its artifact;
  * PROBE   — whether it is PRESENT on a runner and what its AUTH state is (reported in health);
  * JUDGE   — given a target's reported agent health, is it present+authed for this job?

so a job whose agent a runner cannot run is REFUSED at placement with the reason named — the same
discipline as agent auth (CONTRACT §6/§16.14), generalised past Claude. Adding an agent is adding
one entry here; nothing else in the fabric names a vendor.

The CLAUDE path is deliberately left exactly as it was (its auth verdict stays in `creds`, judged
by `dispatch`'s existing gate) so this change carries zero regression risk for the proven agent;
the registry adds the OTHER kinds beside it.
"""
from __future__ import annotations

import os
import shutil

from . import creds

DEFAULT = "claude"
#: Claude's headless-write mode: without it `claude -p` asks for an approval headless execution
#: can never give, and the job produces no artifact (measured in the first proof).
CLAUDE_PERMISSION_MODE = "acceptEdits"

_KINDS = {}


class AgentKind(object):
    def __init__(self, name, binary, invoke, probe, judge):
        self.name = name
        self.binary = binary
        self._invoke = invoke
        self._probe = probe
        self._judge = judge

    def invoke(self, prompt):
        """The argv to run this agent on `prompt`, non-interactively, in the job's worktree."""
        return self._invoke(prompt)

    def present(self, which=None):
        return bool((which or shutil.which)(self.binary))

    def probe(self, which=None):
        """`{present, auth}` — this runner's self-measurement for the health payload."""
        return self._probe(which or shutil.which)

    def judge(self, agent_health, timeout_s, now=None):
        """`(ok, reason)` — the conductor's verdict on a target's reported agent health."""
        return self._judge(agent_health, timeout_s, now)


def register(kind):
    _KINDS[kind.name] = kind


def known(name):
    return name in _KINDS


def get(name):
    return _KINDS.get(name)


def kinds():
    return sorted(_KINDS)


def invoke(name, prompt):
    kind = _KINDS.get(name)
    if kind is None:
        raise KeyError("unknown agent kind %r (known: %s)" % (name, kinds()))
    return kind.invoke(prompt)


def probe_all(which=None):
    """The `agents` health block: `{name: {present, auth}}` for every known kind."""
    return dict((name, kind.probe(which)) for name, kind in _KINDS.items())


def judge(name, health, timeout_s, now=None):
    """`(ok, reason)` for an agent job's `name` against a target's FULL `/api/health` payload.

    Reads the per-agent block from `health["agents"][name]`. Unknown kind, or no health at all,
    is a refusal — an unmeasured agent is never approved (the §16.14 asymmetry)."""
    kind = _KINDS.get(name)
    if kind is None:
        return (False, "unknown agent kind %r" % (name,))
    if not isinstance(health, dict):
        return (False, "no /api/health for the target, so %s is unverified" % name)
    block = (health.get("agents") or {}).get(name)
    return kind.judge(block, timeout_s, now)


# ----- claude -----------------------------------------------------------------

def _claude_invoke(prompt):
    return ["claude", "-p", prompt, "--permission-mode", CLAUDE_PERMISSION_MODE]


def _claude_probe(which):
    return {"present": bool(which("claude")), "auth": creds.agent_auth_expiry()}


def _claude_judge(block, timeout_s, now):
    # Claude's authoritative verdict lives in `creds` and is exercised by dispatch's existing
    # gate against the top-level `agent_auth`. This mirror judges the per-agent block for
    # uniformity when the generalised gate is used, delegating the timestamp logic to creds.
    if not block or not block.get("present"):
        return (False, "claude is not present on this runner")
    # `_claude_probe` puts `creds.agent_auth_expiry()` on `auth`, which is exactly the `info`
    # dict `auth_ok_from_health` is defined to judge (timestamps + state, never a token). So the
    # per-agent mirror reuses the ONE pure verdict (CONTRACT §16.14) the top-level gate uses —
    # no second auth rule to drift.
    ok, reason = creds.auth_ok_from_health(block.get("auth") or {}, timeout_s, now)
    return (ok, reason)


# ----- codex ------------------------------------------------------------------

def _codex_invoke(prompt):
    # `codex exec` is the non-interactive form; bypassing approvals/sandbox is appropriate
    # because the job ALREADY runs in an isolated git worktree (an external sandbox), which is
    # exactly what that flag is documented for. `--skip-git-repo-check` because a worktree's
    # .git is a file, not a dir, and codex otherwise refuses.
    return ["codex", "exec", "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox", prompt]


def _codex_auth_path():
    return os.path.expanduser(os.path.join("~", ".codex", "auth.json"))


def _codex_probe(which):
    authed = os.path.exists(_codex_auth_path())
    return {"present": bool(which("codex")),
            "auth": {"state": "present" if authed else "absent", "source": "~/.codex/auth.json"}}


def _codex_judge(block, timeout_s, now):
    if not block or not block.get("present"):
        return (False, "codex is not present on this runner (install the codex CLI, or select a "
                       "runner that has it)")
    if (block.get("auth") or {}).get("state") != "present":
        return (False, "codex is present but not logged in on this runner (no ~/.codex/auth.json)")
    return (True, "codex present and authed")


register(AgentKind("claude", "claude", _claude_invoke, _claude_probe, _claude_judge))
register(AgentKind("codex", "codex", _codex_invoke, _codex_probe, _codex_judge))
