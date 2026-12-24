"""Credentials: the one module where a mistake is unrevokable.

The governing invariant, from PROPOSALS §2.3, and the reason every function here is written
defensively rather than conveniently:

    The bus can be replayed forever, in front of anyone. Nothing that would matter if it
    were is ever written to it.

`needs:` carries NAMES. Values live in one 0600 file on the runner and reach exactly one
place: the environment of the one child process whose spec named them (PLAN D-11). They are
never returned to a caller that did not ask for them by name, never put in an exception
string, never logged, never summarized, never counted. Assume every string this module
produces ends up on the bus, because eventually one will.

Three credential classes, measured on host-a 2026-08-17 (PROPOSALS §2.1-2.3):

1. **Agent auth** — `~/.claude/.credentials.json`, the CLI's own OAuth record. The fabric
   **never distributes this**: it is not in `needs:`, not in a job env, not on the bus. The
   fabric's only interest is *when it expires*, which is why `agent_auth_expiry` returns
   timestamps and nothing else. The operator logs in by hand once per runner (C-5).
2. **Repo access** — an ssh key used via `GIT_SSH_COMMAND`. Not this module's file; keys are
   never read into python, only referenced by path, so a key body cannot reach a string.
3. **Third-party tokens** — `state_home()/runner.env`, mode 0600, `KEY=value`. `env_for` is
   the only door out of that file, and it is a whitelist door.

Why the mode check refuses instead of warning (PLAN §4 risk 4): the measured runner is
a publicly-addressable host running unrelated workloads, with 8 keys in `authorized_keys`. A world-readable credential file there is a
finding to stop on, not a line to log and continue past — continuing past it is how a token
ends up in an append-only, federated, forever-replayed file with no revocation story.

THREE STATES, NOT TWO — WHY THIS MODULE GREW A `state` FIELD (CONTRACT §16.13)
-----------------------------------------------------------------------------
Measured 2026-08-17 on this Mac: `~/.claude/.credentials.json` **does not exist**, while the
Keychain item `Claude Code-credentials` does. The CLI keeps its OAuth record in the Keychain
on darwin and in the file on linux (host-a has the file, and that is where the measured
2026-08-09 refresh-token expiry was read, though see `_has_token_material` for why that
alone proved nothing). A file-only reader therefore reports
`present: False` for a fully logged-in machine, and the placement gate built on it would
refuse every job on the conductor's own box.

So the verdict is no longer a boolean. `agent_auth_expiry` reports **which state applies and
how it was determined**:

    verified-ok        an expiry timestamp was read and it is in the future
    verified-expired   an expiry was read, it has passed, AND real token material sits
                       beside it (see `_has_token_material` — an emptied record is not
                       evidence of expiry, it is evidence the file is not carrying the
                       credential, and that reads `unverifiable`)
    unverifiable       presence is provable, the expiry is NOT provable at all
    absent             nothing was found anywhere that could be checked
    malformed          the record was found and read, and carries no usable expiry

`unverifiable` is darwin. Reading the expiry out of the Keychain needs `security -w`, i.e.
pulling the token into this process — exactly what this module exists to avoid. So presence
is probed with `security find-generic-password -s "Claude Code-credentials"` and **the exit
status is the whole answer**: no `-w`, no output captured, no secret in this process. The
code says "provable presence, unprovable expiry" rather than guessing either way.

`absent` stays distinct from `unverifiable` because they have different actions: absent means
"log in on that box", unverifiable means "the expiry cannot be read here, and placement
proceeds with that recorded". `malformed` stays distinct too, and it **refuses**: a garbled
credential record is a fault with a fix, whereas the Keychain is a supported configuration.
Folding it into `unverifiable` would silently convert an existing refusal into a permit.

Standard library only, Python 3.8 compatible. Subprocesses inspect metadata only: macOS
Keychain presence and the native Windows ACL. The contents of `runner.env` never reach a
shell; parsing that file by evaluating it would let a credential file execute code on the
runner, and "KEY=value, no shell evaluation" is the contract (CONTRACT §6, PROPOSALS §2.3).
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat
import subprocess
import sys
import time

from . import state_home

# A credential NAME, per CONTRACT §4.1's rule for `needs:` entries. Kept here as well as in
# spec.py because this module must be safe to call with a hand-built list.
NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# An env-file key. Wider than NAME_RE on purpose: the file is the operator's, and refusing to parse
# a lowercase line would make the whole file unreadable over a cosmetic disagreement.
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# The mode `runner.env` must have. Not "no wider than": exactly 0600. A file that is 0400 is
# arguably safer, but "exactly one expected value" is the check a human can verify by eye,
# and the operator provisions this file themselves (C-5) so there is no legitimate second shape.
REQUIRED_MODE = 0o600

# Epoch values at or above this are milliseconds, below are seconds. 1e11 seconds is the
# year 5138; 1e11 milliseconds is 1973. There is no plausible credential expiry in either
# gap, so the branch is unambiguous rather than a guess.
_MS_THRESHOLD = 10 ** 11

# ----- the five verdicts (CONTRACT §16.13) ----------------------------------
#
# Strings, not an enum: they travel on `/api/health` and therefore through JSON, and a reader
# in another repo (the cockpit's UI) must be able to compare them without importing anything.

#: An expiry was read and it is in the future. Placement permitted, subject to the horizon.
STATE_VERIFIED_OK = "verified-ok"
#: An expiry was read, it has passed, and the record still carries token material. Placement
#: REFUSED — the job would die minutes in. An emptied record does NOT reach this state.
STATE_VERIFIED_EXPIRED = "verified-expired"
#: Presence is provable, expiry is not (darwin's Keychain). Placement PERMITTED, reason
#: recorded: refusing would block every placement on the conductor's own machine, and a check
#: that tells the operator to log in while they are logged in is a check that gets ignored (§16.13).
STATE_UNVERIFIABLE = "unverifiable"
#: Nothing was found anywhere. Placement REFUSED with the login action named.
STATE_ABSENT = "absent"
#: The record was read and carries no usable expiry. Placement REFUSED: this is a fault with a
#: fix, not a supported configuration, and unverified auth is what produced the measured
#: finding in the first place.
STATE_MALFORMED = "malformed"

#: The only two states that let a job be placed. Written as data so `auth_ok_from_health`,
#: `preflight` and `dispatch` cannot disagree about the rule by drifting apart.
PLACEMENT_PERMITTED_STATES = (STATE_VERIFIED_OK, STATE_UNVERIFIABLE)

ALL_STATES = (STATE_VERIFIED_OK, STATE_VERIFIED_EXPIRED, STATE_UNVERIFIABLE,
              STATE_ABSENT, STATE_MALFORMED)

#: How the verdict was reached — the "how it was determined" half of §16.13's ruling.
SOURCE_FILE = "credentials-file"
SOURCE_KEYCHAIN = "macos-keychain"
SOURCE_NONE = "none"

#: The macOS Keychain service the Claude CLI stores its OAuth record under. Measured
#: 2026-08-17 on this Mac: the item exists and `security find-generic-password -s <this>`
#: exits 0 in 9ms, non-interactively, without printing the secret.
KEYCHAIN_SERVICE = "Claude Code-credentials"

#: A generous ceiling on the presence probe. `security` is local and answered in 9ms measured;
#: a health endpoint that hangs on it would be worse than one that reports `absent`.
KEYCHAIN_TIMEOUT_S = 10


class CredentialError(Exception):
    """Base for this module. Subclasses must never carry a credential VALUE."""


class MissingCredential(CredentialError):
    """A `needs:` name the runner does not hold.

    Carries the NAME only. This is the exception whose string becomes a `job-refused` bus
    event message (CONTRACT §6), so it is written as if it were already on the bus — because
    it will be, and the bus cannot be edited afterwards.
    """

    def __init__(self, name):
        self.name = name
        CredentialError.__init__(
            self, "missing credential {0!r}: no such name in runner.env "
                  "(names only; provision it there, mode 0600)".format(name))


class InsecureCredentialFile(CredentialError):
    """`runner.env` exists with a mode other than 0600, so it was not read at all.

    Names the path and the octal mode found and nothing else — deliberately not one byte of
    content, not a key count, not a line count. The point of refusing is that we do not want
    the file's contents in this process, so the error cannot describe them.
    """

    def __init__(self, path, mode):
        self.path = path
        self.mode = mode
        CredentialError.__init__(
            self, "refusing to read {0}: mode is {1:04o}, must be 0600 "
                  "(fix with: chmod 600 {0})".format(path, mode))


class InsecureCredentialAcl(CredentialError):
    """A Windows credential file can be read or controlled by another principal."""

    def __init__(self, path):
        self.path = path
        CredentialError.__init__(
            self, "refusing to read {0}: its Windows ACL is not restricted to the "
                  "current user, SYSTEM, and Administrators".format(path))


def _windows_acl_private(path, runner=None):
    """True only when the owner and every allowed reader are trusted Windows SIDs.

    Windows reports synthetic POSIX mode bits, so `st_mode == 0600` cannot answer this.
    PowerShell asks the native ACL without reading the file. Every query error fails closed.
    """
    quoted = str(path).replace("'", "''")
    script = (
        "$ErrorActionPreference='Stop'; $acl=Get-Acl -LiteralPath '%s'; "
        "$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "$trusted=@($me,'S-1-5-18','S-1-5-32-544'); "
        "try{$ownerSid=(New-Object Security.Principal.NTAccount($acl.Owner))."
        "Translate([Security.Principal.SecurityIdentifier]).Value}catch{exit 3}; "
        "if($trusted -notcontains $ownerSid){exit 2}; "
        "$read=[int][Security.AccessControl.FileSystemRights]::ReadData; "
        "foreach($r in $acl.Access){if($r.AccessControlType -ne 'Allow'){continue}; "
        "if(([int]$r.FileSystemRights -band $read) -eq 0){continue}; "
        "try{$sid=$r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value}"
        "catch{exit 3}; if($trusted -notcontains $sid){exit 2}}; exit 0" % quoted)
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
    run = runner or subprocess.run
    try:
        result = run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, timeout=20)
        code = result.returncode
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
    return code == 0


def runner_env_path(path=None):
    """Where third-party tokens live: `state_home()/runner.env` (CONTRACT §2).

    Under `state_home()` and not `~/.cockpit` because a runner has no cockpit — the fabric
    must install on a box that has never heard of the conductor.
    """
    if path:
        return os.path.abspath(os.path.expanduser(path))
    return os.path.join(state_home(), "runner.env")


def agent_credentials_path(path=None):
    """Where the Claude CLI keeps its own OAuth record.

    `$GB_AGENT_CREDENTIALS` first (falling back to `$FABRIC_AGENT_CREDENTIALS`), then
    `$CLAUDE_CONFIG_DIR/.credentials.json`, then `~/.claude/.credentials.json` (the measured
    location). The first override exists because `agent_auth_ok_for(timeout_s, now)` takes no
    path and tests must never touch a real developer's live credentials file — a test that
    reads it is one edit away from a test that writes it.
    """
    if path:
        return os.path.abspath(os.path.expanduser(path))
    explicit = os.environ.get("GB_AGENT_CREDENTIALS") or os.environ.get("FABRIC_AGENT_CREDENTIALS")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        return os.path.join(os.path.abspath(os.path.expanduser(cfg)), ".credentials.json")
    return os.path.expanduser("~/.claude/.credentials.json")


def credentials_path_was_named(path=None):
    """True when a caller or the environment named ONE specific credentials file.

    Exists so exactly one rule decides when the Keychain may be consulted. If somebody pointed
    the fabric at a particular file — a test's fixture, `$CLAUDE_CONFIG_DIR`, an explicit
    argument — then that file's absence is the answer to the question that was asked, and
    quietly answering from a different credential store would make the override a lie. It is
    also the guard that keeps a test from ever probing the operator's real Keychain.
    """
    if path:
        return True
    return bool(os.environ.get("GB_AGENT_CREDENTIALS")
                or os.environ.get("FABRIC_AGENT_CREDENTIALS")
                or os.environ.get("CLAUDE_CONFIG_DIR"))


def _security_exit_status(service, timeout_s=KEYCHAIN_TIMEOUT_S):
    """Exit status of `security find-generic-password -s <service>`, or None if it never ran.

    **No `-w`.** With `-w` this command prints the secret data, which is the one thing this
    module must not have in its address space (CONTRACT §6); without it the command prints the
    item's *attributes* and its exit status answers the only question we are entitled to ask.
    stdout and stderr go to /dev/null anyway, because the attributes include an account name
    and no diagnostic line is worth putting that on a screen.

    Returns None rather than raising for a missing binary, a timeout, or an OSError: this runs
    on the health path, and a health endpoint that crashes because `security` was slow tells
    the conductor nothing.

    Cost, stated because it is a fork per `/api/health` on a darwin runner: measured 9ms, and it
    only happens when the credentials FILE is absent (`agent_auth_expiry` reads the file first
    and never reaches here on linux, where the file is authoritative). Not cached, deliberately —
    a cached "logged in" that outlives a logout is the kind of stale verification this whole
    section exists to remove.
    """
    # Absolute path first: `security` is a system binary at a fixed location on every macOS,
    # and preferring it means a `security` earlier on somebody's PATH cannot be what we ask
    # about the Keychain. Falling back to the bare name keeps a stubbed PATH usable.
    binary = "/usr/bin/security"
    if not (os.path.isfile(binary) and os.access(binary, os.X_OK)):
        binary = "security"
    try:
        proc = subprocess.Popen([binary, "find-generic-password", "-s", str(service)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return None
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        return None


def keychain_credentials_present(service=KEYCHAIN_SERVICE, probe=None, platform_name=None):
    """True when the Claude CLI's OAuth record is in this Mac's Keychain. Reads no secret.

    This is the darwin half of §16.13: presence is provable, expiry is not. False on every
    non-darwin platform, because there is no Keychain to ask.

    `probe` and `platform_name` exist for tests, and they are the honest way to do it: a test
    must never touch the operator's real Keychain, and a test whose assertion depends on which
    machine it runs on is not a test (host-a is linux, this box is darwin). An injected
    `probe` takes the service name and returns an exit status, so the platform gate and the
    "exit 0 means present" rule are both exercised for real.

    With no injected probe, `credentials_path_was_named()` suppresses the real probe entirely —
    see its docstring for why that is a correctness rule and not only a test guard.
    """
    plat = sys.platform if platform_name is None else str(platform_name)
    if not plat.startswith("darwin"):
        return False
    if probe is None:
        if credentials_path_was_named():
            return False
        probe = _security_exit_status
    return probe(service) == 0


def _strip_quotes(value):
    """Remove one matched pair of surrounding quotes. No escape processing, by design.

    A shell would expand `$OTHER`, strip an inline `#` comment, and honour backslashes. We do
    none of that: a token is an opaque byte string and every transformation is a chance to
    hand the child a value that differs from the one the operator pasted in. `\\` and `$` survive
    literally; an unquoted `#` is part of the value, because silently truncating a token at a
    `#` produces an auth failure whose cause is invisible.
    """
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def read_runner_env(path=None):
    """Parse `runner.env` into {KEY: value}. No shell or eval of file contents.

    POSIX refuses unless the mode is exactly 0600 (`InsecureCredentialFile`). Windows asks
    the native ACL and permits readers only when they are the current user, SYSTEM, or local
    Administrators (`InsecureCredentialAcl`). See the module docstring for why either failure
    is a stop and not a warning.

    An ABSENT file returns `{}`: a runner that holds no third-party tokens is the normal
    phase-1 case (PROPOSALS §2.3 — the first proof is report-only and needs no publish
    credentials), and `env_for` turns a name that is genuinely wanted into a precise
    `MissingCredential` rather than a vague "no env file" that names nothing.

    Tolerated: blank lines, `#` comments, `export ` prefixes, single- or double-quoted
    values, whitespace around `=`. A line that is not `KEY=value` is SKIPPED rather than
    raised on — and skipped silently, because the only way to report it usefully would be to
    quote it, and the thing we would be quoting is a credential file.

    NOTE for callers: this returns EVERY value in the file. It is the file reader, not the
    door. Nothing but `env_for` should call it when a job is involved.
    """
    p = runner_env_path(path)
    try:
        st = os.stat(p)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return {}
        raise
    mode = stat.S_IMODE(st.st_mode)
    if os.name == "nt":
        if not _windows_acl_private(p):
            raise InsecureCredentialAcl(p)
    elif mode != REQUIRED_MODE:
        raise InsecureCredentialFile(p, mode)
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as exc:
        # Do not swallow this one: an unreadable-but-present credential file means every
        # `needs:` will refuse, and the operator deserves the errno rather than a mystery.
        raise CredentialError("cannot read {0}: errno {1}".format(p, exc.errno))
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()   # sliced: the 3.9-only prefix stripper is banned
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not KEY_RE.match(key):
            continue
        out[key] = _strip_quotes(value.strip())
    return out


def env_for(needs, base_env=None, project=None):
    """The whitelist door: a mapping containing ONLY the names in `needs`.

    Everything else the runner holds is ABSENT from the result — not empty-stringed, absent —
    so a child process cannot read a token its spec never declared, and a canary planted in
    `runner.env` but omitted from `needs:` cannot appear in the child's output (PLAN §4
    risk 4, T6.4's canary scan).

    Sources, in precedence order: `runner.env`, then `base_env`. `base_env` is the caller's
    own base environment (typically a filtered `os.environ`) and loses to the provisioned
    file, so what the operator put in `runner.env` is what the job gets. Passing `base_env` does not
    widen the result: the whitelist is applied after the merge, to both sources equally.

    A name neither source holds may come from the file secret store (`secretstore`), but only
    when the caller passes `project`, the job's project label, and that secret's `.expose` file
    lists it (review H13). With no label the store is not consulted at all, so a `gb secret put`
    value never reaches a job just because the job named it.

    Raises `MissingCredential(name)` — name only, never a value — which the runner turns into
    `job-refused` **before a worktree exists**, so a missing credential costs nothing
    (CONTRACT §6, PROPOSALS §2.3).

    The returned dict is a fresh object; callers mutate it into the child's env and let it die
    with the child (PLAN D-11 teardown).
    """
    wanted = list(needs or [])
    holdings = {}
    if base_env:
        holdings.update(base_env)
    holdings.update(read_runner_env())
    out = {}
    for name in wanted:
        if not isinstance(name, str) or not NAME_RE.match(name):
            # Shape, not content: a name is public by definition, so echoing it is safe.
            raise CredentialError(
                "invalid credential name {0!r}: needs entries must match "
                "^[A-Z][A-Z0-9_]*$".format(name))
        if name in holdings:
            out[name] = holdings[name]
            continue
        stored = None
        if project:
            from . import secretstore      # here: secretstore imports this module
            stored = secretstore.value_for(name, project)
        if stored is None:
            raise MissingCredential(name)
        out[name] = stored
    return out


def _epoch_seconds(value):
    """Epoch seconds from a measured field, or None. Milliseconds are converted.

    The measured file stores **epoch MILLISECONDS** — `expiresAt: 1786264770702`, which is
    2026-08-09, not the year 58585. Getting this wrong in the safe-looking direction (reading
    ms as s) puts every expiry tens of thousands of years in the future, which would make
    `agent_auth_ok_for` cheerfully approve the exact dead credential this function exists to
    catch. That is the whole bug PROPOSALS §2.1 measured, so the conversion is explicit and
    tested against the real value.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if n <= 0:
        return None
    if n >= _MS_THRESHOLD:
        return n // 1000
    return n


