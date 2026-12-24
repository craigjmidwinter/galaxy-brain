"""The request → spec transition: how a thing the operator asked for becomes a placed job.

WHY THIS MODULE EXISTS AT ALL (CONTRACT §16.6). `spec.parse` requires an `assignee`, so
"post this and let placement choose" **cannot be expressed as a valid spec**. Wave 1 found
that D-20's no-eligible-runner case therefore needed a spec that `validate` would reject —
an event built from a document the fabric refuses. The ruling is this file: a **request** is
a different shape from a **spec**. A request has no assignee; placement chooses one; the
chosen assignee is bound into a full spec which is then `spec.parse`d, so **every rule is
enforced on the real wire form** rather than on a convenient in-memory approximation. Only
assignee-bound specs ever reach a runner.

Four outcomes, and each is a recorded fact rather than a return value nobody sees:

* **queued** — `job-queued` on the conductor's own bus, carrying the parsed spec verbatim
  (`JobSpec.to_dict()`), which is what runners tail (D-10: they pull; nothing is pushed).
* **unassigned** — `job-unassigned`, for every conductor-side refusal: no runner satisfies
  the selectors, the chosen machine does not satisfy them either, it does not hold a `needs:`
  name, or its agent auth expires inside the job's own `timeout_s`. **Never silently dropped,
  never executed** (D-20). A job that exists in the operator's head and nowhere else has no answer
  to "did it run?" an hour later.
* **not-recorded** — the bus append failed (a full disk; `bus.append` returns False and never
  raises). Reported as its own outcome because a job that is not on the bus **was not
  dispatched**: the runner pulls the bus and nothing else. Calling that "queued" would be the
  one lie this module could tell that nobody would catch.
* **refused at the door** — a malformed request raises `DispatchRefused` with every problem.
  Nothing is emitted, because a request that could never have been a spec never became a job;
  there is nothing whose absence needs explaining.

THE AUTH-EXPIRY GATE, AND WHY IT IS A PLACEMENT DECISION
--------------------------------------------------------
Measured 2026-08-17 (PROPOSALS §2.1): host-a's Claude OAuth **refresh token expired
2026-08-09** beside real token material. (CORRECTED 2026-08-17: the refresh-token timestamp was real, but the conclusion that host-a could not run `claude` was wrong — it was working, with an emptied credentials record. See PROPOSALS §2.1.)
The failure that shape produces is a job dying
minutes in with an auth error, at 3am, after a dispatch and a worktree have already been
spent. So before placing, `place()` judges the target's agent auth and refuses with a reason
that **names the date**. A refusal the operator can read beats an unexplained 3am death, and it is a
measurement, not a policy.

The timestamps for a *remote* target arrive on that runner's `/api/health` (CONTRACT §10.1,
§6 — timestamps only, never a token), and the rule that judges them is
`creds.auth_ok_from_health`, which is **pure** (CONTRACT §16.14). So this module still performs
no fetch: the health payload is an **injected input** (`health=`), exactly like `auth_check=`
and for the same reason — a conductor that already polls its fleet passes what it has, and a
module that reached out for it would be a placement path that can block on a network.

Three ways in, one rule underneath, and `auth_source` in the result says which was used:

* `health=` — the target's `/api/health` payload, judged by `creds.auth_ok_from_health`.
  `auth_source: "target-health"`. This is the shape CONTRACT §6 actually asks for: evidence
  about the machine the job will run on.
* `auth_check=` — any callable `(timeout_s, target) -> (ok, reason)`. `auth_source: "injected"`.
  The fully general escape hatch; it wins over `health=` because it is the more explicit
  statement of intent.
* neither — `local_agent_auth_check`, which measures *this* machine and says so in its reason.
  `auth_source: "local-credentials-file"`. Correct for a loopback/local runner, and honest
  rather than conservative about being evidence from the wrong box otherwise.

The unverifiable case is the one worth reading twice. On darwin the CLI's OAuth lives in the
Keychain, so the expiry cannot be read without pulling the token into a process; §16.13 rules
that placement is **permitted with the reason recorded** rather than refused, because refusing
would block every placement on the conductor's own machine and a check that tells the operator to log
in while they are logged in is a check that gets ignored. `place()` therefore keeps `auth` in its
result on the success path too — the reason is recorded, not discarded, whichever way it went.

`needs_check` is injectable for the same reason and defaults the other way: the conductor
genuinely cannot know which credential NAMES a remote runner holds (`/api/health` does not
report them, and it should not), and the runner refuses a missing name **before a worktree
exists**, so a missing credential already costs nothing (CONTRACT §6). Defaulting to "refuse
what we cannot verify" would block every job on an unknowable; defaulting to "let the runner
answer the question it can actually answer" is the honest split, and the note says so.

SESSIONS TAKE THE SAME ROAD, AND FOR THE SAME REASONS (CONTRACT §16.28)
-----------------------------------------------------------------------
`sessions.create()` sat wired to nothing because the vocabulary could not express "start a
session here": there was no state a conductor could append. `events.SESSION_REQUEST_STATE`
(`session-requested`) closed that gap, and the second half of this module is its conductor
side — deliberately the same shape as the job side, so there is one dispatch story rather
than two:

* a **session request** is validated here, placed against the same authoritative inventory,
  and appended to the conductor's own bus as `session-requested` carrying the chosen
  **assignee**. The runner tails it, re-validates, and creates. Nothing is pushed;
  §10.1's GET-only runner is untouched.
* **no eligible runner is recorded, never dropped** — D-20 applies to a session exactly as it
  applies to a job, and it is recorded on its **own** state, `session-unassigned`, exactly as a
  job's is on `job-unassigned`. The first wiring pass rode `session-requested` and relied on the
  **absence** of the `assignee` key to stay inert; that was ruled against (`events.py`), because
  inertness must be a property of the state — any consumer or future code path that defaulted
  `assignee` would have turned an unplaceable request into an actionable one. A runner switches
  on `state` and never sees this one at all.

There is deliberately **no agent-auth gate** on a session request. That gate exists to stop a
job dying on an expired token *inside its own `timeout_s`* (§6, §16.14); a session has no
`timeout_s` and its command is arbitrary — a shell, a log tail, `htop` — so refusing to open
one because the Claude CLI's OAuth expires next week would be a rule applied where its
evidence does not reach.

WHAT THIS MODULE NEVER DOES. It never appends to a runner's anything — cancellation flows
**by pull** (`cancel()` appends `job-cancel-requested` to the conductor's own bus and returns
`"requested"`, never `"cancelled"`), so "no inbound route on a runner can cause execution or
mutation" (D-10) stays absolutely true. A verdict about whether the child actually died is
the runner's to report, and the bus carries facts, not verdicts it is not entitled to.

Ending a session is **not** here, and its absence is a decision: there is no
`session-end-requested` state, so a conductor cannot ask a remote runner to kill a session
without a new event, and inventing one is a conductor ruling rather than a builder's. `fabric
session end` is therefore a **local** act on the machine that hosts the session (`sessions.end`,
which refuses unless the live session's `#{session_created}` matches what was recorded —
§16.18), reached over ssh like every other human act in §7.
"""
from __future__ import annotations

import json
import os
import re

from . import agents
from . import bus
from . import creds
from . import events
from . import ids
from . import jobbodies
from . import labels as labels_mod
from . import placement
from . import remotesig
from . import spec as spec_mod
from . import transport

#: Placement is the conductor's act, so its events say so (PROPOSALS §1.2).
SOURCE = "conductor"

#: A shape-valid stand-in used ONLY to validate a request, which by definition has no
#: assignee yet. It exists so `request_problems` can reuse `spec.validate` verbatim instead
#: of growing a second copy of thirteen field rules that would drift within a week. It never
#: leaves this module and never reaches a bus event: every emitted spec carries either the
#: real chosen assignee or no assignee at all.
PLACEHOLDER_ASSIGNEE = {"name": "unplaced", "fingerprint": "unplaced"}

#: How much of a prompt may appear in the one-line `msg`. The full spec is already on
#: `job-queued`, so the summary is for a human scanning the event panel, not a data source.
_MSG_LIMIT = 72

