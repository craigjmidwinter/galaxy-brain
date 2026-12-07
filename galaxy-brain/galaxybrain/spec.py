"""The job spec — the one document a dispatch is, and the only place it is judged.

A spec is a plain dict on the bus (PROPOSALS §1.2: it rides `job-queued` under the `job`
key), so this module is deliberately a validator with a thin object around it rather than a
schema framework. Three properties are load-bearing and everything else here serves them:

1. **`ref` is a full 40-hex commit sha, never a branch.** D-18's job template asserts
   "checked-out commit == spec ref". If a branch were allowed, the runner would resolve the
   branch, check out whatever it pointed at, and then compare that to itself — a tautology
   that passes while proving nothing about what was dispatched. A sha makes the assertion an
   actual identity between what the operator posted and what ran.
2. **`parse()` reports EVERY problem, not the first.** The spec author is often on the far
   side of a network round-trip (a conductor posting to a runner, a human editing YAML at
   3am). One-error-at-a-time turns a five-field mistake into five round-trips, which is how
   people stop validating and start guessing.
3. **`needs` carries credential NAMES, never values** (CONTRACT §0.5). The bus is
   append-only and replayed forever in front of anyone, so a value that lands here is a
   permanent disclosure. The name charset is enforced hard, and the error message for a bad
   `needs` entry **does not echo the offending text** — a validation error is itself
   something a caller may put in `msg` on the bus, and echoing a leaked value there would
   turn the check into the leak.

Authorization is a wall, not a policy (CONTRACT §4.1): `requester` must be `"conductor"`.
OQ4 (sessions-as-requesters) is unanswered, so there is no flag, no allowlist and no
disabled branch here that could be flipped on by someone who mistook silence for intent.

Division of labour inside this file: the constructor **never raises** — it normalizes what it
can and leaves anything odd untouched so it can be described; `validate()` describes
everything wrong; `parse()` is the single door that refuses. That split is why the same
problem text appears whether a caller checked first or just called `parse`.
"""
from __future__ import annotations

import hashlib
import json
import re

SPEC_VERSION = 1

#: Every key a spec may carry. An unknown key is refused rather than ignored: `timeout` for
#: `timeout_s` would otherwise take the default silently, and the spec is hashed into the
#: claim record (`ids.spec_sha256`), so an ignored key is a difference nobody can see.
SPEC_KEYS = ("version", "job_id", "requester", "assignee", "repo", "ref", "prompt",
             "prompt_file", "command", "selectors", "requires", "needs", "artifact",
             "timeout_s", "restart", "agent")

#: A BUS-ONLY key (DESIGN-job-queued-argv-cap-2026-11-27). A COMMAND job whose argv is large
#: rides `job-queued` with its `command` replaced by `command_ref` — `{sha256, bytes, head}` —
#: and the argv itself in a content-addressed body the runner fetches and verifies
#: (`dispatch.write_job_body`, `GET /api/job-bodies/<digest>`). It is deliberately NOT in
#: `SPEC_KEYS`: `to_dict()` (the hash input, CONTRACT §16.5) never carries it, so the claim's
#: `spec_sha256` is the hash of the FULL spec on both machines, and `parse`/`validate` still
#: refuse it as an unknown key. Only `split_queued`, which reads a job-queued payload, admits it.
COMMAND_REF = "command_ref"

#: An argv whose JSON body is OVER this many bytes is moved off the bus. Measured over 9,291
#: job-queued lines: p50 1.2 KB, p99 21.8 KB. The body is `command_body(argv)` — compact JSON,
#: UTF-8 — so the threshold, the stored file and `command_ref.bytes` are one number.
ARGV_INLINE_MAX = 4096

#: How much of the body stays on the bus, for a human scanning rows. Cut on a UTF-8 boundary.
COMMAND_REF_HEAD_MAX = 512

#: The largest body a conductor stores, serves, or a runner accepts. 1 MiB — past Linux's
#: practical argv limits already, so a larger argv could not have run anyway.
JOB_BODY_MAX_BYTES = 1 << 20

#: A body's name: a lowercase sha256. Also the only shape the job-bodies route will turn into a
#: filename, so it is the path-traversal guard too.
SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")   # \Z: "$" also matches before a trailing newline

_REF_KEYS = ("sha256", "bytes", "head")

#: The only requester phase 1 accepts. See the module docstring; do not widen this.
CONDUCTOR = "conductor"