def agent_auth_expiry(path=None, now=None, keychain=None):
    """TIMESTAMPS AND A VERDICT — never a token (CONTRACT §6, §16.13).

    Returns exactly:
        {"present": bool, "expires_at": int or None, "refresh_expires_at": int or None,
         "subscription": str, "state": str, "source": str, "path": str}

    `state` is one of `ALL_STATES` and `source` says how it was determined
    (`credentials-file`, `macos-keychain`, `none`). `path` is the credentials file that was
    consulted — a path, not a secret, and it is here because `auth_ok_from_health` is pure and
    must be able to name the file a human has to fix on a machine it cannot read.

    `present` means "agent credentials were proved to exist", which on darwin is the Keychain
    item and not the file. That is §16.13's phrasing deliberately: a fully logged-in Mac
    reporting `present: False` is what made the old shape unusable.

    Never a token. Not truncated, not hashed, not a length — a length is information about a
    secret, and this dict is designed to be safe to put on `/api/health` and therefore on the
    bus (CONTRACT §6). The dict is built key-by-key from scratch rather than by copying and
    deleting, so a future field added to the file by a CLI update cannot leak through.

    Measured shape, host-a 2026-08-17:
        {"claudeAiOauth": {"accessToken", "refreshToken", "expiresAt",
                           "refreshTokenExpiresAt", "scopes", "subscriptionType",
                           "rateLimitTier"}}
    where `expiresAt` and `refreshTokenExpiresAt` are **epoch milliseconds**; both are
    converted to epoch **seconds** here so every timestamp in the fabric is seconds, matching
    the bus's `ts` (CONTRACT §3.1).

    Absent file, unreadable file, malformed JSON, and missing keys never raise. This is read on
    the health path, and a health endpoint that crashes because a file is being rewritten tells
    the conductor nothing — whereas a named state tells it exactly what to refuse and why.

    A file that cannot be read at all falls through to the Keychain probe, because "the file is
    not there" and "the file is there and unreadable" are the same evidence about the *file*
    and neither one rules out the Keychain holding the record.
    """
    if now is None:
        now = int(time.time())
    p = agent_credentials_path(path)
    out = {"present": False, "expires_at": None, "refresh_expires_at": None,
           "subscription": "", "state": STATE_ABSENT, "source": SOURCE_NONE, "path": p}
    rec = _read_credentials_record(p)
    if rec is None:
        # No readable file record. On darwin the CLI keeps its OAuth in the Keychain, where
        # presence is provable and the expiry is not (§16.13).
        if _keychain_verdict(path, keychain):
            out["present"] = True
            out["state"] = STATE_UNVERIFIABLE
            out["source"] = SOURCE_KEYCHAIN
        return out
    out["present"] = True
    out["source"] = SOURCE_FILE
    out["expires_at"] = _epoch_seconds(rec.get("expiresAt"))
    out["refresh_expires_at"] = _epoch_seconds(rec.get("refreshTokenExpiresAt"))
    sub = rec.get("subscriptionType")
    out["subscription"] = sub if isinstance(sub, str) else ""
    out["state"] = _state_from_timestamps(out["refresh_expires_at"], out["expires_at"],
                                          int(now), _has_token_material(rec))
    return out