#: A gb session spec's WHOLE schema (CONTRACT §16.16). It is **not** a `JobSpec` — that
#: one requires `requester == "conductor"`, a repo, a ref and an artifact, none of which a
#: pinned shell has. Anything outside this tuple is refused rather than ignored; see
#: `session_spec_problems` for why "ignored" is the dangerous option.
# `harness` is SIXTH and CONDITIONAL — see SessionRequest.spec_dict() for why it is omitted
# rather than defaulted. Values: "claude" | "codex", and ABSENT MEANS "claude" (the ruling
# recorded in docs/HARNESS-PARITY-NOTES.md, so every session already on the bus is
# retroactively labelled claude with no migration).
SESSION_SPEC_KEYS = ("kind", "command", "cwd", "labels", "needs", "harness")
HARNESSES = ("claude", "codex")
DEFAULT_HARNESS = "claude"

#: `sessions.SESSION_KINDS`, restated on the conductor side. Two copies, pinned equal by a
#: test, because a conductor's install may be one that has no `sessions.py` to import (OQ9:
#: the Windows shape is jobs-only) and a validator that vanished with an optional module would
#: put an unvalidated spec on the bus.
SESSION_KINDS = ("pinned", "job")

#: `sessions.NAME_RE`, restated for the same reason and pinned by the same test. A session
#: name becomes a filename, a tmux target and part of the ssh line a human pastes into a
#: shell, so it is checked here — on the conductor, before the name is ever written to an
#: append-only bus — as well as on the runner.
SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

#: The `session` subject's runner segment when placement found nobody. `fsession/unplaced/<name>`
#: reads as what it is, and "unplaced" is already this module's word for a machine that was
#: never chosen (`PLACEHOLDER_ASSIGNEE`). It is a label in a subject, never an assignee — a
#: session subject encodes the runner (`fsession/<runner>/<name>`) where a job subject does not,
#: so the "nobody" case needs a word here that a job's `job/<job_id>` never has to spell.
UNPLACED = "unplaced"


class DispatchError(Exception):
    """Base for this module, so a caller can catch the family deliberately."""


def runner_machine_problem():
    """"" on the conductor; on a runner, why nothing may be dispatched from here (A'' F7).

    A machine with a `conductor.json` is a runner (the same presence test as `federation.is_conductor` and
    `preflight.check_conductor`). Runners obey only lines signed by the conductor they pinned, and the conductor's mirror
    never imports a job-queued, session-requested or job-cancel-requested from a runner's bus, so a line signed and
    appended here would be reported `queued` and obeyed by nobody. It is refused at the door instead."""
    path = transport.conductor_path()
    if not os.path.exists(path):
        return ""
    return ("this machine is a runner (%s points it at a conductor): a runner obeys only lines its conductor signed, "
            "and the conductor never imports a dispatch from a runner's bus, so a line queued here would run nowhere. "
            "Run this on the conductor." % path)


class DispatchRefused(DispatchError):
    """A request that could never be a spec. Carries EVERY problem, like `SpecError`.

    Raised rather than recorded on purpose: the spec author is usually one round-trip away
    (a CLI, or an HTTP POST on loopback per CONTRACT §10.2), and a `job-unassigned` event for
    a request that was never a job would put an un-actionable row in front of a human forever.
    """

    def __init__(self, problems):
        self.problems = list(problems or [])
        DispatchError.__init__(self, "; ".join(self.problems) or "refused")

    def __str__(self):
        return "\n".join(self.problems) or "refused"


def _one_line(text):
    """Collapse to one line — `msg` and `reason` are one human line each (events.py)."""
    value = text if isinstance(text, str) else str(text)
    return value.replace("\n", " ").replace("\r", " ").strip()


class Request(object):
    """A pre-placement job request: everything a spec has **except** the assignee.

    Deliberately a separate class rather than "a spec with a hole in it". A `JobSpec` with no
    assignee is an invalid spec, and something invalid that is passed around gets validated
    somewhere, reported somewhere, and eventually emitted somewhere. A request is a valid
    document of a different kind: it is what the operator wrote, and placement is what turns it into
    a dispatch.

    The `job_id` is assigned **here, before placement**, because the id has to name the
    `job-unassigned` event too — the absence of a runner is an event with an identity (D-20),
    not an anonymous log line. One assigning conductor means no cross-machine id race (D-10).
    """

    def __init__(self, repo="", ref="", prompt="", prompt_file="", command=None,
                 selectors=None, requires=None, needs=None, artifact="", timeout_s=0,
                 requester=spec_mod.CONDUCTOR, job_id=None, restart="never", agent=""):
        self.job_id = job_id if job_id else ids.new_job_id()
        self.requester = requester
        self.repo = repo
        self.ref = ref
        self.prompt = prompt
        self.prompt_file = prompt_file
        # A command job carries an argv list here; None means an agent job (prompt).
        self.command = list(command) if isinstance(command, (list, tuple)) else command
        # Omitted containers become empty ones. `spec.validate` refuses `None` for these
        # three (correctly — a spec on the wire always carries every SPEC_KEY), but at the
        # REQUEST level "I named no selectors" and "I passed None for selectors" are the same
        # statement, and making a caller write `needs=[]` to mean "no credentials" would be a
        # trap that costs a round-trip every time. Anything that is neither None nor a
        # container is kept verbatim so `validate` can name it.
        if selectors is None:
            selectors = {}
        if requires is None:
            requires = []
        if needs is None:
            needs = []
        self.selectors = dict(selectors) if isinstance(selectors, dict) else selectors
        self.requires = list(requires) if isinstance(requires, (list, tuple)) else requires
        self.needs = list(needs) if isinstance(needs, (list, tuple)) else needs
        self.artifact = artifact
        self.timeout_s = timeout_s
        self.restart = restart
        # "" -> claude (the default). Which agent runs a prompt job; carried into the bound
        # spec so `place`'s auth gate and the runner's argv both read the same field.
        self.agent = agent

    def spec_dict(self, assignee):
        """The wire form of the spec this request becomes once `assignee` is chosen.

        Built through `JobSpec` (not a hand-rolled dict) so normalization — stripped strings,
        lowercased ref, container copies — is the same code that `spec.parse` will judge, and
        so `JobSpec.to_dict()` remains the ONLY canonical hash input (CONTRACT §16.5).
        """
        return spec_mod.JobSpec(
            job_id=self.job_id, requester=self.requester, assignee=assignee,
            repo=self.repo, ref=self.ref, prompt=self.prompt, prompt_file=self.prompt_file,
            command=self.command,
            selectors=self.selectors, requires=self.requires, needs=self.needs,
            artifact=self.artifact, timeout_s=self.timeout_s, restart=self.restart,
            agent=self.agent,
        ).to_dict()

    def as_spec(self, assignee=None):
        """A `JobSpec`, possibly with no assignee — for building a `job-unassigned` event.

        `assignee=None` is exactly right there: `placement.unassigned_event` omits the
        assignee key unless one was named, which is how a reader tells "nobody matches" from
        "the one machine we picked turned out to be unusable".
        """
        return spec_mod.JobSpec.from_dict(self.spec_dict(assignee))

    def to_dict(self):
        """The request's own wire form: every spec key except `assignee`.

        Not currently carried on any event (the events carry specs), but this is the shape a
        loopback `POST /api/jobs` body may take once wave 2 wires §10.2 to a request rather
        than a spec, and having one definition of it beats two.
        """
        out = self.spec_dict(None)
        out.pop("assignee", None)
        return out

    def __repr__(self):
        return "Request(job_id=%r, repo=%r, selectors=%r)" % (
            self.job_id, self.repo, self.selectors)