#: A job's `requester` is the conductor (unbounded, as it always was) OR a session subject
#: `fsession/<runner>/<name>` — the narrow OQ4 amendment (see docs/notes/PROPOSALS-ADMISSION-ENVELOPE.md).
#: THIS IS A FORMAT CHECK ONLY. Whether a session subject is AUTHORISED to post — and bounded to
#: which operations and budget — is the admission envelope's job (`galaxybrain/envelope.py`),
#: enforced at post time, not here. `spec.parse` refusing a malformed requester and the envelope
#: refusing an unauthorised one are two separate gates on purpose. On a single-UID deployment the
#: envelope is a cooperative bound + audit, not a boundary — the wall being wider does not change
#: what a same-UID process could already do; it makes an HONEST session's posts expressible and
#: attributable.
SESSION_REQUESTER_RE = re.compile(r"^fsession/[^/\s]+/[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def is_valid_requester(value):
    return value == CONDUCTOR or bool(
        isinstance(value, str) and SESSION_REQUESTER_RE.match(value))

#: Phase 1 ships `restart: never` only (D-10: at-most-one attempt). Durable attempt ids are
#: what a real restart policy would need, and they are explicitly deferred.
RESTART_POLICIES = ("never",)

SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
SHA_LOWER_RE = re.compile(r"^[0-9a-f]{40}$")

#: Credential names, per CONTRACT §4.1. Upper snake, leading letter: the shape of an
#: environment variable name, which is exactly what these become in `creds.env_for`.
NEEDS_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

#: Selector/label keys. Kept narrow because the inventory file encodes labels as
#: `k=v,k=v` on one whitespace-separated line (CONTRACT §2), and a key containing `=`,
#: `,` or a space could never round-trip through that file.
LABEL_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
LABEL_VALUE_RE = re.compile(r"^[^\s,=]+$")

MAX_TIMEOUT_S = 86400
MIN_TIMEOUT_S = 1

_ECHO_LIMIT = 80


#: `job-refused` reasons for a body that cannot stand in for its ref (a maintainer's CONTRACT list).
#: The runner adds `body-missing` and `body-fetch-failed` for the two ways a body never arrives.
BODY_OVER_CAP = "body-over-cap"
BODY_BYTES_MISMATCH = "body-bytes-mismatch"
BODY_SHA_MISMATCH = "body-sha-mismatch"
BODY_HEAD_MISMATCH = "body-head-mismatch"
BODY_NOT_ARGV = "body-not-argv"
BODY_REASONS = (BODY_OVER_CAP, BODY_BYTES_MISMATCH, BODY_SHA_MISMATCH, BODY_HEAD_MISMATCH,
                BODY_NOT_ARGV)


class CommandBodyError(Exception):
    """A job body that cannot stand in for a `command_ref`. `.reason` is one of `BODY_REASONS`.

    Raised by `check_command_body`; the runner turns it into `job-refused` naming the reason. It
    is never retried and never run with a partial argv: a body that does not hash to the ref is
    not the job that was dispatched.
    """

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        Exception.__init__(self, "%s: %s" % (reason, detail) if detail else reason)


class SpecError(Exception):
    """Refusal to accept a spec, carrying *all* of its problems.

    `.problems` is the list; `str()` is the same list one per line, because the caller is
    usually about to print it or put it in a `job-refused` `msg`.
    """

    def __init__(self, problems):
        self.problems = list(problems or [])
        Exception.__init__(self, "; ".join(self.problems) or "invalid spec")

    def __str__(self):
        return "\n".join(self.problems) or "invalid spec"


def _echo(value):
    """A short, single-line rendering of a bad value for an error message.

    Truncated and newline-stripped because error strings become one-line bus `msg`s
    (events.py: "`msg` is one human line"). Never used for `needs` entries.
    """
    text = value if isinstance(value, str) else repr(value)
    text = text.replace("\n", " ").replace("\r", " ")
    if len(text) > _ECHO_LIMIT:
        text = text[:_ECHO_LIMIT] + "..."
    return text


def _text(value):
    """Strip a string; leave anything else exactly as it came.

    Non-strings are deliberately NOT coerced: `validate` has to be able to say "repo must be
    a string", and a coercing constructor would have already destroyed the evidence.
    """
    return value.strip() if isinstance(value, str) else value


def _norm_ref(value):
    """Lowercase a 40-hex ref, leave everything else alone.

    Git prints shas lowercase, and D-18 compares the checked-out sha to this field with a
    string comparison. An uppercase-but-correct sha would fail that comparison and be
    reported as a checkout mismatch, which is a wrong explanation of a right state. Done in
    the constructor rather than in `from_dict` so a directly-built JobSpec behaves the same.
    """
    value = _text(value)
    if isinstance(value, str) and SHA_RE.match(value):
        return value.lower()
    return value


class JobSpec(object):
    """A job spec. Plain object, no dataclass — it is a record, not a behaviour.

    The constructor never raises and never rejects: it normalizes (strip, ref case, container
    copies) so that two callers who built the same spec by different routes hash identically
    under `ids.spec_sha256`, and leaves malformed values intact so `validate` can name them.
    """

    def __init__(self, job_id="", requester="", assignee=None, repo="", ref="",
                 prompt="", prompt_file="", command=None, selectors=None, requires=None,
                 needs=None, artifact="", timeout_s=0, restart="never",
                 agent="", version=SPEC_VERSION):
        self.version = version
        self.job_id = _text(job_id)
        self.requester = _text(requester)
        self.assignee = dict(assignee) if isinstance(assignee, dict) else assignee
        self.repo = _text(repo)
        self.ref = _norm_ref(ref)
        # `prompt` keeps its interior whitespace: it is a prompt, and indentation inside a
        # heredoc-style prompt is content. Only surrounding blank lines are trimmed.
        self.prompt = prompt.strip("\n") if isinstance(prompt, str) else prompt
        self.prompt_file = _text(prompt_file)
        # A COMMAND job carries an argv list here instead of a prompt: the runner spawns it
        # directly (a test suite, a build) and no agent auth is needed. Kept verbatim so
        # `validate` can describe a bad value; never coerced from a string (that would be the
        # shell-injection door `_validate_prompt` closes).
        self.command = list(command) if isinstance(command, (list, tuple)) else command
        self.selectors = dict(selectors) if isinstance(selectors, dict) else selectors
        self.requires = list(requires) if isinstance(requires, (list, tuple)) else requires
        self.needs = list(needs) if isinstance(needs, (list, tuple)) else needs
        self.artifact = _text(artifact)
        # timeout_s: 0 is the "absent" value and is invalid. There is deliberately no usable
        # default — an unbounded job is the eight-minute-hang failure mode with no ceiling.
        self.timeout_s = timeout_s
        self.restart = _text(restart)
        # `agent` names WHICH agent kind runs a prompt job (claude, codex, ...). "" means the
        # default (claude), so every spec written before agent-agnosticism keeps its exact
        # meaning and hash-shape stays stable. It is meaningless on a COMMAND job — that already
        # names its own argv — and `_validate_prompt` refuses it there rather than ignoring it.
        self.agent = _text(agent)

    # ----- serialization -----------------------------------------------------

    @classmethod
    def from_dict(cls, obj):
        """Build from a plain dict, taking only known keys.

        Unknown keys are NOT this function's business — `validate`/`parse` report them. A
        non-dict is the one thing that cannot be described field by field, so it raises the
        single honest problem instead of manufacturing thirteen.
        """
        if not isinstance(obj, dict):
            raise SpecError(["spec must be a JSON object, got %s" % type(obj).__name__])
        kw = {}
        for key in SPEC_KEYS:
            if key in obj:
                kw[key] = obj[key]
        return cls(**kw)

    def is_command(self):
        """True when this is a COMMAND job — it runs a declared argv, not `claude`.

        Command jobs run a test suite / build / render via the runner's spawn path and
        need no agent auth. `_validate_prompt` guarantees a command is a non-empty argv list
        (never a shell string) and that exactly one of prompt/prompt_file/command is set.
        """
        return isinstance(self.command, (list, tuple)) and len(self.command) > 0

    def to_dict(self):
        """The wire form: exactly `SPEC_KEYS`, every key present.

        Every key always present (empty rather than omitted) for the same reason events.py
        keeps all base keys: an absent key is a different shape from an empty one, and
        `spec_sha256` must be stable across the two machines that compute it.
        """
        return {
            "version": self.version,
            "job_id": self.job_id,
            "requester": self.requester,
            "assignee": dict(self.assignee) if isinstance(self.assignee, dict) else self.assignee,
            "repo": self.repo,
            "ref": self.ref,
            "prompt": self.prompt,
            "prompt_file": self.prompt_file,
            "command": list(self.command) if isinstance(self.command, list) else self.command,
            "selectors": dict(self.selectors) if isinstance(self.selectors, dict) else self.selectors,
            "requires": list(self.requires) if isinstance(self.requires, list) else self.requires,
            "needs": list(self.needs) if isinstance(self.needs, list) else self.needs,
            "artifact": self.artifact,
            "timeout_s": self.timeout_s,
            "restart": self.restart,
            "agent": self.agent,
        }

    def sha256(self):
        """`ids.spec_sha256` of this spec's wire form — what the claim record records.

        Imported lazily so `spec.py` stays importable by anything that only wants to
        validate; the claim path is the one that needs the hash.
        """
        from .ids import spec_sha256
        return spec_sha256(self.to_dict())

    def __repr__(self):
        return "JobSpec(job_id=%r, assignee=%r, ref=%r)" % (
            self.job_id, self.assignee, self.ref)


def _coerce(spec):
    """(JobSpec, extra_problems) for either a JobSpec or a raw dict.

    A dict route also gets the unknown-key check, so `validate(d)` and `parse(d)` agree with
    each other and with `validate(JobSpec)` about everything a JobSpec can express.
    """
    if isinstance(spec, JobSpec):
        return spec, []
    if isinstance(spec, dict):
        problems = []
        for key in sorted(spec.keys()):
            if key == COMMAND_REF:
                problems.append("unknown key: command_ref (it is accepted only on a job-queued "
                                "bus payload, through spec.split_queued; submit a plain "
                                "`command` argv)")
            elif key not in SPEC_KEYS:
                problems.append("unknown key: %s (typos are refused, not ignored: the spec "
                                "is hashed into the claim record)" % _echo(key))
        return JobSpec.from_dict(spec), problems
    raise SpecError(["spec must be a JobSpec or a JSON object, got %s"
                     % type(spec).__name__])


def validate(spec):
    """Every problem with `spec`, as human-readable lines. `[]` means acceptable.

    "Acceptable" is a statement about shape and authorization only. Whether the repo exists,
    the sha is reachable, the runner holds the credentials, or the probes pass are all
    questions answered elsewhere and later — placement (`placement.validate_assignee`), the
    runner's pre-claim probes (`labels.run_probes`), and `creds.env_for`.
    """
    from .ids import is_job_id

    spec, problems = _coerce(spec)

    # Checked here rather than on the dict route alone, so a directly-constructed JobSpec
    # from a future version is refused too. A spec from another version is refused, never
    # best-effort parsed: the fields it disagrees about are exactly the ones we cannot guess.
    if spec.version != SPEC_VERSION:
        problems.append("version must be %d, got %s" % (SPEC_VERSION, _echo(spec.version)))

    if not isinstance(spec.job_id, str) or not is_job_id(spec.job_id):
        problems.append("job_id must be <yyyymmdd>-<hhmmss>-<6 hex>, got %s"
                        % _echo(spec.job_id))

    # Requester FORMAT gate (the narrow OQ4 amendment): `conductor` or a session subject.
    # Authorisation of a session requester is the admission envelope's job at post time, not
    # here — see SESSION_REQUESTER_RE above and docs/notes/PROPOSALS-ADMISSION-ENVELOPE.md.
    if not is_valid_requester(spec.requester):
        problems.append("requester must be %r or a session subject fsession/<runner>/<name>, "
                        "got %s" % (CONDUCTOR, _echo(spec.requester)))

    problems.extend(_validate_assignee_field(spec.assignee))

    if not isinstance(spec.repo, str) or not spec.repo:
        problems.append("repo must be a non-empty string, got %s" % _echo(spec.repo))
    elif "\x00" in spec.repo or "\n" in spec.repo:
        problems.append("repo must be one line with no NUL")
    elif _repo_has_userinfo(spec.repo):
        # THE GOVERNING INVARIANT, ENFORCED WHERE IT WAS LEAKING (PROPOSALS §2.3):
        #   the bus can be replayed forever, in front of anyone, so nothing that would matter
        #   if it were is ever written to it.
        # `repo` is copied verbatim into the `job-queued` payload, and a URL of the form
        # https://user:token@host/org/repo.git carries a credential in its userinfo field. That
        # is an append-only, federated, forever-replayed secret with no revocation story — the
        # exact failure PLAN §4 risk 4 is about — and it can reappear a second time inside
        # git's stderr in `job-failed.detail`. `needs:` exists precisely so credentials travel
        # as NAMES; a URL is not an exemption from that.
        # The message must not echo the URL, for the same reason the rule exists.
        problems.append(
            "repo must not embed credentials: the URL carries a userinfo field "
            "(scheme://USER:SECRET@host/...), and `repo` is written verbatim to the bus, "
            "which is append-only and replayed forever. Use an ssh remote with a deploy key, "
            "or name the credential in `needs:` — values never ride the bus (PROPOSALS §2.3)")

    if not isinstance(spec.ref, str) or not SHA_LOWER_RE.match(spec.ref or ""):
        problems.append(
            "ref must be a full 40-hex commit sha, not a branch or tag, got %s "
            "(a branch makes D-18's 'checked-out commit == spec ref' a tautology)"
            % _echo(spec.ref))

    problems.extend(_validate_prompt(spec))

    problems.extend(_validate_selectors(spec.selectors))
    problems.extend(_validate_requires(spec.requires))
    problems.extend(_validate_needs(spec.needs))
    problems.extend(_validate_artifact(spec.artifact))

    # bool is an int subclass in Python; `timeout_s: true` must not read as 1 second.
    if isinstance(spec.timeout_s, bool) or not isinstance(spec.timeout_s, int):
        problems.append("timeout_s must be an int number of seconds, got %s"
                        % _echo(spec.timeout_s))
    elif not (MIN_TIMEOUT_S <= spec.timeout_s <= MAX_TIMEOUT_S):
        problems.append("timeout_s must be in %d..%d, got %s"
                        % (MIN_TIMEOUT_S, MAX_TIMEOUT_S, _echo(spec.timeout_s)))

    if spec.restart not in RESTART_POLICIES:
        problems.append("restart must be one of %s in phase 1 (D-10: at-most-one attempt), "
                        "got %s" % (list(RESTART_POLICIES), _echo(spec.restart)))

    return problems


def _repo_has_userinfo(repo):
    """True when a repo URL embeds credentials in its userinfo field.

    Matches `scheme://user@host` and `scheme://user:secret@host`. Deliberately does NOT match
    scp-style `git@github.com:org/repo.git`, which is the normal, correct way to name an ssh
    remote and carries a username, not a secret — refusing it would push people toward the
    https-with-token form this check exists to stop.

    Only the first `@` before the first `/` of the authority counts: a path may legitimately
    contain `@` (a tag, a scoped package), and treating that as userinfo would refuse valid
    repos, which is how a security check gets disabled.
    """
    if not isinstance(repo, str) or "://" not in repo:
        return False
    authority = repo.split("://", 1)[1].split("/", 1)[0]
    return "@" in authority


def _validate_assignee_field(assignee):
    """`assignee` is `{"name","fingerprint"}` and both halves matter.

    The fingerprint is the identity D-20's inventory is keyed by; the name is what a human
    reads on the bus. Both are checked here for shape only — whether the fingerprint is in
    the operator-verified inventory, and whether that machine satisfies the selectors, is
    `placement.validate_assignee`'s question.
    """
    problems = []
    if not isinstance(assignee, dict):
        return ["assignee must be an object with name and fingerprint, got %s"
                % _echo(assignee)]
    for key in ("name", "fingerprint"):
        value = assignee.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append("assignee.%s must be a non-empty string, got %s"
                            % (key, _echo(value)))
        elif len(value.split()) != 1:
            # The inventory file is whitespace-delimited (`<fingerprint> <name> <labels>`),
            # so a value with a space in it could never be looked up again from that file.
            problems.append("assignee.%s must contain no whitespace (the inventory file is "
                            "whitespace-delimited), got %s" % (key, _echo(value)))
    extra = [k for k in sorted(assignee.keys()) if k not in ("name", "fingerprint")]
    if extra:
        problems.append("assignee has unknown keys: %s" % _echo(", ".join(extra)))
    return problems


def _validate_prompt(spec):
    """Exactly one of `prompt` / `prompt_file` / `command` — an agent job or a command job.

    Agent jobs run `claude -p <prompt|prompt_file>`; a COMMAND job runs a declared argv list
    (a test suite, a build, a render) with no agent auth. `command` is an argv list, never a
    shell string — accepting a string would be a command-injection path through a pulled
    spec. `prompt_file` stays inside the worktree, on purpose.

    `prompt_file` is relative to the job's worktree, on purpose. An absolute path would make
    the spec unreproducible (it names a location on one machine) and — worse — would let a
    spec read any file the runner user can read into an agent's prompt, which includes
    `~/.claude/.credentials.json`. That is a credential-exfiltration path through a field
    that looks like a convenience, so it is closed here rather than in the runner.
    """
    problems = []
    prompt = spec.prompt
    prompt_file = spec.prompt_file
    command = spec.command
    if prompt is not None and not isinstance(prompt, str):
        problems.append("prompt must be a string, got %s" % _echo(prompt))
        prompt = ""
    if prompt_file is not None and not isinstance(prompt_file, str):
        problems.append("prompt_file must be a string, got %s" % _echo(prompt_file))
        prompt_file = ""
    has_prompt = bool((prompt or "").strip())
    has_file = bool((prompt_file or "").strip())
    # A COMMAND job carries an argv LIST, never a shell string: a string would let a pulled spec
    # inject a command line through /bin/sh, the same door `sessions._spec_problems` closes.
    has_command = False
    if command is not None:
        if isinstance(command, str):
            problems.append("command must be an argv list of strings, not a single string: a "
                            "string would be split by a shell and let a pulled spec inject a "
                            "command line (got a %d-char string)" % len(command))
        elif not isinstance(command, (list, tuple)):
            problems.append("command must be a list of argv strings, got %s" % _echo(command))
        elif not command:
            problems.append("command must be a non-empty argv list when set")
        elif not all(isinstance(a, str) and a for a in command):
            problems.append("every element of command must be a non-empty string")
        else:
            has_command = True
    set_count = (1 if has_prompt else 0) + (1 if has_file else 0) + (1 if has_command else 0)
    if set_count > 1:
        problems.append("exactly one of prompt / prompt_file / command may be set; %d are"
                        % set_count)
    elif set_count == 0:
        problems.append("exactly one of prompt / prompt_file / command must be set; none is "
                        "(a prompt runs an agent, a command runs a declared argv)")
    if has_file:
        problems.extend(_relative_path_problems("prompt_file", prompt_file))
    problems.extend(_validate_agent(spec, has_command))
    return problems


def _validate_agent(spec, has_command):
    """`agent` names which agent kind runs a PROMPT job; "" is the default (claude).

    Two rules, both refusals rather than silent coercions:

    * an `agent` on a COMMAND job is a spec confusion — a command already names its own argv and
      runs under no agent — so it is refused, not ignored, lest a reader think the argv will be
      handed to that agent.
    * an unknown kind is refused by name, listing what this runner knows. The registry
      (`galaxybrain/agents.py`) is imported lazily so `spec` stays importable by anything that
      only validates shape, exactly as `ids` is.
    """
    agent = getattr(spec, "agent", "") or ""
    if not agent:
        return []                                    # "" -> claude, the pre-agnostic meaning
    if not isinstance(agent, str):
        return ["agent must be a string, got %s" % _echo(agent)]
    if has_command:
        return ["agent (%r) may not be set on a command job: a command already names its own "
                "argv and runs under no agent. Drop `agent`, or make this a prompt job." % agent]
    from . import agents as agents_mod
    if not agents_mod.known(agent):
        return ["unknown agent kind %r; this runner knows %s" % (agent, agents_mod.kinds())]
    return []


def _relative_path_problems(field, value):
    """A path that must stay inside the worktree: relative, no `..`, no drive letter.

    Shared by `artifact` and `prompt_file` because the containment argument is identical:
    the worktree is the only directory a job is entitled to, and a path that escapes it
    escapes D-14's standing law that jobs work in worktrees.
    """
    problems = []
    if not value:
        return ["%s must be a non-empty relative path" % field]
    if "\x00" in value:
        return ["%s must not contain NUL" % field]
    if value.startswith("/") or value.startswith("\\"):
        problems.append("%s must be relative to the worktree, not absolute: %s"
                        % (field, _echo(value)))
    if re.match(r"^[A-Za-z]:", value):
        # D-20 names a Windows runner; `C:\out` is absolute there and would pass a naive
        # leading-slash check.
        problems.append("%s must be relative, not a drive-letter path: %s"
                        % (field, _echo(value)))
    parts = re.split(r"[/\\]", value)
    if ".." in parts:
        problems.append("%s must not contain a '..' component: %s" % (field, _echo(value)))
    if value.endswith("/") or value.endswith("\\"):
        problems.append("%s must name a file, not a directory (it is hashed after the run): "
                        "%s" % (field, _echo(value)))
    return problems


def _validate_selectors(selectors):
    """Selectors are exact `key=value` string pairs and nothing cleverer.

    No ranges, no globs, no `>=`. D-20's labels are coarse on purpose (`os=`, `docker=`,
    `gpu=`, `premiere=`); the moment a selector language can express "gpu >= 8GB" the label
    file becomes a hardware manifest that has to be re-verified by hand on every machine
    forever. Capability questions belong in `requires:` probes, which ask the machine.

    JSON booleans are refused rather than coerced: `docker: true` and `docker: "true"` would
    otherwise be two spellings that `matches()` has to guess between.
    """
    if not isinstance(selectors, dict):
        return ["selectors must be an object of key=value strings, got %s" % _echo(selectors)]
    problems = []
    for key in sorted(selectors.keys()):
        value = selectors[key]
        if not isinstance(key, str) or not LABEL_KEY_RE.match(key or ""):
            problems.append("selector key must match %s, got %s"
                            % (LABEL_KEY_RE.pattern, _echo(key)))
        if not isinstance(value, str):
            problems.append("selector %s must be a string (quote it; booleans and numbers "
                            "are refused so matching stays exact), got %s"
                            % (_echo(key), _echo(value)))
        elif not LABEL_VALUE_RE.match(value):
            problems.append("selector %s value must be non-empty with no whitespace, ',' or "
                            "'=' (the inventory encodes labels as k=v,k=v), got %s"
                            % (_echo(key), _echo(value)))
    return problems


def _validate_requires(requires):
    """`requires` is a list of shell probes, each of which must exit 0 before the claim.

    PROPOSALS §2.4, measured: host-a satisfies `os=linux` and has no `stockfish`. Labels
    cannot express "has stockfish" and should not learn to; the probe asks the machine
    instead, and a failure becomes `job-refused` naming the probe rather than a crash eight
    minutes into a run.

    Probes are single-line because the failing probe's text is what gets reported in a
    one-line bus `msg`.
    """
    if not isinstance(requires, list):
        return ["requires must be a list of shell commands, got %s" % _echo(requires)]
    problems = []
    for i, item in enumerate(requires):
        if not isinstance(item, str) or not item.strip():
            problems.append("requires[%d] must be a non-empty shell command, got %s"
                            % (i, _echo(item)))
        elif "\n" in item or "\r" in item or "\x00" in item:
            problems.append("requires[%d] must be a single line (the failing probe is "
                            "reported in a one-line bus msg)" % i)
    return problems


def _validate_needs(needs):
    """`needs` entries are credential NAMES. This check is a disclosure boundary.

    A value where a name belongs is a secret on an append-only bus that is replayed forever
    (CONTRACT §0.5). So: the charset is enforced with no exceptions, and **the offending
    text is never echoed** — a validation problem is itself a candidate for a bus `msg`, and
    an error that quoted the bad entry would publish the very thing the check exists to
    keep off the bus. The index is enough to fix it.
    """
    if not isinstance(needs, list):
        return ["needs must be a list of credential NAMES (never values)"]
    problems = []
    seen = set()
    for i, item in enumerate(needs):
        if not isinstance(item, str) or not NEEDS_RE.match(item or ""):
            problems.append(
                "needs[%d] must match %s — a credential NAME, never a value. The offending "
                "text is not echoed here on purpose: this error can reach the bus."
                % (i, NEEDS_RE.pattern))
            continue
        if item in seen:
            problems.append("needs[%d] duplicates an earlier name (%s)" % (i, item))
        seen.add(item)
    return problems


def _validate_artifact(artifact):
    """The relative path the job must produce — required, contained, hashable.

    Required because a job with no declared output cannot be checked: D-18's job template
    ends by hashing the artifact, and "it printed something plausible" is exactly the
    evidence the acceptance templates exist to refuse.
    """
    if not isinstance(artifact, str):
        return ["artifact must be a relative path string, got %s" % _echo(artifact)]
    return _relative_path_problems("artifact", artifact)


# ----- command_ref: a large argv, moved off the bus ---------------------------


def command_body(argv):
    """THE canonical encoding of an argv: `B = json.dumps(argv, ensure_ascii=True,
    separators=(",", ":")).encode()` (review C1).

    One serialisation, used for the threshold, the stored file, `bytes`, the sha256 and `head`,
    so dispatch, the runner and the route agree byte for byte. `ensure_ascii=True` makes B pure
    ASCII, so `head = B[:512]` never splits a character. The runner hashes the bytes AS READ,
    before parsing them, so a body re-serialised with other spacing or escaping is refused.
    """
    return json.dumps(list(argv), ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _utf8_head(raw, limit=COMMAND_REF_HEAD_MAX):
    """At most `limit` bytes of `raw`, as text. B is ASCII (C1), so this is `B[:limit]`; the
    boundary cut is kept only so a non-canonical caller can never produce invalid text."""
    cut = raw[:limit]
    # Drop continuation bytes (10xxxxxx) and the lead byte they belong to, at most 3 back.
    for _ in range(4):
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return cut.decode("utf-8", "ignore")


def should_elide(command):
    """True when `command` is an argv whose body is over `ARGV_INLINE_MAX` bytes."""
    if not isinstance(command, (list, tuple)) or not command:
        return False
    return len(command_body(command)) > ARGV_INLINE_MAX


def command_ref_for(argv):
    """`(ref, body)` for an argv: the bus-side description and the bytes to store."""
    body = command_body(argv)
    ref = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
           "head": _utf8_head(body)}
    return ref, body


def command_ref_problems(ref):
    """Every problem with a `command_ref` value's SHAPE. `[]` means well-formed.

    Shape only, and judged before anything is fetched: a sha that is not 64 lowercase hex is
    never turned into a URL or a filename, and a `bytes` over the cap is refused before a byte
    is read.
    """
    if not isinstance(ref, dict):
        return ["command_ref must be an object {sha256, bytes, head}, got %s" % _echo(ref)]
    problems = []
    extra = [k for k in sorted(ref.keys()) if k not in _REF_KEYS]
    if extra:
        problems.append("command_ref has unknown keys: %s" % _echo(", ".join(map(str, extra))))
    digest = ref.get("sha256")
    if not isinstance(digest, str) or not SHA256_RE.match(digest):
        problems.append("command_ref.sha256 must be 64 lowercase hex, got %s" % _echo(digest))
    size = ref.get("bytes")
    if isinstance(size, bool) or not isinstance(size, int):
        problems.append("command_ref.bytes must be an int, got %s" % _echo(size))
    elif not (1 <= size <= JOB_BODY_MAX_BYTES):
        problems.append("command_ref.bytes must be in 1..%d, got %d"
                        % (JOB_BODY_MAX_BYTES, size))
    head = ref.get("head")
    if not isinstance(head, str):
        problems.append("command_ref.head must be a string, got %s" % _echo(head))
    elif len(head.encode("utf-8")) > COMMAND_REF_HEAD_MAX:
        problems.append("command_ref.head must be at most %d bytes, got %d"
                        % (COMMAND_REF_HEAD_MAX, len(head.encode("utf-8"))))
    return problems


def split_queued(payload):
    """The `command_ref` of a job-queued payload, or None for an ordinary (full) spec.

    The ONE door that admits `command_ref`. An old line with a full `command` — or any prompt
    job — returns None and is parsed exactly as before. A line with a ref is judged here as
    completely as `parse` would judge it: the ref's shape, no `command` beside it, unknown keys
    refused, and every other field through `validate` with the ref standing in for the argv.
    Raises `SpecError` with every problem. The caller fetches the body, then
    `check_command_body` and `rebuild_queued`, then `parse`s the full spec.
    """
    if not isinstance(payload, dict) or COMMAND_REF not in payload:
        return None
    ref = payload.get(COMMAND_REF)
    problems = list(command_ref_problems(ref))
    if "command" in payload:
        # Security review N7: "exactly one" means ABSENT, not an empty list beside the ref. Dispatch
        # deletes `command` when it elides (dispatch.queued_event), so a line carrying any
        # `command` key next to `command_ref` was not written by this code.
        problems.append("a job-queued payload carries both command and command_ref; exactly "
                        "one is the argv, so command must be absent")
    stub = dict(payload)
    del stub[COMMAND_REF]
    # A stand-in argv so `validate` judges everything else (prompt xor, ref, needs...) on the
    # same rules a full spec meets. It never leaves this function.
    stub["command"] = ["<command_ref>"]
    problems.extend(_coerce(stub)[1])
    problems.extend(validate(stub))
    if problems:
        raise SpecError(problems)
    return ref


def check_command_body(ref, raw):
    """The argv a fetched body holds, after proving it IS the body `ref` names.

    Order matters: the cap first (a body over it is not hashed), then the byte count, then the
    sha256 over the bytes AS READ (before any parse — C1), then the head as a prefix (a head
    that disagrees with its own body is a dispatch bug, and a human reading the bus would be
    shown the wrong command), then the shape — a non-empty list of non-empty strings, the same
    rule `_validate_prompt` applies to `command`. Raises `CommandBodyError` whose `.reason` is
    one of `BODY_REASONS`.
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise CommandBodyError(BODY_NOT_ARGV, "body is not bytes")
    raw = bytes(raw)
    if len(raw) > JOB_BODY_MAX_BYTES:
        raise CommandBodyError(BODY_OVER_CAP, "%d bytes, cap %d" % (len(raw), JOB_BODY_MAX_BYTES))
    if len(raw) != ref.get("bytes"):
        raise CommandBodyError(BODY_BYTES_MISMATCH, "body is %d bytes, ref says %s"
                               % (len(raw), ref.get("bytes")))
    if hashlib.sha256(raw).hexdigest() != ref.get("sha256"):
        raise CommandBodyError(BODY_SHA_MISMATCH, "body sha256 differs from the ref")
    if not raw.startswith(str(ref.get("head") or "").encode("utf-8")):
        raise CommandBodyError(BODY_HEAD_MISMATCH, "head is not a prefix of the body")
    try:
        argv = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise CommandBodyError(BODY_NOT_ARGV, "body is not JSON")
    if not isinstance(argv, list) or not argv or \
            not all(isinstance(a, str) and a for a in argv):
        raise CommandBodyError(BODY_NOT_ARGV, "body is not a non-empty argv of strings")
    return argv


def rebuild_queued(payload, argv):
    """The full wire-form dict: the payload with `command_ref` replaced by `command`."""
    full = dict(payload)
    full.pop(COMMAND_REF, None)
    full["command"] = list(argv)
    return full


def parse(obj):
    """A validated JobSpec, or `SpecError` carrying **every** problem at once.

    The only door. Callers that already hold a JobSpec may call `validate` directly, but
    nothing in the fabric should act on a spec that has not been through one of the two.
    """
    if not isinstance(obj, (dict, JobSpec)):
        # Nothing field-by-field to say about a list or a string: one honest problem beats
        # thirteen manufactured ones.
        raise SpecError(["spec must be a JSON object, got %s" % type(obj).__name__])
    spec, problems = _coerce(obj)
    problems = problems + validate(spec)
    if problems:
        raise SpecError(problems)
    return spec