def _has_token_material(rec):
    """True when the record actually carries a token. Presence only — never a value or a length.

    THIS IS WHAT SEPARATES "EXPIRED" FROM "NOT CARRYING THE CREDENTIAL", and the distinction was
    learned the hard way. Measured on host-a 2026-08-17: the file held
    `accessToken: "", refreshToken: "", expiresAt: 0` with a `refreshTokenExpiresAt` eight days
    past — while **two `claude` processes were running on that box**, and the operator reported login
    working. So an emptied record is not evidence of expiry; it is evidence that the file is not
    where the live credential is. Calling it `verified-expired` refused placement on a machine
    that demonstrably worked, which is the same false-refusal this module rejects for darwin.
    """
    for key in ("accessToken", "refreshToken"):
        value = rec.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


def _read_credentials_record(p):
    """The `claudeAiOauth` record from the credentials file, or None if there is no record.

    None covers absent, unreadable, not-JSON, not-an-object, and no-record-inside — every one
    of which is "the file told us nothing", and every one of which must then let the Keychain
    answer instead of hard-coding a verdict here.
    """
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = f.read()
    except (OSError, UnicodeDecodeError):
        return None
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(doc, dict):
        return None
    rec = doc.get("claudeAiOauth")
    if isinstance(rec, dict):
        return rec
    # Defensive: a CLI update could hoist the record, or a hand-made file could omit the
    # wrapper. Only a dict with at least one expiry field counts as the record.
    if "expiresAt" in doc or "refreshTokenExpiresAt" in doc:
        return doc
    return None