def request_problems(req):
    """Every problem with a request, as human-readable lines. `[]` means placeable.

    This is `spec.validate` with `PLACEHOLDER_ASSIGNEE` in the hole, and that is the whole
    trick: one validator, one set of messages, whether a caller checked first or just called
    `place()`. The placeholder is shape-valid, so it contributes no problems of its own; the
    questions it *would* answer (is this machine in the authoritative inventory, does it
    satisfy the selectors) belong to `placement.validate_assignee` and are asked after the
    real assignee is bound.
    """
    if not isinstance(req, Request):
        return ["not a job request: %s (build one with dispatch.Request)"
                % type(req).__name__]
    problems = spec_mod.validate(req.spec_dict(PLACEHOLDER_ASSIGNEE))
    # THE ONE CAP, at the door (security review R2). An argv whose canonical body is over the job-body
    # cap could never be served to a runner or accepted by one, so it is refused here — before
    # placement, before a body is written, before anything is appended — whatever the target's
    # version. Measured on the same canonical bytes the store and the runner use (review C1).
    command = req.command
    if isinstance(command, (list, tuple)) and command and \
            all(isinstance(a, str) for a in command):
        size = len(spec_mod.command_body(command))
        if size > spec_mod.JOB_BODY_MAX_BYTES:
            problems.append("command argv is %d bytes as canonical JSON, over the %d-byte "
                            "job-body cap: no runner would accept it (move the payload into "
                            "the repo and pass a path)" % (size, spec_mod.JOB_BODY_MAX_BYTES))
    return problems


def local_agent_auth_check(timeout_s, target):
    """The default auth gate: `creds.agent_auth_ok_for(timeout_s)` on **this** machine.

    Returns `(ok, reason)`. `target` is accepted and deliberately unused, so the injected and
    default checks have one signature — and so the reason can say which machine it describes.

    Read the caveat, because it is the difference between a real gate and a decoration: this
    reads the credentials of the machine running the conductor. That is exactly right for a
    local runner, and it is *evidence about the wrong box* for a remote one — so the reason
    says which machine it measured, and `place(health=...)` is the way to judge the right one
    (`health_auth_check` below). `creds.agent_auth_ok_for` is itself two lines over
    `creds.auth_ok_from_health`, so "the local machine" and "a remote health payload" are the
    same rule applied to different evidence, not two rules that agree today.
    """
    ok, reason = creds.agent_auth_ok_for(timeout_s)
    name = ""
    if isinstance(target, dict):
        name = str(target.get("name") or "")
    if name:
        reason = "%s [measured on this machine, not on %s: pass that runner's /api/health " \
                 "payload as place(health=...) to judge the target itself]" % (reason, name)
    return ok, reason


def health_for(health, target):
    """The health payload for `target` out of an injected `health` input, or None.

    Three accepted shapes, because the conductor legitimately has whichever one it has:

    * a **callable** `f(target) -> payload or None` — a conductor that fetches on demand;
    * a **mapping of runner name to payload** — a conductor that polls its fleet and keeps the
      last answer per machine (the shape a cockpit already has);
    * a **single payload** — detected by its `agent_auth` key, which is the phase-1 case:
      one runner, one health response, no map worth building.

    None means "no evidence about this machine", which `place` turns into a refusal rather than
    a pass. That asymmetry is deliberate and is the same one CONTRACT §16.14 names: this gate
    may refuse a placement that would have worked, but it may never approve auth nobody
    verified.
    """
    if health is None:
        return None
    if callable(health):
        try:
            payload = health(target)
        except Exception:                                # noqa: BLE001 - see below
            # A health source that raises is a health source that told us nothing, and a
            # placement path is not the place to surface somebody's HTTP error. The refusal
            # that follows names the machine, which is the actionable half.
            return None
        return payload if isinstance(payload, dict) else None
    if not isinstance(health, dict):
        return None
    if "agent_auth" in health:
        return health
    name = str((target or {}).get("name") or "") if isinstance(target, dict) else ""
    payload = health.get(name)
    return payload if isinstance(payload, dict) else None


def health_auth_check(health):
    """Build an auth gate that judges the TARGET's `/api/health` payload (CONTRACT §16.14).

    Returns a `(timeout_s, target) -> (ok, reason)` callable, so it plugs into the same
    injectable slot as everything else and `place` has one call site rather than a branch.

    The verdict is `creds.auth_ok_from_health`, which is pure: it takes the payload and the
    job's own `timeout_s` and returns the reason. This module contributes no policy of its own
    — that is the whole point of §16.14's ruling, which existed because the rule previously
    lived in three places (a ladder in `creds`, a bridge here, and a re-derivation in
    `preflight`) and could only agree by coincidence.
    """
    def check(timeout_s, target):
        payload = health_for(health, target)
        if payload is None:
            name = str((target or {}).get("name") or "that runner") \
                if isinstance(target, dict) else "that runner"
            return (False, "no /api/health payload for %s, so its agent auth is unverified: "
                           "refusing rather than approving auth nobody measured (CONTRACT "
                           "§16.14)" % name)
        return creds.auth_ok_from_health(payload, timeout_s)
    return check


def unverified_needs_check(needs, target):
    """The default `needs:` gate: `(True, "", note)` — the runner answers this one.

    The conductor cannot know which credential NAMES a remote runner holds. `/api/health`
    does not report them and must not: a list of the names a machine holds is a map of what
    is worth stealing from it, and CONTRACT §6 keeps that file's contents out of every
    surface. The runner refuses a name it does not hold **before a worktree exists**, so the
    check already happens where the evidence is and costs nothing when it fails.

    So this default does not pretend. It returns a note, which lands in the dispatch result
    (never on the bus) so the caller knows the question was deferred rather than answered.
    A conductor with real knowledge — an operator-maintained map, or a future health field —
    injects a checker with this signature and gets a placement refusal instead.
    """
    if needs:
        return True, "", ("needs %s not verified here: the runner refuses a name it does not "
                          "hold before a worktree exists (CONTRACT §6)"
                          % ", ".join(str(n) for n in needs))
    return True, "", ""


def queued_event(bound_spec, command_ref=None):
    """The `job-queued` event for a parsed spec. Payload is the spec, verbatim — or, for an
    elided COMMAND job, the spec with `command` replaced by `command_ref`.

    Verbatim matters: a consumer must be able to `spec.parse` the payload straight off the
    bus, and `parse` refuses unknown keys (spec.py: a typo is refused, not ignored). So
    nothing helpful is added here — not the spec hash, not a placement note. The hash goes in
    the dispatch result, where it costs nothing and breaks nothing.

    THE ONE EXCEPTION is `command_ref` (DESIGN-job-queued-argv-cap-2026-11-27): a large argv
    lives in a job body, and the line carries `{sha256, bytes, head}`. A runner reads it through
    `spec.split_queued`, resolves the body, and parses the rebuilt FULL spec — so the claim's
    `spec_sha256` is still the hash of `bound_spec.to_dict()`, the same one this module returns.
    `head` (512 bytes) stays on the bus forever, like every argv before it: the elision is
    about size, not confidentiality, and argv was never a place for a secret.
    """
    payload = bound_spec.to_dict()
    if command_ref is not None:
        del payload["command"]
        payload[spec_mod.COMMAND_REF] = dict(command_ref)
    assignee = payload.get("assignee") or {}
    name = assignee.get("name") if isinstance(assignee, dict) else ""
    if command_ref is not None:
        summary = "command, %d bytes off the bus (job body %s): %s" % (
            command_ref["bytes"], jobbodies.short(command_ref["sha256"]),
            _clip(_one_line(command_ref.get("head") or "")))
    else:
        summary = _summary(bound_spec)
    msg = "queued for %s: %s" % (name or "unknown", summary)
    return events.job_event("job-queued", bound_spec.job_id, payload, msg, SOURCE, cwd="")


def _clip(text):
    return text[:_MSG_LIMIT] + "..." if len(text) > _MSG_LIMIT else text


#: How far back from the end of the bus `last_runner_health` looks. A runner reports every
#: `runner.HEALTH_EVERY_S` (300 s); 8 MiB is far more than five minutes of any bus measured.
#: Not finding a line is not an error: it means "no evidence", and no evidence means no elision.
HEALTH_TAIL_BYTES = 8 * 1024 * 1024