def _keychain_verdict(path, keychain):
    """Whether the Keychain holds the record. `keychain` is an injected zero-arg callable.

    Injected rather than monkeypatched at the module level so a caller — `agent_auth_expiry`'s
    tests, a future conductor that has already probed — states its evidence explicitly instead
    of mutating this module for everyone in the process.

    An explicit `path` argument short-circuits: it means "*this* file is the question", and
    answering from a different store would make the argument a lie. The environment's overrides
    are handled one level down, inside `keychain_credentials_present`, so that function carries
    the whole real-Keychain guard and a test may replace it wholesale.
    """
    if keychain is not None:
        return bool(keychain())
    if path:
        return False
    return keychain_credentials_present()


def _state_from_timestamps(refresh, access, now, has_token=True):
    """The verdict for a record we actually read. Timeout-independent, by design.

    "Expires inside this job's timeout" is a judgement about a *job*, so it belongs in
    `auth_ok_from_health` and not in a state that a runner publishes on `/api/health` — the
    runner does not know how long the conductor's next job will run.

    `has_token=False` (an emptied record — see `_has_token_material`) can never yield
    `verified-expired`. A past timestamp beside an empty token says nothing about whether the
    CLI can authenticate: the timestamp describes a token that is no longer in the file. The
    honest answer is `unverifiable` — the same verdict darwin gets, for the same reason, and it
    PERMITS placement with the reason recorded rather than blocking a working machine.
    """
    if refresh is None and access is None:
        return STATE_MALFORMED if has_token else STATE_UNVERIFIABLE
    if not has_token:
        return STATE_UNVERIFIABLE
    horizon = refresh if refresh is not None else access
    return STATE_VERIFIED_EXPIRED if horizon <= now else STATE_VERIFIED_OK


def _day(ts):
    """UTC yyyy-mm-dd for a reason string. `time.gmtime`; the 3.9-only tz module is banned."""
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(ts))
    except (ValueError, OSError, OverflowError):
        return "unknown-date"


def _auth_section(info):
    """The `agent_auth` mapping out of whatever a caller passed. Pure, total, never raises.

    Accepts a full `/api/health` payload OR the `agent_auth` sub-dict alone, because both are
    things a caller legitimately has: `dispatch` holds a target's whole health payload, while
    `preflight` and `agent_auth_ok_for` hold the sub-dict they just built. Detecting instead of
    demanding one shape removes an unwrapping step that a caller would otherwise get wrong at
    exactly one of the four call sites.
    """
    if not isinstance(info, dict):
        return {}
    section = info.get("agent_auth")
    if isinstance(section, dict):
        return section
    return info


def _target_label(info):
    """" on <runner>" for a reason string, when a health payload named its runner.

    The name matters because the whole failure mode this gate exists to prevent is a verdict
    about the wrong machine. A reason that says "on host-a" cannot be misread as local.
    """
    if isinstance(info, dict):
        name = info.get("runner") or info.get("name")
        if isinstance(name, str) and name.strip():
            return " on %s" % name.strip()
    return ""


def _derived_state(auth, now):
    """The state for a health payload that carries no `state` key.

    A runner running older code publishes only `present` plus timestamps. Deriving the state
    here rather than refusing the payload means a mid-upgrade fleet degrades to the old
    behaviour instead of becoming unplaceable — and it can only ever derive `absent`,
    `malformed`, `verified-ok` or `verified-expired`, never `unverifiable`, because
    `unverifiable` is a claim only a reader that probed the Keychain is entitled to make.
    """
    if not auth.get("present"):
        return STATE_ABSENT
    return _state_from_timestamps(_epoch_seconds(auth.get("refresh_expires_at")),
                                  _epoch_seconds(auth.get("expires_at")), now)