def last_runner_health(name, path=None, tail_bytes=HEALTH_TAIL_BYTES, fingerprint="", whole=False):
    """The `fab` payload of the LAST `runner-health` line for runner `name`, or None. With
    `whole`, the event itself, so a caller can read how old the measurement is (its `ts`).

    Reads only the tail of the bus, newest line first. The last line decides: a runner rolled
    back to an old pin stops advertising `job_bodies` on its next health line, and from then on
    it is sent the full argv again.
    """
    if not name and not fingerprint:
        return None
    path = path or bus.bus_path()
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            start = max(0, size - tail_bytes)
            f.seek(start)
            raw = f.read()
    except OSError:
        return None
    lines = raw.split(b"\n")
    if start > 0 and lines:
        lines = lines[1:]                      # the first line is probably cut mid-way
    needle = b'"runner-health"'
    for line in reversed(lines):
        if needle not in line:
            continue
        try:
            ev = json.loads(line.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("state") != "runner-health":
            continue
        fab = ev.get("fab")
        if not isinstance(fab, dict):
            continue
        # security review N8: the FINGERPRINT is the identity; the name is only a fallback for a health
        # line (or an assignee) that carries none. A spoof can only cause a refusal (N5).
        fp_line = str(fab.get("fingerprint") or "")
        if fingerprint and fp_line:
            if fp_line == fingerprint:
                return ev if whole else fab
            continue
        if fab.get("runner") == name:
            return ev if whole else fab
    return None


def advertises_job_bodies(assignee, path=None):
    """True when the assignee's last `runner-health` says `job_bodies: 1` (design §5, C5).

    An absent field — every runner built before this change — means no support. A spoofed or
    stale `1` can only make a runner refuse a job (an old `spec.parse` refuses `command_ref` as
    an unknown key, security review N5); it can never make one run a partial argv.
    """
    name = str(assignee.get("name") or "") if isinstance(assignee, dict) else ""
    fp = str(assignee.get("fingerprint") or "") if isinstance(assignee, dict) else ""
    fab = last_runner_health(name, path, fingerprint=fp)
    return bool(fab) and fab.get("job_bodies") == 1 and not isinstance(fab.get("job_bodies"), bool)


def _job_bodies_ok(job_bodies, assignee):
    """Resolve the injectable gate: None reads the bus, a bool is the answer, a callable is asked."""
    if job_bodies is None:
        return advertises_job_bodies(assignee)
    if callable(job_bodies):
        try:
            return bool(job_bodies(dict(assignee)))
        except Exception:                                # noqa: BLE001 - no evidence = no elision
            return False
    return bool(job_bodies)


def _summary(bound_spec):
    """One short human line describing the work, for `msg`.

    A prompt excerpt, or the prompt file's path. The full spec is on the same event, so this
    is a label for a human scanning rows — never the place a consumer reads the prompt from.
    """
    if bound_spec.prompt_file:
        return "prompt file %s" % bound_spec.prompt_file
    text = _one_line(bound_spec.prompt or "")
    if len(text) > _MSG_LIMIT:
        text = text[:_MSG_LIMIT] + "..."
    return text or "(no prompt)"


def _considered(inventory):
    """The machine names placement looked at, for the `job-unassigned` payload.

    EVENTS.md §4 documents `considered` and `eligible` on this event, and they are the two
    fields that make an unassigned row actionable: "which machines did you have, and how many
    could have taken it".
    """
    names = []
    if isinstance(inventory, dict):
        for fingerprint in inventory:
            entry = inventory[fingerprint]
            if isinstance(entry, dict) and entry.get("name"):
                names.append(str(entry["name"]))
    return sorted(names)


def _unassigned(req, assignee, reason, eligible_count, inventory, extra=None, msg_reason=None):
    """Record `job-unassigned` and return the dispatch result. D-20's whole point.

    The event is built by `placement.unassigned_event` so it is shape-identical to every
    other job event and needs no new reader anywhere; `eligible` and `considered` are added
    here because the payload documented in EVENTS.md §4 carries them and the placement
    module — which cannot see the inventory it was not given — is not the place to compute
    them.
    """
    sp = req.as_spec(assignee)
    ev = placement.unassigned_event(sp, reason, msg_reason=msg_reason)
    ev["job"]["eligible"] = int(eligible_count)
    ev["job"]["considered"] = _considered(inventory)
    appended = bus.append(ev)
    result = {
        "outcome": "unassigned" if appended else "not-recorded",
        "job_id": req.job_id,
        "assignee": dict(assignee) if isinstance(assignee, dict) else None,
        "reason": _one_line(reason),
        "spec": None,
        "spec_sha256": "",
        "event": ev,
        "appended": appended,
        "bus": bus.bus_path(),
        "eligible": int(eligible_count),
        "considered": ev["job"]["considered"],
        "note": "",
    }
    if extra:
        result.update(extra)
    if not appended:
        result["reason"] = ("%s — AND the bus append failed (%s): the refusal is not recorded"
                            % (result["reason"], bus.bus_path()))
    return result


def place(req, inventory=None, auth_check=None, needs_check=None, health=None,
          admitted=None, targets=None, job_bodies=None):
    """Run placement for a request and record the outcome. The one door for dispatch.

    Order of operations, each step justified by the failure it prevents:

    1. **Validate the request** (`request_problems`). A malformed request raises before
       anything is recorded or any credential file is consulted — nothing became a job, so
       there is no absence to explain.
    2. **Choose** from the authoritative inventory (`labels.read_inventory`, D-20: a runner's
       self-report never overrides the operator's `runners` file). Deterministic first eligible, so
       a human can predict placement from that file without reading this code.
    3. **No eligible runner → `job-unassigned`, and stop.** Never silently dropped, never
       executed.
    4. **Bind the assignee and `spec.parse` the result**, so every rule is enforced on the
       exact bytes the runner will read, not on a request-shaped approximation.
    5. **`placement.validate_assignee`** against the same inventory — the chosen machine must
       itself satisfy every selector, and its inventory name must match.
    6. **`needs:`**, then **agent auth for the job's own `timeout_s`**. Auth last because it
       is the check most likely to be about a *different* box than the one we can see, and
       putting it after the cheap local checks keeps its reason the only surprising one.
    7. **`job-queued`** on the conductor's own bus. A COMMAND argv over `spec.ARGV_INLINE_MAX`
       bound for an assignee that advertises `job_bodies` (`job_bodies=` overrides the bus
       read: a bool, or a callable asked about the chosen assignee) is stored as a job body —
       body, then its ref, then the line — and rides as `command_ref`. A body or ref that
       cannot be written appends nothing (`not-recorded`).

    Steps 5, 6 and 7's refusals are all `job-unassigned` carrying the chosen assignee, which
    is what distinguishes "nobody matches" from "the machine we picked cannot take it".
    Returns a result dict; raises only `DispatchRefused`.
    """
    problems = request_problems(req)
    if problems:
        raise DispatchRefused(problems)
    runner = runner_machine_problem()                 # F7: before a body, a placement or a line
    if runner:
        raise DispatchRefused([runner])

    inv = labels_mod.read_inventory() if inventory is None else inventory
    eligible = placement.choose(req.selectors, inv)
    # TARGET PIN (admission envelope, Codex HIGH 5): an operator-authored operation names the
    # exact runner fingerprints its jobs may land on, and the session never touched that set.
    # Restricting `eligible` to it here — not via a session-supplied selector the requester
    # could omit — is what keeps a bounded job on its approved machine.
    if targets is not None:
        allowed = set(targets)
        pinned = [(fp, e) for (fp, e) in eligible if fp in allowed]
        if not pinned:
            return _unassigned(
                req, None,
                "no runner in the operation's target set (%s) satisfies the request"
                % (", ".join(sorted(allowed)) or "(empty)"), len(eligible), inv)
        eligible = pinned
    if not eligible:
        rendered = labels_mod.format_labels_for_msg(req.selectors or {}) or "(no selectors)"
        if not inv:
            reason = ("the authoritative inventory is empty (%s): no machine has been "
                      "verified and recorded, so nothing can be placed (D-20)"
                      % labels_mod.inventory_path())
        else:
            missing = placement.unknown_node(req.selectors, inv)
            reason = (("no runner named %s" % labels_mod.msg_token(missing)) if missing
                      else "no runner satisfies %s" % rendered)
        return _unassigned(req, None, reason, 0, inv)

    fingerprint, entry = eligible[0]
    assignee = {"name": str(entry.get("name") or ""), "fingerprint": str(fingerprint)}

    # UNCLAIMABLE-BY-CONSTRUCTION guard (durable fix, 2026-08-18): placement chose this machine
    # from the `runners` inventory (D-20), but a job addressed to a machine the operator has NOT
    # admitted (C-6) can never be claimed — no such runner tails this conductor's bus — so it
    # would sit in the queue forever. Refuse it here, at post time, naming the machine, rather
    # than let it become a silent orphan (the exact junk a leaky test once posted). The gate only
    # fires once admissions EXIST: an empty `admitted-peers` (a fresh conductor) cannot
    # meaningfully say "not admitted", so it does not block, and no existing placement path breaks.
    admitted_set = transport.read_admitted() if admitted is None else admitted
    if admitted_set and fingerprint not in admitted_set:
        return _unassigned(
            req, assignee,
            "assignee %s (%s) is not an admitted runner: a job placed on a machine you have not "
            "admitted (C-6) is unclaimable by construction — nothing tails this conductor to claim "
            "it, and it would sit in the queue forever. Admit it with `gb admit`, or remove it "
            "from the runners inventory (D-20)." % (assignee["name"], fingerprint),
            len(eligible), inv)

    try:
        bound = spec_mod.parse(req.spec_dict(assignee))
    except spec_mod.SpecError as exc:
        # The request validated but the bound spec did not, so the assignee is what broke it
        # (a fingerprint or name from the inventory file that a spec cannot carry — a space,
        # an empty field). That is a fact about the operator's `runners` file, and it makes this
        # machine unplaceable rather than the request invalid.
        return _unassigned(req, assignee, "inventory entry cannot be bound into a spec: %s"
                           % "; ".join(exc.problems), len(eligible), inv)

    assignee_problems = placement.validate_assignee(bound, inv)
    if assignee_problems:
        return _unassigned(req, assignee, "; ".join(assignee_problems), len(eligible), inv)

    check_needs = needs_check or unverified_needs_check
    needs_ok, missing, note = _needs_result(check_needs(bound.needs, assignee))
    if not needs_ok:
        return _unassigned(
            req, assignee,
            "%s does not hold credential %s named in needs: (provision it in that runner's "
            "runner.env, mode 0600 — names only, never values)" % (assignee["name"], missing),
            len(eligible), inv, extra={"missing_credential": missing})

    # A COMMAND job runs a declared argv, not `claude`, so it needs NO agent auth — the whole
    # gate is about whether a runner can run the agent. Skipping it here is what lets a test
    # suite / build run on a runner that has no `claude` login at all (getvect on host-f, the
    # win32 exercise's real workload). An agent job still faces the full gate below.
    if bound.is_command():
        auth_source = "not-applicable (command job)"
        auth_reason = "command job runs a declared argv, not an agent; no agent auth required"
    else:
        # WHICH agent this job runs decides which auth gate applies. claude ("" default) keeps
        # the PROVEN path byte-for-byte — the creds gate, its three sources, its reason text —
        # so agent-agnosticism carries zero regression for the agent that has been running all
        # along. Any OTHER kind is judged by the `agents` registry against the target's reported
        # per-kind health (`_agent_auth_gate`), the same §16.14 "measured there, judged here"
        # shape generalised past one vendor.
        kind = bound.agent or agents.DEFAULT
        if kind == agents.DEFAULT:
            check_auth, auth_source = _auth_gate(auth_check, health)
            auth_ok, auth_reason = check_auth(bound.timeout_s, assignee)
        else:
            auth_ok, auth_reason, auth_source = _agent_auth_gate(
                kind, assignee, health, bound.timeout_s)
        if not auth_ok:
            return _unassigned(
                req, assignee,
                "agent auth refuses placement on %s: %s"
                % (assignee["name"], _one_line(auth_reason)),
                len(eligible), inv,
                extra={"auth": _one_line(auth_reason), "auth_source": auth_source},
                # the gate's words can quote the target's /api/health strings (an auth path, its
                # state): the result and the local payload keep them, the msg names the gate only,
                # because msg crosses machines (federation.foreign_line)
                msg_reason="agent auth refuses placement on %s (%s)" % (assignee["name"], auth_source))

    command_ref = None
    if bound.is_command() and spec_mod.should_elide(bound.command) \
            and _job_bodies_ok(job_bodies, assignee):
        command_ref, body = spec_mod.command_ref_for(bound.command)
        try:
            # Body BEFORE the line (design §2): a crash in between leaves an orphan body and no
            # job, never a job without a body. The ref records which job uses it and where its
            # line will start, for the route's assignee check and for pruning.
            jobbodies.write_body(body)
            jobbodies.write_ref(command_ref["sha256"], bound.job_id,
                                assignee["fingerprint"], bus.size())
        except (jobbodies.BodyStoreError, OSError, ValueError) as exc:
            return {
                "outcome": "not-recorded", "job_id": bound.job_id,
                "assignee": dict(assignee),
                "reason": "could not store the job body for this %d-byte argv (%s): nothing "
                          "was appended, so the job was not dispatched"
                          % (command_ref["bytes"], _one_line(str(exc))),
                "spec": bound.to_dict(), "spec_sha256": bound.sha256(), "event": None,
                "appended": False, "bus": bus.bus_path(), "eligible": len(eligible),
                "considered": _considered(inv), "auth": _one_line(auth_reason),
                "auth_source": auth_source, "note": _one_line(note),
                "command_ref": command_ref,
            }

    ev = queued_event(bound, command_ref)
    # SIGNED, or not dispatched (FIX-SCOPE-gb-federation-auth item 2): a runner runs only what its pinned conductor signed
    unsigned = remotesig.sign_exec(ev)
    appended = False if unsigned else bus.append(ev)
    return {
        "outcome": "queued" if appended else "not-recorded",
        "job_id": bound.job_id,
        "assignee": dict(assignee),
        "reason": "" if appended else (("the job could not be signed (%s): a runner refuses an unsigned job, so it was "
                                        "not dispatched" % unsigned) if unsigned else
                                       ("bus append failed (%s): the runner tails the bus, so "
                                        "an unrecorded job was not dispatched" % bus.bus_path())),
        "spec": bound.to_dict(),
        "spec_sha256": bound.sha256(),
        "event": ev,
        "appended": appended,
        "bus": bus.bus_path(),
        "eligible": len(eligible),
        "considered": _considered(inv),
        # The reason is kept on the SUCCESS path too, not only on refusals: §16.13 permits an
        # `unverifiable` target "with the reason recorded", and a reason that is only reported
        # when the answer was no is not recorded, it is discarded.
        "auth": _one_line(auth_reason),
        "auth_source": auth_source,
        "note": _one_line(note),
        # The bus-side ref when the argv was moved off the bus, else None. `spec` and
        # `spec_sha256` above are ALWAYS the full spec (review C4).
        "command_ref": command_ref,
    }


def _agent_auth_gate(kind, target, health, timeout_s):
    """`(ok, reason, auth_source)` for a NON-claude agent job, via the `agents` registry.

    Mirrors the claude gate's asymmetry (CONTRACT §16.14): a target whose per-kind health is
    absent is REFUSED, never approved — an unmeasured agent is never trusted. The evidence is
    the target's `/api/health` payload (its `agents` block), resolved through the same
    `health_for` the claude gate uses so a fleet map or a single payload both work. When no
    health was injected — the local-runner case — this probes THIS machine and says so in the
    reason, exactly as `local_agent_auth_check` does for claude: honest about which box it read.
    """
    payload = health_for(health, target)
    if payload is None:
        payload = {"agents": agents.probe_all()}
        ok, reason = agents.judge(kind, payload, timeout_s)
        name = str((target or {}).get("name") or "") if isinstance(target, dict) else ""
        if name:
            reason = "%s [measured on this machine, not on %s: pass that runner's /api/health " \
                     "payload as place(health=...) to judge the target itself]" % (reason, name)
        return ok, reason, "local-agent-probe"
    ok, reason = agents.judge(kind, payload, timeout_s)
    return ok, reason, "target-health"


def _auth_gate(auth_check, health):
    """`(check, auth_source)` — which of the three gates applies, named in the result.

    `auth_check` wins over `health` because it is the more explicit statement of intent: a
    caller who passed a whole checker meant to replace the rule, not to supplement evidence.
    Naming the source in the result matters more than it looks — "this placement was approved
    by reading the conductor's own credentials file" and "…by reading host-a's health
    payload" are different claims, and only one of them is about the machine that will run the
    job.
    """
    if auth_check is not None:
        return auth_check, "injected"
    if health is not None:
        return health_auth_check(health), "target-health"
    return local_agent_auth_check, "local-credentials-file"


def _needs_result(value):
    """Normalize a needs-checker's return into `(ok, missing_name, note)`.

    Two-tuples are accepted as well as three so an injected checker can be the obvious
    `(ok, missing)` without a third element nobody uses. Defensive because this is a hook:
    a checker that returns something odd must produce a refusal with a readable reason, not
    a TypeError inside a dispatch path.
    """
    if isinstance(value, tuple):
        if len(value) >= 3:
            return bool(value[0]), str(value[1] or ""), str(value[2] or "")
        if len(value) == 2:
            return bool(value[0]), str(value[1] or ""), ""
        if len(value) == 1:
            return bool(value[0]), "", ""
    if isinstance(value, bool):
        return value, "", ""
    return False, "(needs checker returned %s)" % type(value).__name__, ""


def post(repo="", ref="", prompt="", prompt_file="", command=None, selectors=None,
         requires=None, needs=None, artifact="", timeout_s=0, job_id=None, inventory=None,
         auth_check=None, needs_check=None, health=None, admitted=None, targets=None,
         requester=spec_mod.CONDUCTOR, agent="", job_bodies=None):
    """Build a request and place it. The convenience door the CLI and §10.2 use.

    Keyword-only in practice: a positional call site would silently swap `prompt` and
    `prompt_file` the first time someone reordered them, and exactly one of the two may be
    set (spec.py), so that swap would be a refusal with a confusing message.
    """
    req = Request(repo=repo, ref=ref, prompt=prompt, prompt_file=prompt_file, command=command,
                  selectors=selectors, requires=requires, needs=needs, artifact=artifact,
                  timeout_s=timeout_s, job_id=job_id, requester=requester, agent=agent)
    return place(req, inventory=inventory, auth_check=auth_check, needs_check=needs_check,
                 targets=targets,
                 health=health, admitted=admitted, job_bodies=job_bodies)


def cancel(job_id, reason=""):
    """Append `job-cancel-requested` to the conductor's own bus. Returns `"requested"`.

    **Never `"cancelled"`.** Cancellation flows by pull, exactly like dispatch: the runner
    sees this while tailing and kills the child, then reports `job-cancelled` itself
    (events.CANCEL_STATES). There is deliberately no cancel route on a runner — "no inbound
    route can cause execution or mutation" (D-10) is worth more than the seconds a push would
    save — so the only truthful thing this function can report is that the *request* is
    recorded. Claiming the job is cancelled would be a verdict the bus is not allowed to
    carry, about a process on another machine, sourced from the one party that cannot observe
    it.

    A job_id that is not a job id is refused rather than appended: an event naming a
    nonexistent job is a row no human can resolve, and the id is also a filename on the
    runner (claim.py refuses unsafe ones for the same reason).
    """
    if not ids.is_job_id(job_id):
        raise DispatchRefused(
            ["not a job id: %r — expected <yyyymmdd>-<hhmmss>-<6 hex> as printed by "
             "`gb post`" % (job_id,)])
    runner = runner_machine_problem()                 # F7: a cancel signed here would stop nothing
    if runner:
        raise DispatchRefused([runner])
    text = _one_line(reason) or "cancel requested on the conductor"
    payload = {"reason": text, "requested_by": SOURCE}
    ev = events.job_event(
        "job-cancel-requested", job_id, payload,
        "cancel requested for %s: %s (the runner acts on its next tail)" % (job_id, text),
        SOURCE, cwd="")
    unsigned = remotesig.sign_exec(ev)            # a cancel is a command too: signed, or a runner ignores it
    appended = False if unsigned else bus.append(ev)
    if unsigned:
        text = "the cancel could not be signed (%s)" % unsigned
    return {
        "outcome": "requested" if appended else "not-recorded",
        "job_id": job_id,
        "reason": text,
        "event": ev,
        "appended": appended,
        "bus": bus.bus_path(),
        "note": "requested, not cancelled: the runner emits job-cancelled after it acts "
                "(cancellation flows by pull — D-10)",
    }


# ----- sessions: the conductor half of CONTRACT §16.28 -----------------------


def session_spec_problems(spec):
    """Every problem with a session spec's WIRE SHAPE. `[]` means it may go on the bus.

    This is the session equivalent of `spec.validate`, and it is deliberately used **twice**:
    here, before the conductor appends anything, and again by `runner.handle_session_request`
    on the text it pulled back off the bus. One function, two call sites — because a spec that
    arrives by pull is remote text, and a runner that trusted the conductor's validation would
    be trusting a string that travelled (CONTRACT §16.16).

    Three rules carry real weight; the rest is types.

    * **`command` is an argv list, never a string.** `sessions.create` hands the elements to
      tmux `shlex.quote`d, and quoting each element is only sufficient because a bare string
      was refused upstream — tmux would otherwise pass it whole to `/bin/sh`, which turns a
      pulled spec into a command line somebody else wrote.
    * **`env` is refused outright.** A credential VALUE may not ride a spec, because the bus is
      append-only, federated, and replayed forever in front of anyone (CONTRACT §0 rule 5).
      `needs` carries NAMES; the runner resolves nothing into a session.
    * **Unknown keys are refused, not ignored.** This is what makes the `env` rule real rather
      than nominal: a spec carrying `environment`, `envs`, `ENV` or `Env` would sail straight
      past a check that only looked for the exact key `env`, and land its values in the session
      record and on the bus. Refusing the whole key space is the only version of that rule that
      cannot be spelled around.

    What is deliberately NOT checked here: whether `cwd` exists. That is a fact about the
    runner's filesystem, and the conductor's answer to it would be about the wrong machine —
    `sessions._spec_problems` asks it where the evidence is, at create time.
    """
    if not isinstance(spec, dict):
        return ["session spec must be a dict of %s, got %s (CONTRACT §16.16: a session spec "
                "is its own schema, not a JobSpec)"
                % (list(SESSION_SPEC_KEYS), type(spec).__name__)]
    problems = []
    for key in sorted(k for k in spec if k not in SESSION_SPEC_KEYS):
        # Substring, not equality: `env`, `envs`, `ENV`, `Env` and `environment` all get the
        # message that says WHY, and the plain unknown-key refusal covers everything else. Any
        # key here is refused either way — this branch only chooses which sentence a human
        # reads, so casting a wide net costs nothing and teaches more.
        if "env" in str(key).strip().lower():
            problems.append(
                "a session spec may not carry %r. Credential VALUES never travel in a spec: a "
                "spec arrives over the bus, and the bus is replayed forever in front of anyone "
                "(CONTRACT §0 rule 5). Name what is needed in `needs` and let the runner "
                "resolve it from runner.env (creds.py, §6)" % (key,))
        else:
            problems.append(
                "unknown session spec key %r: a session spec is exactly %s (CONTRACT §16.16). "
                "Unknown keys are refused rather than ignored, because a near-miss spelling of "
                "`env` would otherwise carry a credential value past the one rule that exists "
                "to stop it" % (key, list(SESSION_SPEC_KEYS)))

    kind = spec.get("kind", "pinned")
    if kind not in SESSION_KINDS:
        problems.append("kind must be one of %s, got %r" % (list(SESSION_KINDS), kind))

    # ABSENT is legal and means "claude" — the whole point of the ruling. A PRESENT value must
    # be one this fleet knows: refused, not coerced, because a session labelled with a harness
    # nobody runs is worse on a replayed-forever bus than a request that failed at the
    # conductor. Note "claude" itself is accepted here even though spec_dict() never emits it:
    # a spec can arrive from another writer, and rejecting the explicit spelling of the default
    # would be refusing something semantically identical to what we accept by omission.
    if "harness" in spec:
        harness = spec.get("harness")
        if harness not in HARNESSES:
            problems.append(
                "harness must be one of %s, got %r. Omit the key entirely for %r — absent "
                "means %r, which is what keeps every session that predates this field hashing "
                "as it always did (docs/HARNESS-PARITY-NOTES.md)"
                % (list(HARNESSES), harness, DEFAULT_HARNESS, DEFAULT_HARNESS))

    command = spec.get("command")
    if isinstance(command, str):
        problems.append(
            "command must be an argv list, never a string (got %r). A pulled spec is remote "
            "text: tmux hands a single string to /bin/sh, so accepting one would let whoever "
            "wrote the spec inject a command line" % (command,))
    elif command is not None:
        if not isinstance(command, (list, tuple)):
            problems.append("command must be a list of argv strings, not %s"
                            % type(command).__name__)
        elif not all(isinstance(a, str) and a for a in command):
            problems.append("every element of command must be a non-empty string")

    cwd = spec.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        problems.append("cwd must be a string when given, not %s" % type(cwd).__name__)

    labels = spec.get("labels")
    if labels is not None and not isinstance(labels, dict):
        problems.append("labels must be a dict of k=v strings")

    needs = spec.get("needs")
    if needs is not None:
        if not isinstance(needs, (list, tuple)):
            problems.append("needs must be a list of credential NAMES")
        elif not all(isinstance(n, str) and n for n in needs):
            problems.append("every element of needs must be a non-empty name")
    return problems


class SessionRequest(object):
    """A pre-placement session request: a spec, plus what placement and the runner need.

    The same separation `Request` makes for jobs, and for the same reason: the thing the operator
    wrote has no assignee, and something invalid that is passed around eventually gets emitted.

    **`selectors` and `requires` sit BESIDE the spec, never inside it.** §16.16 fixes a session
    spec at exactly five keys, and `sessions.create()` hashes the spec it was handed into
    `spec_sha256` — so a `requires` smuggled into the spec would change that hash, break the
    "what spec is this?" answer `tmux show-environment` gives on the box, and quietly widen a
    schema whose narrowness is the point. They ride as siblings on the request event instead:
    `selectors` is a conductor-side placement input, and `requires` is a list of probes the
    *runner* runs before it creates anything.
    """

    def __init__(self, name, kind="pinned", command=None, cwd="", labels=None,
                 needs=None, selectors=None, requires=None, harness=None):
        self.name = name
        self.kind = kind
        # None, not "claude": the difference between "nobody said" and "somebody said claude"
        # is what keeps an unspecified request hashing exactly as it did before this field
        # existed. spec_dict() is where that distinction is spent.
        self.harness = harness
        # Omitted containers become empty ones; anything that is neither None nor a container
        # is kept VERBATIM so the validator can name it. Normalizing a bad value here would
        # hide it — `list("claude -p hi")` is a perfectly good list of characters, which is
        # exactly how a refused string command would turn into an accepted one.
        if command is None:
            command = []
        if labels is None:
            labels = {}
        if needs is None:
            needs = []
        if selectors is None:
            selectors = {}
        if requires is None:
            requires = []
        self.command = list(command) if isinstance(command, (list, tuple)) else command
        self.cwd = cwd
        self.labels = dict(labels) if isinstance(labels, dict) else labels
        self.needs = list(needs) if isinstance(needs, (list, tuple)) else needs
        self.selectors = dict(selectors) if isinstance(selectors, dict) else selectors
        self.requires = list(requires) if isinstance(requires, (list, tuple)) else requires

    def spec_dict(self):
        """The wire form of the session spec — `SESSION_SPEC_KEYS`, nothing else.

        This dict is what lands under `sess.spec`, what the runner hands to `sessions.create`,
        and what both sides hash. One document, one hash, no reshaping in between.

        **`harness` is present only when it is not the default, and that is the whole design.**
        `sessions.create()` hashes this dict into `spec_sha256`, which `FABRIC_SPEC_SHA`
        correlation depends on. Emitting `"harness": "claude"` on every spec would change the
        hash of every session that existed before this field did — the trap named first in
        docs/HARNESS-PARITY-NOTES.md. Since the ruling is already "absent means claude",
        omitting the key IS that ruling written on the wire rather than a workaround for it:

          * an unspecified or claude session serializes byte-identically to before, so its
            hash is unchanged and no migration exists to get wrong;
          * only a codex session grows a sixth key, and every codex session is new.

        The rollout property this buys is worth stating: an OLD runner refuses unknown spec
        keys (`session_spec_problems`), so it would reject a spec carrying `harness`. Because
        claude specs never carry it, this change can be deployed across a mixed fleet with
        **zero effect** until someone actually requests a codex session — which is the
        difference between a coordinated rollout and a flag day.
        """
        spec = {
            "kind": self.kind,
            "command": list(self.command) if isinstance(self.command, (list, tuple))
                       else self.command,
            "cwd": self.cwd,
            "labels": dict(self.labels) if isinstance(self.labels, dict) else self.labels,
            "needs": list(self.needs) if isinstance(self.needs, (list, tuple)) else self.needs,
        }
        # Verbatim when set, including a bad value, so the validator names it rather than this
        # method silently normalizing it away — the same rule the containers above follow.
        if self.harness is not None and self.harness != DEFAULT_HARNESS:
            spec["harness"] = self.harness
        return spec

    def sha256(self):
        return ids.spec_sha256(self.spec_dict())

    def __repr__(self):
        return "SessionRequest(name=%r, selectors=%r)" % (self.name, self.selectors)


def session_request_problems(req):
    """Every problem with a session request. `[]` means it is placeable."""
    if not isinstance(req, SessionRequest):
        return ["not a session request: %s (build one with dispatch.SessionRequest)"
                % type(req).__name__]
    problems = []
    name = req.name
    if not isinstance(name, str) or not SESSION_NAME_RE.match(name):
        problems.append(
            "not a usable session name: %r. Letters, digits, '-' and '_' only, 1..64 chars — "
            "the name becomes a filename, a tmux target and part of the ssh line a human "
            "pastes into a shell, and tmux itself forbids '.' and ':'" % (name,))
    if not isinstance(req.selectors, dict):
        problems.append("selectors must be a dict of k=v strings, not %s"
                        % type(req.selectors).__name__)
    if not isinstance(req.requires, (list, tuple)):
        problems.append("requires must be a list of probe command strings, not %s"
                        % type(req.requires).__name__)
    elif not all(isinstance(p, str) and p.strip() for p in req.requires):
        problems.append("every requires entry must be a non-empty command string")
    problems.extend(session_spec_problems(req.spec_dict()))
    return problems


def _session_summary(spec):
    """One short human line for `msg` — the command, or the honest "an idle shell"."""
    command = spec.get("command") if isinstance(spec, dict) else None
    if isinstance(command, (list, tuple)) and command:
        text = _one_line(" ".join(str(a) for a in command))
        if len(text) > _MSG_LIMIT:
            text = text[:_MSG_LIMIT] + "..."
        return text
    return "an idle shell"


def session_requested_event(req, assignee):
    """The `session-requested` event for a placed request. The conductor's INTENT.

    Exactly the shape `job-queued` has: the conductor appends it to its **own** bus and the
    runner that is tailing acts on it. `assignee` is the whole of the addressing — `runner.for_me`
    checks the fingerprint first and the name only when it has no fingerprint of its own. This
    state is the ONLY one a runner acts on; the unplaceable case below is a different state
    entirely, so `assignee` is addressing here and never a flag that decides actionability.

    The spec rides verbatim under `sess.spec` so the runner can hand it straight to
    `sessions.create()`; `spec_sha256` rides beside it so both machines can say they are
    talking about the same document without re-deriving it from a reshaped copy.
    """
    spec = req.spec_dict()
    payload = {
        "assignee": dict(assignee),
        "spec": spec,
        "spec_sha256": ids.spec_sha256(spec),
        "kind": spec.get("kind"),
        "selectors": dict(req.selectors or {}),
        "requires": list(req.requires or []),
        "needs": list(spec.get("needs") or []),
        "requested_by": SOURCE,
    }
    msg = "session %s requested on %s: %s" % (req.name, assignee.get("name") or "?",
                                              _session_summary(spec))
    return events.session_event(events.SESSION_REQUEST_STATE, assignee.get("name") or UNPLACED,
                                req.name, payload, msg, SOURCE)


def _session_unassigned(req, considered_assignee, reason, eligible_count, inventory,
                        extra=None):
    """`session-unassigned` — a session request that will never run. D-20, applied to sessions.

    The exact counterpart of `placement.unassigned_event` for jobs, carrying the same three
    things for the same reason: the **reason**, the **selectors that could not be satisfied**
    (without them "unassigned" is a dead end for whoever reads it an hour later), and **who was
    considered** — every machine in the authoritative inventory, plus `eligible`, the count that
    passed the selectors.

    **Why this is its own state.** It rode `session-requested` once, made inert by the *absence*
    of the `assignee` key, and that was ruled against: `runner.handle_event` switches on `state`,
    so a state a runner has no branch for is inert by construction, whereas a missing key is one
    defaulted lookup away from being actionable. Jobs carry `job-unassigned` for precisely that
    reason and sessions now do too (`events.py`).

    A machine which *was* chosen and then refused — it does not hold a `needs:` name — is
    recorded under `considered_assignee`. Jobs spell that same fact `assignee` on
    `job-unassigned`; sessions keep the longer name because it says what actually happened, and
    because no key on this event should ever read as addressing.
    """
    spec = req.spec_dict()
    reason_line = _one_line(reason)
    considered = _considered(inventory)
    rendered = labels_mod.format_labels_for_msg(req.selectors or {}) or "(no selectors)"
    payload = {
        "outcome": "unassigned",
        "reason": reason_line,
        "spec": spec,
        "spec_sha256": ids.spec_sha256(spec),
        "kind": spec.get("kind"),
        "selectors": dict(req.selectors or {}),
        "requires": list(req.requires or []),
        "needs": list(spec.get("needs") or []),
        "requested_by": SOURCE,
        "eligible": int(eligible_count),
        "considered": considered,
    }
    if considered_assignee:
        payload["considered_assignee"] = dict(considered_assignee)
    ev = events.session_event(
        "session-unassigned", UNPLACED, req.name, payload,
        "session %s unassigned: %s [selectors %s]" % (req.name, reason_line, rendered), SOURCE)
    appended = bus.append(ev)
    result = {
        "outcome": "unassigned" if appended else "not-recorded",
        "name": req.name,
        "runner": "",
        "assignee": None,
        "considered_assignee": dict(considered_assignee) if considered_assignee else None,
        "reason": reason_line,
        "spec": None,
        "spec_sha256": "",
        "event": ev,
        "appended": appended,
        "bus": bus.bus_path(),
        "eligible": int(eligible_count),
        "considered": considered,
        "note": "",
    }
    if extra:
        result.update(extra)
    if not appended:
        result["reason"] = ("%s — AND the bus append failed (%s): the refusal is not recorded"
                            % (result["reason"], bus.bus_path()))
    return result


def place_session(req, inventory=None, needs_check=None):
    """Place a session request and record the outcome. The one door for session dispatch.

    The order mirrors `place()` step for step, because a second dispatch story is a second set
    of bugs:

    1. **Validate the request.** A malformed one raises `DispatchRefused` and nothing is
       recorded — it never became a session, so there is no absence to explain.
    2. **Choose from the authoritative inventory** (D-20, `placement.choose`): all selectors
       must match, deterministic first eligible.
    3. **No eligible runner → recorded, and stop.** Never silently dropped.
    4. **`needs:`**, deferred by default to the runner for exactly the reason
       `unverified_needs_check` gives — the conductor cannot know which credential NAMES a
       remote machine holds, and `/api/health` must not tell it.
    5. **`session-requested`** on the conductor's own bus, carrying the assignee.

    No auth gate: see the module docstring. Returns a result dict; raises only `DispatchRefused`.
    """
    problems = session_request_problems(req)
    if problems:
        raise DispatchRefused(problems)
    runner = runner_machine_problem()                 # F7
    if runner:
        raise DispatchRefused([runner])

    inv = labels_mod.read_inventory() if inventory is None else inventory
    eligible = placement.choose(req.selectors, inv)
    if not eligible:
        rendered = labels_mod.format_labels_for_msg(req.selectors or {}) or "(no selectors)"
        if not inv:
            reason = ("the authoritative inventory is empty (%s): no machine has been "
                      "verified and recorded, so nothing can be placed (D-20)"
                      % labels_mod.inventory_path())
        else:
            missing = placement.unknown_node(req.selectors, inv)
            reason = (("no runner named %s" % labels_mod.msg_token(missing)) if missing
                      else "no runner satisfies %s" % rendered)
        return _session_unassigned(req, None, reason, 0, inv)

    fingerprint, entry = eligible[0]
    assignee = {"name": str(entry.get("name") or ""), "fingerprint": str(fingerprint)}
    if not assignee["name"] or not assignee["fingerprint"].strip():
        # A fact about the operator's `runners` file, not about the request: an entry with no usable
        # name cannot address a runner, so this machine is unplaceable rather than the request
        # invalid. Same reading as `place()`'s "inventory entry cannot be bound into a spec".
        return _session_unassigned(
            req, None, "the chosen inventory entry has no usable name for fingerprint %r, so "
                       "no runner can be addressed (%s)" % (fingerprint,
                                                            labels_mod.inventory_path()),
            len(eligible), inv)

    check_needs = needs_check or unverified_needs_check
    needs_ok, missing, note = _needs_result(check_needs(list(req.needs or []), assignee))
    if not needs_ok:
        return _session_unassigned(
            req, assignee,
            "%s does not hold credential %s named in needs: (provision it in that runner's "
            "runner.env, mode 0600 — names only, never values)" % (assignee["name"], missing),
            len(eligible), inv, extra={"missing_credential": missing})

    ev = session_requested_event(req, assignee)
    unsigned = remotesig.sign_exec(ev)            # signed, or not requested (FIX-SCOPE item 2)
    appended = False if unsigned else bus.append(ev)
    spec = req.spec_dict()
    return {
        "outcome": "requested" if appended else "not-recorded",
        "name": req.name,
        "runner": assignee["name"],
        "assignee": dict(assignee),
        "considered_assignee": None,
        "reason": "" if appended else (("the session request could not be signed (%s): a runner refuses an unsigned "
                                        "request" % unsigned) if unsigned else
                                       ("bus append failed (%s): the runner tails the bus, so "
                                        "an unrecorded session was not requested"
                                        % bus.bus_path())),
        "spec": spec,
        "spec_sha256": ids.spec_sha256(spec),
        "event": ev,
        "appended": appended,
        "bus": bus.bus_path(),
        "eligible": len(eligible),
        "considered": _considered(inv),
        "note": _one_line(note),
        # "requested", never "started": the runner creates the tmux session on its next tail
        # and emits `session-started` itself. Claiming otherwise here would be a verdict about
        # another machine's tmux server, sourced from the one party that cannot see it.
        "subject": events.session_subject(assignee["name"], req.name),
    }


def request_session(name, kind="pinned", command=None, cwd="", labels=None, needs=None,
                    selectors=None, requires=None, inventory=None, needs_check=None,
                    harness=None):
    """Build a session request and place it. The convenience door the CLI uses.

    Mirrors `post()` for jobs. Keyword-only in practice for the same reason: a positional call
    site would swap `command` and `cwd` the first time somebody reordered them.

    `harness` defaults to None rather than "claude" all the way down this path, so a caller
    that never heard of the field produces the same spec — and the same `spec_sha256` — as it
    did before the field existed. See `SessionRequest.spec_dict()`.
    """
    req = SessionRequest(name=name, kind=kind, command=command, cwd=cwd, labels=labels,
                         needs=needs, selectors=selectors, requires=requires, harness=harness)
    return place_session(req, inventory=inventory, needs_check=needs_check)