def auth_ok_from_health(info, timeout_s, now=None):
    """(ok, reason) — may a job that could run for `timeout_s` be placed on this machine?

    **THE single rule, and it is PURE** (CONTRACT §16.14): no filesystem, no subprocess, no
    environment, no clock unless `now` is omitted. It judges a health payload, so `preflight`,
    `dispatch` and the health path all share one verdict instead of three that drift.

    Why pure matters: `agent_auth_ok_for` can only ever describe the machine it runs on, yet
    CONTRACT §6 requires the *conductor* to refuse placement on a *runner* whose auth expires
    inside the job's timeout. The evidence about that runner arrives as its `/api/health`
    payload (timestamps only, never a token). A function that judges that payload is the only
    shape that can answer the question that was actually asked.

    The rules, and why each is the way round it is:

    * **`absent` → refused**, with a reason naming the file and the human action. The fabric
      never distributes agent auth (PROPOSALS §2.1), so the only fix is the operator running `claude`
      on that box once; a reason that does not say so sends someone debugging the fabric.
    * **`verified-expired` → refused**, naming the date. Measured: host-a's refresh token
      read 2026-08-09 beside REAL token material. (CORRECTED 2026-08-17: the refresh-token timestamp was real, but the conclusion that host-a could not run `claude` was wrong — it was working, with an emptied credentials record. See PROPOSALS §2.1.)
      A job placed on such a runner would die minutes in, after a
      dispatch and a worktree were spent.
    * **`unverifiable` → PERMITTED, reason recorded** (§16.13). Refusing it would block every
      placement on the conductor's own darwin machine, where the record is in the Keychain and
      the expiry cannot be read without pulling the token into a process. The reason is
      returned so the caller records it on the bus: the gate is honest about not having checked
      rather than pretending either way.
    * **`malformed` → refused.** Unverified auth is what produced the measured finding, and a
      credentials record with no expiry in it is a fault with a fix — unlike the Keychain,
      which is a supported configuration.
    * **`verified-ok`, refresh expiring inside `timeout_s` → refused.** A job that outlives its
      own auth fails at the least useful moment. Refusing is cheap and names itself.
    * **`verified-ok`, access token expiring soon with a healthy refresh → permitted.** The CLI
      refreshes itself; refusing on this would refuse every healthy runner every hour.
    * **An unrecognised `state` → refused.** A newer runner naming a state this conductor does
      not know is exactly the case where guessing is worst.

    `reason` is human text destined for a bus message, so it carries dates, paths and numbers —
    never a token, and nothing derived from one.
    """
    if now is None:
        now = int(time.time())
    now = int(now)
    try:
        horizon = int(timeout_s)
    except (TypeError, ValueError):
        horizon = 0
    if horizon < 0:
        horizon = 0
    deadline = now + horizon

    auth = _auth_section(info)
    where = _target_label(info)
    p = auth.get("path")
    p = p if isinstance(p, str) and p else "the Claude CLI's credentials file"
    state = auth.get("state")
    if not isinstance(state, str) or not state:
        state = _derived_state(auth, now)

    if state == STATE_ABSENT:
        return (False, "no Claude agent credentials at {0}{1}: run `claude` interactively on "
                       "this runner once to log in (the fabric never distributes agent "
                       "auth)".format(p, where))

    if state == STATE_UNVERIFIABLE:
        return (True, "agent auth is present but its expiry is UNVERIFIABLE{0} (source: {1}): "
                      "presence is provable without reading the secret and the expiry is not, "
                      "so placement proceeds with this recorded rather than refusing a machine "
                      "that is logged in (CONTRACT §16.13)"
                      .format(where, auth.get("source") or SOURCE_NONE))

    if state == STATE_MALFORMED:
        return (False, "Claude agent credentials at {0}{1} carry no expiry timestamps, so auth "
                       "cannot be verified: re-run `claude` interactively on this runner to "
                       "refresh them".format(p, where))

    refresh = _epoch_seconds(auth.get("refresh_expires_at"))
    access = _epoch_seconds(auth.get("expires_at"))

    if state == STATE_VERIFIED_EXPIRED:
        if refresh is not None and refresh <= now:
            return (False, "Claude agent refresh token expired {0}{1}: this runner cannot run "
                           "`claude` at all until the operator logs in again interactively "
                           "(`claude` on that box)".format(_day(refresh), where))
        if access is not None and access <= now:
            return (False, "Claude agent access token expired {0}{1} and no refresh expiry is "
                           "recorded: log in again interactively on this runner"
                           "".format(_day(access), where))
        # The payload said expired and its timestamps do not agree. Refuse: a machine whose
        # own verdict contradicts its own numbers is not one to place a job on.
        return (False, "agent auth reports state {0}{1} but carries no expiry that has passed: "
                       "refusing rather than guessing which half is wrong"
                       .format(state, where))

    if state != STATE_VERIFIED_OK:
        return (False, "agent auth reports unknown state {0!r}{1}: this conductor knows {2}, "
                       "so it refuses rather than guessing"
                       .format(state, where, "/".join(ALL_STATES)))

    if refresh is not None:
        if refresh < deadline:
            return (False, "Claude agent refresh token expires {0}{1}, inside this job's "
                           "timeout_s={2} (job would outlive its auth): log in again before "
                           "placing it".format(_day(refresh), where, horizon))
        note = "refresh token good until {0}".format(_day(refresh))
        if access is not None and access <= now:
            return (True, "access token expired but the CLI refreshes itself; {0}".format(note))
        if access is not None and access < deadline:
            return (True, "access token expires {0} inside the job's timeout but the CLI "
                          "refreshes itself; {1}".format(_day(access), note))
        return (True, note)

    if access is None:
        # verified-ok with neither timestamp cannot happen out of `_state_from_timestamps`;
        # it can only arrive from a hand-built or hostile payload. Refuse.
        return (False, "agent auth reports {0}{1} with no expiry timestamps at all: refusing "
                       "an unverifiable claim of health".format(state, where))

    # No refresh expiry recorded, so the access token is all we can check. Treat it strictly:
    # without a refresh horizon there is no evidence the CLI can renew itself.
    if access < deadline:
        return (False, "Claude agent access token expires {0}{1}, inside this job's "
                       "timeout_s={2}, and no refresh expiry is recorded to prove the CLI "
                       "can renew it".format(_day(access), where, horizon))
    return (True, "access token good until {0} (no refresh expiry recorded)".format(_day(access)))


def agent_auth_ok_for(timeout_s, now=None):
    """(ok, reason) — may THIS machine be given a job that could run for `timeout_s`?

    Two lines, and that is the point: it measures the local machine and hands the result to
    `auth_ok_from_health`, which owns the rule. Before §16.14 this function carried its own
    copy of the ladder and `dispatch` carried a bridge to it, so the same decision existed in
    two places and could only agree by coincidence. The duplicate is deleted, not deprecated.
    """
    return auth_ok_from_health(agent_auth_expiry(now=now), timeout_s, now=now)
