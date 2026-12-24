"""GitHub Actions jobs for PRIVATE repos on our own machines: the runner helper, the laptop path, the minter,
the relay and the poller. Default OFF: nothing here acts without a config file whose `enabled` is true.

docs/ACTIONS-RUNNERS.md is the operator's account (the pieces, the trust boundaries, the steps per host). This
docstring is the code's.

THE SECRET. Three kinds of short-lived code reach a runner host: a just-in-time runner config (one runner, one
job, then GitHub deletes it), a registration token (about one hour; registers a runner that stays), and nothing
else. The long-lived credential that mints them (a fine-grained token, "the PAT") stays on ONE machine, read only
by the minter. Every code is carried in a `Secret`, whose repr never shows it, and travels only:
  * over a child process's STDIN (ssh to the runner host, or the local helper), never in argv;
  * into the official runner through an environment variable (`ACTIONS_RUNNER_INPUT_TOKEN` /
    `ACTIONS_RUNNER_INPUT_JITCONFIG`, which the runner reads as its `--token` / `--jitconfig` input), never argv;
  * on Linux's one-job path, through a root-only env file on /run (tmpfs) that systemd reads when it starts the
    unit and that is removed straight after (`_write_secret_env`).
It is never printed, logged, or written anywhere else. Output is a repo, a host and an outcome word.

PLANS, NOT ACTIONS. Every host change (install, register) is first built as a list of steps (`("run", argv,
opts)`, `("write", path, text, opts)`, ...) and then handed to an executor. The plan is pure, so the units, hooks
and commands are unit-tested by content, including for macOS and Windows hosts this suite cannot reach; a step
names the secret only by the environment variable it goes into, so a plan can be printed whole.

THE REPO GATE (`gate_repo`), in this order, before anything is minted or registered:
  1. the name is well formed and is not excluded by name (EXCLUDED_NAMES: public or about to be);
  2. it is on the config's allowlist (default empty);
  3. where a token is at hand, GitHub says it is private (`private` true, `visibility` "private") and not a fork.
The helper on a runner host has no token, so it applies 1 and its own allowlist.

Standard library only; Python 3.8.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import stat as stat_mod
import subprocess
import sys
import time

#: Repos that never get a runner, whatever the config or the API says: they are public, or about to be, and a
#: fork's pull request would run its code on our machine. Matched on the name part, case-insensitively.
EXCLUDED_NAMES = ("galaxy-brain", "katra")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}\Z")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}\Z")
#: A word that may be passed to a remote shell without quoting (ssh joins its argv with spaces).
SAFE_WORD = re.compile(r"^[A-Za-z0-9_./:\\=@,+%-]+\Z")
OS_LABEL = {"linux": "linux", "macos": "macOS", "windows": "windows"}
KINDS = ("jit", "registration")
DEFAULT_API = "https://api.github.com"
MAX_CODE = 64 * 1024
#: exit codes
OK, REFUSED, NOT_REGISTERED, FAILED, TEMPFAIL = 0, 2, 3, 4, 75


def default_config_path():
    env = os.environ.get("GB_ACTIONS_CONFIG")
    if env:
        return env
    if os.name == "nt":
        return os.path.join(os.environ.get("ProgramData") or "C:\\ProgramData", "gb-actions", "config.json")
    return "/etc/gb-actions/config.json"


class Refused(Exception):
    """A refusal: `word` is the outcome printed; `detail` is for stderr and never carries a secret."""

    def __init__(self, word, detail=""):
        Exception.__init__(self, word if not detail else "%s: %s" % (word, detail))
        self.word = word
        self.detail = detail
        self.code = TEMPFAIL if word in ("rate-limited", "busy", "api-unavailable") else REFUSED


class Secret(object):
    """A minted code or a token. Its repr and str never show the value; `reveal()` is the one way out."""

    __slots__ = ("_value",)

    def __init__(self, value):
        self._value = value

    def reveal(self):
        return self._value

    def __repr__(self):
        return "Secret(<redacted>)"

    __str__ = __repr__


# ---------------------------------------------------------------------------------------------------------- config

def _euid():
    return os.geteuid() if hasattr(os, "geteuid") else None


def check_config_file(path, euid=None, stat=os.stat):
    """Under root the config is a root-equivalent input (it names what root chowns, writes and fetches), so the
    file and every directory above it, symlinks resolved, must be root-owned and not group- or other-writable."""
    if euid != 0:
        return
    p = os.path.realpath(path)
    while True:
        try:
            st = stat(p)
        except OSError:
            raise Refused("config-insecure", "cannot stat %s" % p)
        if st.st_uid != 0 or st.st_mode & 0o022:
            raise Refused("config-insecure", "%s must be root-owned and not group/other-writable" % p)
        parent = os.path.dirname(p)
        if parent == p:
            return
        p = parent


def load_config(path=None, euid=None, stat=os.stat, windows=None, acl_reader=None):
    """The config dict, or Refused("disabled") when there is no file or `enabled` is not exactly true. Run as root,
    the file and its parent directories must be root-owned and not group/other-writable (`check_config_file`). On
    Windows (the PAT's holder) the file's ACL must grant nothing to anyone but its owner, SYSTEM and
    Administrators: whoever can edit `hosts` could send one-job codes to a machine of their own."""
    path = path or default_config_path()
    if not os.path.isfile(path):
        raise Refused("disabled", "no config file at %s" % path)
    if (os.name == "nt") if windows is None else windows:
        me, sddl = (acl_reader or read_windows_acl)(path)
        problem = windows_acl_problem(me, sddl)
        if problem:
            raise Refused("config-insecure", "the config's ACL: %s" % problem)
    else:
        check_config_file(path, _euid() if euid is None else euid, stat=stat)
    try:
        with open(path, encoding="utf-8") as h:
            cfg = json.load(h)
    except (OSError, ValueError) as exc:
        raise Refused("bad-config", "%s: %s" % (path, type(exc).__name__))
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
        raise Refused("disabled", "config `enabled` is not true")
    allow = cfg.get("allow_repos", [])
    if not isinstance(allow, list) or not all(isinstance(a, str) for a in allow):
        raise Refused("bad-config", "allow_repos must be a list of OWNER/NAME")
    return cfg


def labels_for(host, os_name, extra=()):
    if os_name not in OS_LABEL:
        raise Refused("bad-config", "os must be one of %s" % ", ".join(sorted(OS_LABEL)))
    if not HOST_RE.match(host or ""):
        raise Refused("bad-config", "host name")
    out = ["self-hosted", OS_LABEL[os_name], host]
    for e in extra or ():
        if not HOST_RE.match(e):
            raise Refused("bad-config", "label")
        if e not in out:
            out.append(e)
    return out


# ------------------------------------------------------------------------------------------------------ repo gate

def check_format(repo):
    """Only the shape of OWNER/NAME. Removal uses this alone: taking a runner away never needs a gate."""
    if not isinstance(repo, str) or not REPO_RE.match(repo) or ".." in repo:
        raise Refused("bad-repo", "expected OWNER/NAME")
    return repo


def check_name(repo):
    if not isinstance(repo, str) or not REPO_RE.match(repo) or ".." in repo:
        raise Refused("bad-repo", "expected OWNER/NAME")
    name = repo.split("/", 1)[1].lower()
    if name.endswith(".git"):
        name = name[:-4]
    if name in EXCLUDED_NAMES:
        raise Refused("excluded", "%s never gets a runner (public)" % repo)
    return repo


def check_allowlist(allow, repo):
    if repo.lower() not in set(a.lower() for a in (allow or [])):
        raise Refused("not-allowlisted", repo)


def check_visibility(info, repo):
    """`info` is GitHub's GET /repos/{repo} object."""
    if not isinstance(info, dict):
        raise Refused("api-unavailable", "no repo object")
    if info.get("fork") is not False:
        raise Refused("fork", repo)
    if info.get("private") is not True:
        raise Refused("public", repo)
    vis = info.get("visibility")
    if vis is not None and vis != "private":
        raise Refused("public" if vis == "public" else str(vis), repo)
    full = info.get("full_name")
    if isinstance(full, str):
        check_name(full)            # a rename or redirect onto an excluded name still refuses


#: In a workflow file, any of these refuses: a trigger that runs with the base repo's rights on a fork's code.
_PRT = re.compile(r"pull_request_target")
_WR = re.compile(r"\bworkflow_run\b")
_WR_PR_CODE = re.compile(r"workflow_run\.(?:head_sha|head_branch|head_repository|pull_requests)")


def workflow_problem(text):
    """None, or why a workflow file refuses. Text-level and conservative (a comment counts as much as a key):
    `pull_request_target` anywhere; `workflow_run` together with a reference to the triggering run's PR code."""
    if _PRT.search(text):
        return "pull-request-target"
    if _WR.search(text) and _WR_PR_CODE.search(text):
        return "workflow-run-pr-checkout"
    return None


def check_repo(github, repo, personal_owner=None):
    """The API half of the gate (the laptop path and the minter): private, not a fork, then by owner.

    ORGANIZATION-owned: "Allow forking" must be off (`allow_forking` false).
    USER-owned (GitHub refuses to turn forking off on a personal private repo): forking may be on, and instead
    the owner must be `personal_owner`; the "Run workflows from fork pull requests" setting must read off (an
    endpoint that cannot be read refuses); the collaborators must be the owner alone (deploy keys are not
    collaborators); and no workflow on the default branch may use `pull_request_target`, or `workflow_run` with
    the triggering run's PR code. Anything that cannot be read refuses."""
    info = github.repo(repo)
    check_visibility(info, repo)
    owner = info.get("owner") if isinstance(info.get("owner"), dict) else {}
    kind, login = owner.get("type"), owner.get("login")
    if kind == "Organization":
        if info.get("allow_forking") is not False:
            raise Refused("forking-allowed", "%s: turn off Allow forking (Settings, General)" % repo)
        return info
    if kind != "User" or not isinstance(login, str):
        raise Refused("owner-unknown", repo)
    if not personal_owner:
        raise Refused("personal-owner-unset", "set personal_owner to the account a personal repo must belong to")
    if login.lower() != personal_owner.lower():
        raise Refused("not-personal-owner", "%s is not owned by %s" % (repo, personal_owner))
    try:
        fp = github.fork_pr_setting(repo)
    except ApiError as exc:
        raise Refused("fork-pr-setting-unknown", "%s: status %s" % (repo, exc.status))
    if not isinstance(fp, dict) or fp.get("run_workflows_from_fork_pull_requests") is not False:
        raise Refused("fork-pr-workflows-on", "%s: turn off Run workflows from fork pull requests" % repo)
    try:
        people = github.collaborators(repo)
    except ApiError as exc:
        raise Refused("collaborators-unknown", "%s: status %s" % (repo, exc.status))
    others = sorted(set(p.lower() for p in people) - {login.lower()})
    if others:
        raise Refused("outside-collaborator",
                      "ALERT: %s has %d collaborator(s) besides its owner" % (repo, len(others)))
    try:
        files = github.workflow_files(repo)
    except ApiError as exc:
        raise Refused("workflows-unknown", "%s: status %s" % (repo, exc.status))
    for path, text in files:
        problem = workflow_problem(text)
        if problem:
            raise Refused(problem, "%s: %s" % (repo, path))
    return info


#: Gate refusals that mean a condition STOPPED HOLDING (as opposed to one that could not be read this time). On the
#: poller each is an ALERT: the repo's runners are deregistered and minting stops until the operator unblocks it.
ALERT_WORDS = {
    "public": "the repo is public",
    "internal": "the repo is internal",
    "fork": "the repo is a fork",
    "excluded": "the repo now has an excluded name",
    "forking-allowed": "an organization repo allows forking",
    "owner-unknown": "the repo's owner is neither a user nor an organization",
    "not-personal-owner": "a personal repo is not the configured owner's",
    "fork-pr-workflows-on": "fork pull requests may run workflows",
    "outside-collaborator": "a collaborator besides the owner",
    "pull-request-target": "a workflow uses pull_request_target",
    "workflow-run-pr-checkout": "a workflow_run workflow uses the triggering run's PR code",
}
#: Not a condition of the repo: the mint itself was refused (the holder's gate, or the host). Logged as an ALERT;
#: the poller re-checks at once, and that re-check names the condition.
MINT_REFUSED = {"mint-refused": "the holder or the runner host refused a mint"}

#: After this many consecutive cycles in which a repo (or the whole queue) could not be read, an ALERT says so, and
#: again every this many cycles until a clean read. It deletes nothing.
UNREADABLE_ALERT = 4


def alert_line(repo, word):
    """The one line an ALERT prints: the repo and the condition that stopped holding. Never a secret."""
    return "ALERT %s %s: %s" % (repo, word, ALERT_WORDS.get(word) or MINT_REFUSED.get(word) or word)


def gate_repo(repo, allow, github=None, personal_owner=None):
    """The whole gate. With `github`, the API half too (the minter, the laptop path)."""
    check_name(repo)
    check_allowlist(allow, repo)
    if github is not None:
        check_repo(github, repo, personal_owner)
    return repo


# --------------------------------------------------------------------------------------------------------- GitHub

class ApiError(Exception):
    def __init__(self, status, retry_after=None):
        Exception.__init__(self, "GitHub API status %s" % status)
        self.status = status
        self.retry_after = retry_after

    @property
    def transient(self):
        return self.status in (403, 429) or self.status >= 500 or self.status == 0


def urllib_transport(method, url, headers, body, timeout=30):
    """(status, headers, bytes). An HTTP error is a status, a connection failure is status 0."""
    import urllib.error
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        """urllib would replay the Authorization header to wherever a 3xx points: never follow one."""

        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as r:      # noqa: S310 - the base is pinned by GitHub()
            return r.status, dict(r.headers.items()), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, b""
    except (urllib.error.URLError, OSError):
        return 0, {}, b""


def _api_base_ok(api):
    return api.startswith("https://") or re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)", api)


class GitHub(object):
    """The few REST calls this needs. `token` is a Secret; `transport` is the test seam."""

    def __init__(self, token, api=DEFAULT_API, transport=None, clock=time.time):
        # The token goes to https://api.github.com and nowhere else. Another base is accepted only with an explicit
        # transport (the test seam), and even then only https or loopback.
        if not _api_base_ok(api) or (api.rstrip("/") != DEFAULT_API and transport is None):
            raise Refused("bad-config", "the GitHub API is pinned to %s" % DEFAULT_API)
        self._token = token
        self.api = api.rstrip("/")
        self._transport = transport or urllib_transport
        self._clock = clock

    def _call(self, method, path, body=None):
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "gb-actions", "Authorization": "Bearer " + self._token.reveal()}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, rh, raw = self._transport(method, self.api + path, headers, data)
        if status < 200 or status >= 300:
            raise ApiError(status, self._retry_after(status, rh))
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise ApiError(502)

    def _retry_after(self, status, headers):
        h = dict((str(k).lower(), v) for k, v in (headers or {}).items())
        try:
            if "retry-after" in h:
                return max(0, int(float(h["retry-after"])))
            if h.get("x-ratelimit-remaining") == "0" and "x-ratelimit-reset" in h:
                return max(0, int(float(h["x-ratelimit-reset"]) - self._clock()))
        except ValueError:
            return None
        return None

    def repo(self, repo):
        return self._call("GET", "/repos/%s" % repo)

    def runners(self, repo):
        """[(id, name)] of every self-hosted runner registered to the repo (up to 100; a full page refuses)."""
        out = self._call("GET", "/repos/%s/actions/runners?per_page=100" % repo)
        rows = out.get("runners") if isinstance(out, dict) else None
        if not isinstance(rows, list) or len(rows) >= 100:
            raise ApiError(502)
        return [(r["id"], str(r.get("name"))) for r in rows if isinstance(r, dict) and isinstance(r.get("id"), int)]

    def delete_runner(self, repo, runner_id):
        self._call("DELETE", "/repos/%s/actions/runners/%d" % (repo, int(runner_id)))

    def me(self):
        out = self._call("GET", "/user")
        login = out.get("login") if isinstance(out, dict) else None
        if not isinstance(login, str) or not login:
            raise ApiError(502)
        return login

    def fork_pr_setting(self, repo):
        return self._call("GET", "/repos/%s/actions/permissions/fork-pr-workflows-private-repos" % repo)

    def collaborators(self, repo):
        """Every collaborator's login (direct, outside and through an org). A full page cannot be judged."""
        out = self._call("GET", "/repos/%s/collaborators?affiliation=all&per_page=100" % repo)
        if not isinstance(out, list) or len(out) >= 100:
            raise ApiError(502)
        return [str(p.get("login")) for p in out if isinstance(p, dict)]

    def workflow_files(self, repo):
        """[(path, text)] for every file in .github/workflows on the default branch; none when it is absent."""
        try:
            listing = self._call("GET", "/repos/%s/contents/.github/workflows" % repo)
        except ApiError as exc:
            if exc.status == 404:
                return []
            raise
        if not isinstance(listing, list):
            raise ApiError(502)
        out = []
        for item in listing:
            if not isinstance(item, dict) or item.get("type") != "file":
                continue
            path = str(item.get("path") or "")
            if not re.match(r"^\.github/workflows/[A-Za-z0-9._-]+\Z", path):
                raise ApiError(502)
            f = self._call("GET", "/repos/%s/contents/%s" % (repo, path))
            if not isinstance(f, dict) or f.get("encoding") != "base64":
                raise ApiError(502)
            try:
                text = base64.b64decode(f.get("content") or "").decode("utf-8", "replace")
            except (ValueError, TypeError):
                raise ApiError(502)
            out.append((path, text))
        return out

    def registration_token(self, repo):
        out = self._call("POST", "/repos/%s/actions/runners/registration-token" % repo)
        tok = out.get("token") if isinstance(out, dict) else None
        if not isinstance(tok, str) or not tok:
            raise ApiError(502)
        return Secret(tok)

    def remove_token(self, repo):
        out = self._call("POST", "/repos/%s/actions/runners/remove-token" % repo)
        tok = out.get("token") if isinstance(out, dict) else None
        if not isinstance(tok, str) or not tok:
            raise ApiError(502)
        return Secret(tok)

    def jit_config(self, repo, name, labels):
        out = self._call("POST", "/repos/%s/actions/runners/generate-jitconfig" % repo,
                         {"name": name, "runner_group_id": 1, "labels": list(labels), "work_folder": "_work"})
        cfg = out.get("encoded_jit_config") if isinstance(out, dict) else None
        if not isinstance(cfg, str) or not cfg:
            raise ApiError(502)
        return Secret(cfg)

    def queued_jobs(self, repo):
        """[{"id", "labels", "run_id"}] for every queued job of every queued run."""
        runs = self._call("GET", "/repos/%s/actions/runs?status=queued&per_page=50" % repo)
        out = []
        for run in (runs.get("workflow_runs") or []) if isinstance(runs, dict) else []:
            rid = run.get("id")
            if not isinstance(rid, int):
                continue
            jobs = self._call("GET", "/repos/%s/actions/runs/%d/jobs?filter=latest&per_page=100" % (repo, rid))
            for job in (jobs.get("jobs") or []) if isinstance(jobs, dict) else []:
                if job.get("status") == "queued" and isinstance(job.get("id"), int) and not job.get("runner_id"):
                    out.append({"id": job["id"], "run_id": rid,
                                "labels": [str(x) for x in (job.get("labels") or [])]})
        return out


# ------------------------------------------------------------------------------------------- the code on stdin

_REG_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}\Z")
_B64_RE = re.compile(r"^[A-Za-z0-9+/=_-]{16,%d}\Z" % MAX_CODE)


#: How long `helper register` / `helper remove` wait for the whole code on stdin (to EOF) before refusing it, by
#: default. `helper.code_read_timeout` (5 to 300) overrides it per worker: the wrapper streams the mint straight
#: into stdin, so a worker whose mint is slow needs longer than 30 s.
CODE_READ_TIMEOUT = 30
CODE_READ_TIMEOUT_BOUNDS = (5, 300)


def read_code_bounded(stream, kind, timeout=None):
    """`read_code`, but a stdin that does not deliver a complete code (EOF) within `timeout` seconds (default
    CODE_READ_TIMEOUT) refuses as `bad-code`, so a caller that holds stdin open cannot keep the helper waiting. The
    reading thread is a daemon: the refused process exits without it."""
    import threading
    timeout = CODE_READ_TIMEOUT if timeout is None else timeout
    box = {}

    def read():
        try:
            box["code"] = read_code(stream, kind)
        except BaseException as exc:        # handed to the caller as it was raised
            box["error"] = exc
    th = threading.Thread(target=read, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise Refused("bad-code", "no complete code on stdin within %s s" % timeout)
    if "error" in box:
        raise box["error"]
    return box["code"]


def read_code(stream, kind):
    """The code from `stream` (bytes or text) as a Secret; refuses an empty, oversized or misshapen one."""
    if kind not in KINDS:
        raise Refused("bad-kind")
    raw = stream.read(MAX_CODE + 1)
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("ascii")
        except UnicodeDecodeError:
            raise Refused("bad-code", "not ascii")
    if len(raw) > MAX_CODE:
        raise Refused("bad-code", "too large")
    text = raw.strip()
    if not (_REG_RE if kind == "registration" else _B64_RE).match(text):
        raise Refused("bad-code", "empty or not the shape of a %s code" % kind)
    return Secret(text)


# ------------------------------------------------------------------------------------------------ helper config

def helper_settings(cfg):
    """The runner host's own settings, with defaults. Refuses a missing or malformed `helper` section."""
    h = cfg.get("helper")
    if not isinstance(h, dict):
        raise Refused("bad-config", "no helper section")
    os_name = h.get("os")
    host = h.get("host")
    labels = labels_for(host, os_name, h.get("extra_labels") or ())
    win = os_name == "windows"
    s = {
        "host": host, "os": os_name, "labels": labels,
        "user": h.get("user") or ("gh-runner" if os_name == "linux" else "_ghrunner" if os_name == "macos"
                                  else "gh-runner"),
        "root": h.get("root") or ("C:\\gh-actions" if win else "/opt/gh-actions"),
        "home": h.get("home") or ("C:\\gh-actions\\home" if win else "/var/lib/gb-actions/home" if os_name == "linux"
                                  else "/Users/_ghrunner"),
        "envdir": h.get("envdir") or "/run/gb-actions",
        "version": h.get("runner_version") or "",
        "sha256": (h.get("runner_sha256") or "").lower(),
        "arch": h.get("runner_arch") or ("arm64" if os_name == "macos" else "x64"),
        "url": h.get("runner_url") or "",
        "allow": h.get("allow_repos") if isinstance(h.get("allow_repos"), list) else cfg.get("allow_repos", []),
        "forbidden_paths": list(h.get("forbidden_paths") or []),
        "uid": h.get("uid"),
        "heavy_lock": h.get("heavy_lock") or "",
        "heavy_lock_wait": h.get("heavy_lock_wait", 5400),
        "heavy_lock_owner": str(h.get("heavy_lock_owner") or "root"),
        "dns_allow": list(h.get("dns_allow") or []),
        "memory_max": str(h.get("memory_max") or "2G"),
        "cpu_quota": str(h.get("cpu_quota") or "200%"),
        "tasks_max": str(h.get("tasks_max") or "512"),
        "ffmpeg_path": h.get("ffmpeg_path") or "",
        "ffmpeg_version": h.get("ffmpeg_version") or "",
        "node_major": int(h.get("node_major") or 22),
        "min_free_mb": int(h.get("min_free_mb") or 3072),
        "jit_idle_max": int(h.get("jit_idle_max") or 900),
        "uid_scan_timeout": h.get("uid_scan_timeout", UID_SCAN_TIMEOUT),
        "code_read_timeout": h.get("code_read_timeout"),       # None: CODE_READ_TIMEOUT
        "uid_scan_max_age_hours": h.get("uid_scan_max_age_hours", 24),
        "uid_census_timeout": h.get("uid_census_timeout", UID_CENSUS_TIMEOUT),
        "uid_census": h.get("uid_census", True),
        "uid_walk_read_max": h.get("uid_walk_read_max") or "",
        "uid_walk_read_iops": h.get("uid_walk_read_iops") or 0,
        "foreign_scan_timeout": h.get("foreign_scan_timeout", FOREIGN_SCAN_TIMEOUT),
        "admin_user": h.get("admin_user") or "gh-admin",
        "homes": h.get("slot_homes") or ("/var/lib/gb-actions/homes" if os_name == "linux" else ""),
        "uid_min": h.get("slot_uid_min", 1201),
        "uid_max": h.get("slot_uid_max", 1299),
        "max_slots": h.get("max_slots", 6),
        "repos": h.get("repos") if isinstance(h.get("repos"), dict) else {},
        "bin": h.get("bin") or "/usr/local/bin/gb-actions",
        "config_path": h.get("config_path") or "/etc/gb-actions/config.json",
    }
    if not win:
        _check_posix_paths(s)
        _check_limits(s)
        _check_slot_settings(s)
    for k in ("user", "admin_user"):
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_-]{0,31}\Z", s[k]):
            raise Refused("bad-config", "helper.%s: a user name" % k)
    if not s["url"] and s["version"]:
        plat = {"linux": "linux", "macos": "osx", "windows": "win"}[os_name]
        ext = "zip" if win else "tar.gz"
        s["url"] = ("https://github.com/actions/runner/releases/download/v%s/actions-runner-%s-%s-%s.%s"
                    % (s["version"], plat, s["arch"], s["version"], ext))
    return s


#: Trees a runner root or home must not be in: the system's own. /var/lib is refused except /var/lib/gb-actions/.
_SYSTEM_TREES = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/boot", "/proc", "/sys",
                 "/dev", "/run", "/home", "/root", "/var/lib")
_SYSTEM_EXACT = ("/", "/var", "/opt", "/srv", "/tmp", "/mnt", "/media")
_GB_VAR_LIB = "/var/lib/gb-actions"


def _under(path, tree):
    return path == tree or path.startswith(tree.rstrip("/") + "/")


def _check_posix_paths(s):
    """`root` and `home` are what root creates, chowns and wipes: absolute, normalized, outside the system's trees
    (except under /var/lib/gb-actions/), and neither inside the other. The env dir is absolute too."""
    for key in ("root", "home"):
        p = s[key]
        if not isinstance(p, str) or not p.startswith("/") or os.path.normpath(p) != p:
            raise Refused("bad-config", "helper.%s must be an absolute, normalized path" % key)
        if p in _SYSTEM_EXACT or (any(_under(p, t) for t in _SYSTEM_TREES) and not
                                  (_under(p, _GB_VAR_LIB) and p != _GB_VAR_LIB)):
            raise Refused("bad-config", "helper.%s is a system directory or inside one: %s" % (key, p))
    if _under(s["home"], s["root"]) or _under(s["root"], s["home"]):
        raise Refused("bad-config", "helper.root and helper.home must not contain each other")
    for key in ("envdir", "heavy_lock", "ffmpeg_path", "bin", "config_path"):
        p = s[key]
        if p and (not p.startswith("/") or os.path.normpath(p) != p or not SAFE_WORD.match(p)):
            raise Refused("bad-config", "helper.%s must be an absolute, normalized plain path" % key)


def _check_slot_settings(s):
    """The per-repo slots: where their homes go (same rules as `home`, apart from root and the shared home), the uid
    range a slot user is given an explicit uid from, the cap, and the per-repo options (`docker`)."""
    p = s["homes"]
    if p:
        if not isinstance(p, str) or not p.startswith("/") or os.path.normpath(p) != p or not SAFE_WORD.match(p):
            raise Refused("bad-config", "helper.slot_homes must be an absolute, normalized plain path")
        if p in _SYSTEM_EXACT or (any(_under(p, t) for t in _SYSTEM_TREES) and not
                                  (_under(p, _GB_VAR_LIB) and p != _GB_VAR_LIB)):
            raise Refused("bad-config", "helper.slot_homes is a system directory or inside one: %s" % p)
        for other in (s["root"], s["home"]):
            if _under(p, other) or _under(other, p):
                raise Refused("bad-config", "helper.slot_homes must not contain, or be inside, root or home")
    lo, hi = s["uid_min"], s["uid_max"]
    if not (isinstance(lo, int) and isinstance(hi, int) and not isinstance(lo, bool) and not isinstance(hi, bool)
            and 100 <= lo <= hi < 60000):
        raise Refused("bad-config", "helper.slot_uid_min/slot_uid_max: a uid range, e.g. 1201-1299")
    for key, hi in (("uid_scan_timeout", 86400), ("uid_census_timeout", 86400), ("foreign_scan_timeout", 86400),
                    ("uid_scan_max_age_hours", 168)):
        v = s[key]
        if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= hi:
            raise Refused("bad-config", "helper.%s: a whole number from 1 to %d" % (key, hi))
    if not isinstance(s["uid_census"], bool):
        raise Refused("bad-config", "helper.uid_census: true or false")
    if s["uid_walk_read_max"] and _rate_bytes(s["uid_walk_read_max"]) < (1 << 20):
        raise Refused("bad-config", "helper.uid_walk_read_max: a read rate for systemd of at least 1M, e.g. \"20M\"")
    v = s["uid_walk_read_iops"]
    if v and not (isinstance(v, int) and not isinstance(v, bool) and 10 <= v <= 100000):
        raise Refused("bad-config", "helper.uid_walk_read_iops: a whole number of reads a second, 10 to 100000")
    v, (lo, hi) = s["code_read_timeout"], CODE_READ_TIMEOUT_BOUNDS
    if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi):
        raise Refused("bad-config", "helper.code_read_timeout: a whole number from %d to %d" % (lo, hi))
    m = s["max_slots"]
    if not isinstance(m, int) or isinstance(m, bool) or m < 1:
        raise Refused("bad-config", "helper.max_slots: a whole number, 1 or more")
    for repo, opts in s["repos"].items():
        if not isinstance(repo, str) or not REPO_RE.match(repo) or not isinstance(opts, dict):
            raise Refused("bad-config", "helper.repos: {OWNER/NAME: {\"docker\": true|false, "
                          "\"heavy_lock\": true|false}}")
        for key in ("docker", "heavy_lock"):
            if not isinstance(opts.get(key, key == "heavy_lock"), bool):
                raise Refused("bad-config", "helper.repos.%s.%s: true or false" % (repo, key))


def _check_limits(s):
    if not re.match(r"^(\d+[KMGT]?|infinity)\Z", s["memory_max"]):
        raise Refused("bad-config", "helper.memory_max, e.g. 2G")
    if not re.match(r"^\d+%\Z", s["cpu_quota"]):
        raise Refused("bad-config", "helper.cpu_quota, e.g. 200%")
    if not re.match(r"^\d+\Z", s["tasks_max"]):
        raise Refused("bad-config", "helper.tasks_max, e.g. 512")
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,31}\Z", s["heavy_lock_owner"]):
        raise Refused("bad-config", "helper.heavy_lock_owner: a user name or uid")
    if not isinstance(s["heavy_lock_wait"], int) or s["heavy_lock_wait"] < 0:
        raise Refused("bad-config", "helper.heavy_lock_wait, seconds")
    for a in s["dns_allow"]:
        try:
            ipaddress.ip_network(str(a), strict=False)
        except ValueError:
            raise Refused("bad-config", "helper.dns_allow holds addresses")
    if s["ffmpeg_version"] and not SAFE_WORD.match(s["ffmpeg_version"]):
        raise Refused("bad-config", "helper.ffmpeg_version")


def slot_for(repo, kind):
    """The runner directory name under the root: one per repo for a registration, one shared for JIT."""
    if kind == "jit":
        return "jit"
    return "repo-" + re.sub(r"[^a-z0-9-]+", "-", repo.lower().replace("/", "--")).strip("-")[:80]


#: A slot's account: `ghr-` and the first 10 hex characters of sha256 of the lower-cased OWNER/NAME (14 characters,
#: inside the 32-character limit whatever the repo is called).
SLOT_USER_RE = re.compile(r"^ghr-[0-9a-f]{10}\Z")
SLOT_DIR_RE = re.compile(r"^repo-[a-z0-9][a-z0-9-]{0,79}\Z")
#: `find / -xdev -uid N` before a uid is given to a slot: a hard cap, and a scan that cannot finish refuses.
UID_SCAN_TIMEOUT = 600
#: The daily census of every uid and gid that owns a file on the root filesystem (`helper scan`): its own cap.
UID_CENSUS_TIMEOUT = 3600


def slot_hash(repo):
    return hashlib.sha256(repo.lower().encode("utf-8")).hexdigest()[:10]


def slot_user(repo):
    """The system account a registered runner for `repo` runs as: one per repo, never shared."""
    return "ghr-" + slot_hash(repo)


def slot_home(s, repo):
    return s["homes"].rstrip("/") + "/" + slot_hash(repo)


def repo_docker(s, repo):
    """True when the WORKER's own config marks `repo` `"docker": true` (helper.repos, matched case-insensitively)."""
    for name, opts in (s.get("repos") or {}).items():
        if name.lower() == repo.lower():
            return bool(opts.get("docker", False))
    return False


def repo_heavy_lock(s, repo):
    """False only when the WORKER's own config marks `repo` `"heavy_lock": false` (helper.repos, matched
    case-insensitively): that repo's slot hook takes no heavy-job lock, so a light job never queues behind the
    host's heavy work. Every other repo, and every one-job runner, takes it."""
    for name, opts in (s.get("repos") or {}).items():
        if name.lower() == repo.lower():
            return opts.get("heavy_lock", True) is not False
    return True


def _j(s, *parts):
    sep = "\\" if s["os"] == "windows" else "/"
    return sep.join([s["root"].rstrip(sep)] + list(parts))


def _dist(s):
    return _j(s, "dist", s["version"] or "unset")


def _fill(template, **values):
    out = template
    for k, v in values.items():
        out = out.replace("@%s@" % k.upper(), v)
    return out


# ------------------------------------------------------------------------------------------- generated files (POSIX)

HOOK_SH = """#!/bin/sh
# gb-actions job-completed hook (ACTIONS_RUNNER_HOOK_JOB_COMPLETED). Runs as the runner user after every job:
# wipes the job's work directory and the runner user's home, so the next job starts clean. Paths are fixed
# when the hook is written; the workspace from the environment is used only if it lies under the runner root.
set -u
root='@ROOT@'
home='@HOME@'
# release the heavy-job lock taken by job-started.sh: its holder exits within a second of the marker going
rm -f -- "$home/.gb-actions-heavy-held"
ws="${RUNNER_WORKSPACE:-}"
work="${ws%/*}"
case "$work" in
  "$root"/*/_work) ;;
  *) echo "gb-actions hook: the workspace is not under $root; the work directory was not wiped" >&2; work="" ;;
esac
if [ -n "$work" ] && [ -d "$work" ]; then
  find "$work" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2>/dev/null || true
fi
if [ -d "$home" ]; then
  find "$home" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2>/dev/null || true
fi
exit 0
"""

HOOK_STARTED_SH = """#!/bin/sh
# gb-actions job-started hook (ACTIONS_RUNNER_HOOK_JOB_STARTED). Runs as the runner user before every job: takes the
# host's heavy-job lock, so a job and the host's other heavy work (builds, installs) run one at a time.
# NEVER FAIL OPEN: a missing lock file is created (O_CREAT|O_EXCL, mode 0600) where this user can create it; when it
# cannot be created, read or taken within the wait, the hook fails and so does the job. (On a runner host the unit's
# root ExecStartPre creates the shared lock before the runner starts; see ensure-heavy-lock.sh.)
# A background holder keeps the lock until job-completed.sh removes its marker, or until the process that ran this
# hook (the runner's worker for this job) exits, which is how a CANCELLED job lets go. The holder never keeps the
# hook's output open: the runner waits for that to close before the job starts.
set -u
lock='@LOCK@'
wait='@WAIT@'
marker='@HOME@/.gb-actions-heavy-held'
# a job began: a one-job runner with this mark is never reaped as idle (helper check)
( : > '@HOME@/.gb-actions-job-started' ) 2>/dev/null || { echo "gb-actions hook: cannot mark the job started" >&2; exit 1; }
[ -n "$lock" ] || exit 0
if [ ! -e "$lock" ] && [ ! -L "$lock" ]; then
  ( umask 077; set -C; : > "$lock" ) 2>/dev/null
fi
if [ -L "$lock" ] || [ ! -f "$lock" ] || [ ! -r "$lock" ]; then
  echo "gb-actions hook: the heavy-job lock $lock is missing, not a plain file, or unreadable; the job does not run" >&2
  exit 1
fi
if ! command -v flock >/dev/null 2>&1; then
  echo "gb-actions hook: flock is not installed; the job does not run" >&2
  exit 1
fi
worker=$PPID
rm -f -- "$marker" "$marker.timeout"
echo "gb-actions hook: waiting for the heavy-job lock (up to ${wait}s)" >&2
(
  if flock -w "$wait" 9; then
    : > "$marker"
    while [ -e "$marker" ] && kill -0 "$worker" 2>/dev/null; do sleep 1; done
    rm -f -- "$marker"
  else
    : > "$marker.timeout"
  fi
) 9<"$lock" </dev/null >/dev/null 2>&1 &
holder=$!
while [ ! -e "$marker" ] && [ ! -e "$marker.timeout" ] && kill -0 "$holder" 2>/dev/null; do sleep 1; done
if [ -e "$marker" ]; then
  exit 0
fi
rm -f -- "$marker.timeout"
echo "gb-actions hook: the heavy-job lock was not free within ${wait}s; the job does not run" >&2
exit 1
"""

ENSURE_LOCK_SH = """#!/bin/sh
# gb-actions: before a runner unit starts (ExecStartPre=+, as root), make sure the host's heavy-job lock file exists,
# so the unit can bind it and every job can take it. Created with O_EXCL (never through a planted link), owned by the
# account whose other heavy work takes the same lock (heavy_lock_owner), mode 0644 so the runner user can open it to
# lock it. A link, or anything but a plain file, refuses, and the unit does not start: never fail open.
set -u
lock='@LOCK@'
owner='@LOCKOWNER@'
[ -n "$lock" ] || exit 0
if [ -L "$lock" ]; then echo "gb-actions: $lock is a symlink" >&2; exit 1; fi
if [ ! -e "$lock" ]; then
  ( umask 022; set -C; : > "$lock" ) || exit 1
  chown -- "$owner" "$lock" || exit 1
fi
if [ -L "$lock" ] || [ ! -f "$lock" ]; then echo "gb-actions: $lock is not a plain file" >&2; exit 1; fi
exit 0
"""

WIPE_SLOT_SH = """#!/bin/sh
# gb-actions: after a one-job runner stops (systemd ExecStopPost, as root), delete its whole runner directory
# and empty the runner user's home. The slot name is a single path component.
set -u
root='@ROOT@'
home='@HOME@'
slot="${1:-}"
case "$slot" in ""|*/*|.*) echo "gb-actions wipe: bad slot" >&2; exit 2 ;; esac
rm -rf -- "$root/$slot"
rm -f -- '@ENVDIR@'/"$slot".env
if [ -d "$home" ]; then
  find "$home" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2>/dev/null || true
fi
exit 0
"""

HOOK_SLOT_SH = """#!/bin/sh
# gb-actions job-completed hook for ONE slot (ACTIONS_RUNNER_HOOK_JOB_COMPLETED, set by that slot's unit drop-in).
# Runs as the slot's own user after every job: releases the heavy-job lock, empties THIS slot's work directory and
# THIS slot's home, and nothing else. Both paths are fixed when root writes the hook; nothing from the job is used.
set -u
work='@WORK@'
home='@HOME@'
# release the heavy-job lock taken by job-started.sh: its holder exits within a second of the marker going
rm -f -- "$home/.gb-actions-heavy-held"
if [ -d "$work" ] && [ ! -L "$work" ]; then
  find "$work" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2>/dev/null || true
fi
if [ -d "$home" ] && [ ! -L "$home" ]; then
  find "$home" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2>/dev/null || true
fi
exit 0
"""

SLOT_DROPIN = """# gb-actions: the slot for @REPO@ (written by `helper register`, root-owned; removed with the slot)
[Service]
User=@USER@
Group=@USER@
Environment=HOME=@HOME@
Environment=ACTIONS_RUNNER_HOOK_JOB_STARTED=@HOOKS@/job-started.sh
Environment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=@HOOKS@/job-completed.sh
# the empty line resets the template's list: this slot writes its own directory and its own home, nothing else
ReadWritePaths=
ReadWritePaths=@SDIR@ @HOME@
"""


#: Link-local and private ranges, IPv4 and IPv6: a job reaches the internet, not the LAN (loopback stays open).
DENY_RANGES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")


def unit_hardening(s):
    """The sandbox both units share. ProtectSystem=strict makes everything read-only but the slot and the home;
    IPAddressDeny keeps jobs off the LAN (IPAddressAllow for a LAN DNS resolver wins over it); the limits cap one
    runner; the heavy-job lock, which PrivateTmp would hide, is bound in read-only."""
    lines = [
        "Environment=ACTIONS_RUNNER_HOOK_JOB_STARTED=%s" % _j(s, "bin", "job-started.sh"),
        "Environment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s" % _j(s, "bin", "job-completed.sh"),
    ]
    if s.get("ffmpeg_path"):
        lines.append("Environment=GB_ACTIONS_FFMPEG=%s" % s["ffmpeg_path"])
    lines += [
        "KillMode=control-group",
        "NoNewPrivileges=yes",
        "PrivateTmp=yes",
        # a private /dev/shm (browsers need one; it must not be the host's, which every slot would share) and no
        # sight of other accounts' processes in /proc
        "TemporaryFileSystem=/dev/shm:mode=1777",
        "ProtectProc=invisible",
        "ProtectHome=yes",
        "ProtectSystem=strict",
        "ReadWritePaths=%s/%%i %s" % (s["root"], s["home"]),
        "IPAddressDeny=%s" % " ".join(DENY_RANGES),
    ]
    if s.get("dns_allow"):
        lines.append("IPAddressAllow=%s" % " ".join(str(a) for a in s["dns_allow"]))
    lines += ["MemoryMax=%s" % s["memory_max"], "CPUQuota=%s" % s["cpu_quota"], "TasksMax=%s" % s["tasks_max"]]
    if s.get("heavy_lock"):
        # created by root before the runner starts, then bound in; no `-`: without the file the unit does not start
        lines.append("ExecStartPre=+%s" % _j(s, "bin", "ensure-heavy-lock.sh"))
        lines.append("BindReadOnlyPaths=%s" % s["heavy_lock"])
    return "\n".join(lines) + "\n"


UNIT_JIT = """[Unit]
Description=GitHub Actions one-job runner %i (gb-actions)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=@USER@
Group=@USER@
WorkingDirectory=@ROOT@/%i
Environment=HOME=@HOME@
EnvironmentFile=@ENVDIR@/%i.env
ExecStartPost=+/bin/rm -f @ENVDIR@/%i.env
ExecStart=@ROOT@/%i/run.sh
ExecStopPost=+@ROOT@/bin/wipe-slot.sh %i
Restart=no
"""

UNIT_SCAN = """[Unit]
Description=gb-actions: scan the system trees for files a non-root account owns (daily)

[Service]
Type=oneshot
ExecStart=@BIN@ --config @CONFIG@ helper scan
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=@TIMEOUT@
# a root READ of the root filesystem that writes two cache files: nothing else is writable, reachable or needed.
# The census must see the real /home, /root and /tmp (an orphaned uid's files can be anywhere on the root
# filesystem), so those are read-only, not hidden: no PrivateTmp, ProtectHome=read-only.
NoNewPrivileges=yes
PrivateDevices=yes
ProtectHome=read-only
ProtectSystem=strict
ReadWritePaths=@ROOT@/state
PrivateNetwork=yes
IPAddressDeny=any
RestrictAddressFamilies=AF_UNIX
MemoryMax=256M
# a walk of / fills the dentry and inode caches charged to this unit: at the cap it must reclaim, never swap (farm-a,
# 2026-12-04: it swapped on a single HDD for 46 min and starved an encoder). IOSchedulingClass=idle above is honoured
# only by the BFQ scheduler; on mq-deadline or none it changes nothing, so a host that cannot afford the walk sets
# helper.uid_census false.
MemorySwapMax=0
CPUQuota=50%
TasksMax=16
"""

TIMER_SCAN = """[Unit]
Description=gb-actions: daily system-file ownership scan

[Timer]
OnCalendar=daily
RandomizedDelaySec=3600
Persistent=true

[Install]
WantedBy=timers.target
"""

UNIT_REG = """[Unit]
Description=GitHub Actions runner %i, registered once (gb-actions)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=@USER@
Group=@USER@
WorkingDirectory=@ROOT@/%i
Environment=HOME=@HOME@
ExecStart=@ROOT@/%i/run.sh
Restart=always
RestartSec=5
"""


def linux_files(s):
    """{path: (text, mode)} for the root-owned files a Linux runner host needs."""
    v = dict(root=s["root"], home=s["home"], user=s["user"], envdir=s["envdir"], lock=s.get("heavy_lock", ""),
             wait=str(s.get("heavy_lock_wait", 5400)), lockowner=s.get("heavy_lock_owner", "root"))
    hard = unit_hardening(s)
    return {
        _j(s, "bin", "job-started.sh"): (_fill(HOOK_STARTED_SH, **v), 0o755),
        _j(s, "bin", "ensure-heavy-lock.sh"): (_fill(ENSURE_LOCK_SH, **v), 0o755),
        _j(s, "bin", "job-completed.sh"): (_fill(HOOK_SH, **v), 0o755),
        _j(s, "bin", "wipe-slot.sh"): (_fill(WIPE_SLOT_SH, **v), 0o755),
        "/etc/systemd/system/gb-actions-jit@.service": (_fill(UNIT_JIT, **v) + hard, 0o644),
        "/etc/systemd/system/gb-actions-runner@.service": (_fill(UNIT_REG, **v) + hard, 0o644),
        "/etc/systemd/system/gb-actions-scan.service": (_fill(UNIT_SCAN, bin=s["bin"], config=s["config_path"],
                                                              root=s["root"], timeout=str(
                                                                  s["foreign_scan_timeout"] + s["uid_census_timeout"]
                                                                  + 300)), 0o644),
        "/etc/systemd/system/gb-actions-scan.timer": (TIMER_SCAN, 0o644),
    }


def slot_hooks_dir(s, slot):
    return _j(s, "bin", "slots", slot)


def slot_dropin_dir(slot):
    return "/etc/systemd/system/gb-actions-runner@%s.service.d" % slot


def slot_files(s, slot, entry):
    """{path: (text, mode)} for one slot's root-owned files: its two hooks (paths fixed to this slot) and the unit
    drop-in that runs the shared template as this slot's user, with only this slot's dir and home writable."""
    sdir, hooks, home = _j(s, slot), slot_hooks_dir(s, slot), entry["home"]
    # a repo marked "heavy_lock": false gets a hook with no lock (the hook's own empty-lock path); written at register
    lock = s.get("heavy_lock", "") if repo_heavy_lock(s, entry["repo"]) else ""
    v = dict(lock=lock, wait=str(s.get("heavy_lock_wait", 5400)), home=home, work=sdir + "/_work")
    return {
        hooks + "/job-started.sh": (_fill(HOOK_STARTED_SH, **v), 0o755),
        hooks + "/job-completed.sh": (_fill(HOOK_SLOT_SH, **v), 0o755),
        slot_dropin_dir(slot) + "/gb-actions-slot.conf": (_fill(SLOT_DROPIN, repo=entry["repo"], user=entry["user"],
                                                                home=home, hooks=hooks, sdir=sdir), 0o644),
    }


# ------------------------------------------------------------------------------------------------- slot state

def slots_path(s):
    return _j(s, "state", "slots.json")


def _valid_entry(s, slot, e):
    return (isinstance(e, dict) and SLOT_DIR_RE.match(slot or "") and isinstance(e.get("repo"), str)
            and REPO_RE.match(e["repo"]) and slot_for(e["repo"], "registration") == slot
            and e.get("user") == slot_user(e["repo"]) and isinstance(e.get("uid"), int)
            and not isinstance(e.get("uid"), bool) and e.get("home") == slot_home(s, e["repo"])
            and isinstance(e.get("docker", False), bool))


def read_slots(s, lstat=os.lstat, euid=None, opener=open):
    """The slot map from the root-owned `<root>/state/slots.json`: {slot dir: {repo, user, uid, home, docker}}.
    No file is no slot. A link, a file root does not own alone (under root), or any malformed entry refuses: a
    damaged map fails closed, never open."""
    path = slots_path(s)
    try:
        st = lstat(path)
    except OSError:
        return {}
    euid = _euid() if euid is None else euid
    if not stat_mod.S_ISREG(st.st_mode) or (euid == 0 and (st.st_uid != 0 or st.st_mode & 0o077)):
        raise Refused("step-failed", "%s must be a plain file, root-owned, mode 0600" % path)
    try:
        with opener(path, encoding="utf-8") as h:
            data = json.load(h)
    except (OSError, ValueError):
        raise Refused("step-failed", "%s cannot be read" % path)
    slots = data.get("slots") if isinstance(data, dict) else None
    if not isinstance(slots, dict) or not all(_valid_entry(s, k, v) for k, v in slots.items()):
        raise Refused("step-failed", "%s is not a valid slot map" % path)
    users = [v["user"] for v in slots.values()]
    uids = [v["uid"] for v in slots.values()]
    if len(set(users)) != len(users) or len(set(uids)) != len(uids):
        raise Refused("step-failed", "%s gives one account or uid to two slots" % path)
    return {k: dict(v, docker=bool(v.get("docker", False))) for k, v in slots.items()}


def slots_text(slots):
    return json.dumps({"version": 1, "slots": slots}, indent=2, sort_keys=True) + "\n"


def _rate_bytes(v):
    """A systemd byte rate ("512K", "20M", "1G", digits) as bytes a second; 0 for anything else."""
    m = re.match(r"([1-9][0-9]{0,5})([KMG]?)\Z", v) if isinstance(v, str) else None
    return int(m.group(1)) << {"": 0, "K": 10, "M": 20, "G": 30}[m.group(2)] if m else 0


def walk_prefix(s, which=shutil.which):
    """What the register-time walk of / runs under (Bosun N1 on 31499415): `nice -n19`, `ionice -c3` (the idle
    class; only BFQ honours it) where ionice exists, and with `helper.uid_walk_read_max` set, a transient systemd
    scope capping its reads (`IOReadBandwidthMax=/ RATE`, the root filesystem's device). A scope keeps the walk in
    the caller's process group, so the hard timeout still kills it; a scope that cannot start fails the walk, and
    the uid check refuses. `helper.uid_walk_read_iops` caps reads a second instead (IOReadIOPSMax; a byte rate
    does not cap an HDD's seeks). A scope is no longer the helper's cgroup, so a SIGKILLed helper cannot kill it:
    the scope carries its own RuntimeMaxSec, the walk's timeout plus 30 s (Bosun D2 on bb541f3e)."""
    pre = []
    caps = []
    if s.get("uid_walk_read_max"):
        caps += ["-p", "IOReadBandwidthMax=/ %s" % s["uid_walk_read_max"]]
    if s.get("uid_walk_read_iops"):
        caps += ["-p", "IOReadIOPSMax=/ %d" % s["uid_walk_read_iops"]]
    if caps:
        pre += (["systemd-run", "--scope", "--quiet", "--collect", "-p",
                 "RuntimeMaxSec=%d" % (int(s.get("uid_scan_timeout") or UID_SCAN_TIMEOUT) + 30)] + caps)
    if which("ionice"):
        pre += ["ionice", "-c3"]
    return pre + ["nice", "-n19"]


class SystemAccounts(object):
    """The host's accounts, read-only: what a slot's uid is checked against before it is given out."""

    def __init__(self, find=None, census=None, timeout=UID_SCAN_TIMEOUT, prefix=()):
        self._find = find or _bounded_find
        self._census = census or (lambda: None)
        self._timeout = timeout
        self._prefix = list(prefix)          # walk_prefix(s): the live walk at the lowest priority
        self.cleared_by = None

    def user_uid(self, name):
        return _uid_of(name)

    def uid_taken(self, uid):
        """True when `uid` is a user's or a group's, or owns any file on the root filesystem
        (`find / -xdev -uid N -o -gid N`): an orphaned uid a new account would adopt with every file it owns."""
        try:
            import grp
            import pwd
        except ImportError:
            raise Refused("unsupported-os", "no passwd database")
        for lookup in (pwd.getpwuid, grp.getgrgid):
            try:
                lookup(uid)
                return True
            except KeyError:
                pass
        census = self._census()
        if census is not None:
            # the helper's own complete, fresh census of the root filesystem answers without a walk
            self.cleared_by = "census"
            return uid in census["uids"] or uid in census["gids"]
        self.cleared_by = "find"
        lines, status = self._find(self._prefix + ["find", "/", "-xdev", "(", "-uid", str(uid), "-o", "-gid",
                                                   str(uid), ")", "-print", "-quit"],
                                   limit=0, timeout=self._timeout, vanish_ok=True)
        if status == "limit" or [l for l in lines if l]:
            return True
        if status == "complete":
            return False
        raise Refused("step-failed", "could not check that uid %d owns no file (%s)" % (uid, status))


def helper_lock_path(s):
    return _j(s, "state", "helper.lock")


class helper_lock(object):
    """One exclusive `flock` per runner host, held across the whole of `helper register` and `helper remove` (from
    reading the slot map to the end of the plan), so two concurrent runs cannot both pass the cap and the Docker
    rule. The lock file is root's, in the root-only state directory, opened with O_NOFOLLOW (a planted link
    refuses); under root, a state directory or lock file that is not root's alone refuses."""

    def __init__(self, s, euid=None):
        self.path = helper_lock_path(s)
        self.euid = _euid() if euid is None else euid
        self.fd = None

    def __enter__(self):
        import fcntl
        state = os.path.dirname(self.path)
        # the state directory and its parent (the runner root): plain directories (lstat: never a link), not
        # group/other-writable, and (as root) root's, before the lock file in them is opened
        for d in (os.path.dirname(state), state):
            try:
                st = os.lstat(d)
            except OSError:
                raise Refused("step-failed", "no directory %s (run `helper install`)" % d)
            if (not stat_mod.S_ISDIR(st.st_mode) or st.st_mode & 0o022
                    or (self.euid == 0 and st.st_uid != 0)):
                raise Refused("step-failed", "%s must be a root-owned directory (not a link), not "
                                             "group/other-writable" % d)
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                         0o600)
        except OSError as exc:
            raise Refused("step-failed", "cannot open the helper lock %s (%s)" % (self.path, exc.strerror))
        st = os.fstat(fd)
        if not stat_mod.S_ISREG(st.st_mode) or (self.euid == 0 and (st.st_uid != 0 or st.st_mode & 0o077)):
            os.close(fd)
            raise Refused("step-failed", "%s must be a plain file, root-owned, mode 0600" % self.path)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.fd = fd
        return self

    def __exit__(self, *exc):
        import fcntl
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None
        return False


def docker_group_members():
    """Every account in the host's REAL `docker` group: its listed members and every account whose primary group it
    is (what `getent group docker` and `getent passwd` say). No docker group is no member."""
    try:
        import grp
        import pwd
    except ImportError:
        return []
    try:
        g = grp.getgrnam("docker")
    except KeyError:
        return []
    return sorted(set(list(g.gr_mem) + [p.pw_name for p in pwd.getpwall() if p.pw_gid == g.gr_gid]))


def claim_slot(s, repo, slots, accounts):
    """This repo's slot entry, and whether its account must be created. An account that already exists is used only
    when the slot map says it is this slot's, with the same uid; a new one gets the first uid in the range that no
    slot, user or group holds and that owns no file."""
    slot, user, home = slot_for(repo, "registration"), slot_user(repo), slot_home(s, repo)
    entry = slots.get(slot)
    if entry is not None and entry["repo"].lower() != repo.lower():
        raise Refused("step-failed", "slot %s already belongs to another repo" % slot)
    for k, e in slots.items():
        if k != slot and e["user"] == user:
            raise Refused("step-failed", "account %s already belongs to slot %s" % (user, k))
    base = {"repo": repo, "user": user, "home": home, "docker": repo_docker(s, repo)}
    have = accounts.user_uid(user)
    if have is not None:
        if entry is None or entry["uid"] != have:
            raise Refused("step-failed", "the account %s exists and is not this slot's (see %s)"
                          % (user, slots_path(s)))
        return dict(base, uid=have), False
    used = set(e["uid"] for k, e in slots.items() if k != slot)
    for uid in range(s["uid_min"], s["uid_max"] + 1):
        if uid not in used and not accounts.uid_taken(uid):
            return dict(base, uid=uid), True
    raise Refused("step-failed", "no unused uid in %d-%d" % (s["uid_min"], s["uid_max"]))


# --------------------------------------------------------------------------------------------------------- plans

def _check_install_inputs(s):
    if not re.match(r"^\d+\.\d+\.\d+\Z", s["version"]):
        raise Refused("bad-config", "helper.runner_version must be pinned (e.g. 2.321.0)")
    if not re.match(r"^[0-9a-f]{64}\Z", s["sha256"]):
        raise Refused("bad-config", "helper.runner_sha256 must be the 64-hex sha256 of the runner archive")
    if not s["url"].startswith("https://"):
        raise Refused("bad-config", "runner_url must be https")


def install_plan(s):
    """The one-time setup of a runner host, as steps. Printed without --yes; executed with it."""
    _check_install_inputs(s)
    if s["os"] == "linux":
        return _install_linux(s)
    raise Refused("unsupported-os", s["os"])


def _install_linux(s):
    root, home, user, dist = s["root"], s["home"], s["user"], _dist(s)
    tarball = _j(s, "dist", "actions-runner-%s.tar.gz" % s["version"])
    steps = [
        ("mkdir", os.path.dirname(home), {"mode": 0o755, "if_missing": True}),
        ("run", ["useradd", "--system", "--user-group", "--home-dir", home, "--create-home",
                 "--shell", "/usr/sbin/nologin", user], {"unless_user": user}),
        ("run", ["chmod", "0700", home], {}),
        ("run", ["chown", "%s:%s" % (user, user), home], {}),
        ("mkdir", s["homes"], {"mode": 0o755, "if_missing": True}),
        ("mkdir", root, {"mode": 0o755}),
        ("mkdir", _j(s, "bin"), {"mode": 0o755}),
        ("mkdir", _j(s, "dist"), {"mode": 0o755}),
        ("mkdir", _j(s, "state"), {"mode": 0o700}),
        ("mkdir", s["envdir"], {"mode": 0o700}),
        ("fetch", s["url"], {"dest": tarball, "sha256": s["sha256"]}),
        ("mkdir", dist, {"mode": 0o755}),
        ("run", ["tar", "-xzf", tarball, "-C", dist, "--no-same-owner"], {}),
        ("run", ["chown", "-R", "root:root", dist], {}),
        ("run", ["chmod", "-R", "go-w", dist], {}),
    ]
    for path, (text, mode) in sorted(linux_files(s).items()):
        steps.append(("write", path, {"text": text, "mode": mode}))
    steps.append(("run", ["systemctl", "daemon-reload"], {}))
    steps.append(("run", ["systemctl", "enable", "--now", "gb-actions-scan.timer"], {}))
    return steps


def register_plan(s, repo, kind, entry=None, new_user=True, slots_after=None):
    """The steps that configure and start a runner for `repo`. The code is referenced only by the env var
    it goes into (`secret_env`), never placed in the plan. A registration runs in the repo's own slot (`entry`,
    from `claim_slot`; without one, a preview with the first uid of the range, for printing and tests)."""
    if kind not in KINDS:
        raise Refused("bad-kind")
    if not re.match(r"^\d+\.\d+\.\d+\Z", s["version"]):
        raise Refused("bad-config", "helper.runner_version must be pinned")
    if s["os"] == "linux":
        if kind == "registration":
            if entry is None:
                entry = {"repo": repo, "user": slot_user(repo), "uid": s["uid_min"], "home": slot_home(s, repo),
                         "docker": repo_docker(s, repo)}
            if slots_after is None:
                slots_after = {slot_for(repo, kind): entry}
            return _register_slot(s, repo, entry, new_user, slots_after)
        return _register_linux(s, repo, kind)
    raise Refused("unsupported-os", s["os"])


def runner_name(s, repo):
    """A registered runner's name: the host and the repo, e.g. `host-a-owner--name`."""
    return ("%s-%s" % (s["host"], slot_for(repo, "registration")[len("repo-"):]))[:64]


def _register_linux(s, repo, kind):
    slot = slot_for(repo, kind)
    sdir = _j(s, slot)
    if kind == "jit":
        unit = "gb-actions-jit@%s.service" % slot
        envfile = "%s/%s.env" % (s["envdir"], slot)
        return [
            ("require-inactive", unit, {}),
            ("rmtree", sdir, {}),
            ("copytree", _dist(s), {"dest": sdir}),
            ("run", ["chown", "-R", "%s:%s" % (s["user"], s["user"]), sdir], {}),
            ("secret-file", envfile, {"var": "ACTIONS_RUNNER_INPUT_JITCONFIG"}),
            ("run", ["systemctl", "start", unit], {"cleanup": envfile}),
        ]
    raise Refused("bad-kind", "a registered runner runs in its own slot (_register_slot)")


def _register_slot(s, repo, entry, new_user, slots_after):
    """A registered runner in the repo's own slot: its own account (explicit uid, no login shell, no sudo, no key),
    its own 0700 home and 0700 runner dir, its own hooks, and a drop-in that runs the shared unit template as that
    account with only those two paths writable. A legacy runner of the same repo under the shared account is
    stopped and its dir replaced; `config.sh --replace` takes over its name at GitHub."""
    slot = slot_for(repo, "registration")
    sdir, user, home, uid = _j(s, slot), entry["user"], entry["home"], entry["uid"]
    unit = "gb-actions-runner@%s.service" % slot
    owner = "%s:%s" % (user, user)
    slots_bin = _j(s, "bin", "slots")
    steps = [
        # the hooks' ancestors are root's alone, or a slot could swap a hook: checked before anything changes
        ("mkdir", slots_bin, {"mode": 0o755, "if_missing": True}),
        ("mkdir", s["homes"], {"mode": 0o755, "if_missing": True}),
        # ... and so is the homes' parent, which root creates and chowns a home in
        ("require-root-owned", [s["root"], _j(s, "bin"), slots_bin, s["homes"]], {}),
        ("run", ["systemctl", "stop", unit], {"check": False}),
        ("rmtree", sdir, {}),
    ]
    if new_user:
        steps += [
            ("run", ["groupadd", "--system", "--gid", str(uid), user], {}),
            # the group was made by this very plan a step ago: if the account cannot be made, take it away again
            # (the register still refuses), so it does not hold the gid and the name for ever
            ("run", ["useradd", "--system", "--uid", str(uid), "--gid", str(uid), "--home-dir", home,
                     "--no-create-home", "--shell", "/usr/sbin/nologin", user], {"on_fail": ["groupdel", user]}),
        ]
    steps += [
        ("write", slots_path(s), {"text": slots_text(slots_after), "mode": 0o600}),
        ("slot-home", home, {"uid": uid, "gid": uid}),
    ]
    files = slot_files(s, slot, entry)
    steps.append(("mkdir", slot_hooks_dir(s, slot), {"mode": 0o755}))
    steps.append(("mkdir", slot_dropin_dir(slot), {"mode": 0o755}))
    for path, (text, mode) in sorted(files.items()):
        steps.append(("write", path, {"text": text, "mode": mode}))
    steps.append(("run", ["systemctl", "daemon-reload"], {}))
    if entry.get("docker"):
        steps.append(("run", ["usermod", "--append", "--groups", "docker", user], {}))
    elif not new_user:
        steps.append(("run", ["gpasswd", "--delete", user, "docker"], {"check": False}))
    steps += [
        ("copytree", _dist(s), {"dest": sdir}),
        ("run", ["chmod", "0700", sdir], {}),
        ("run", ["chown", "-R", owner, sdir], {}),
        ("run", [sdir + "/config.sh", "--unattended", "--replace", "--url", "https://github.com/" + repo,
                 "--name", runner_name(s, repo), "--labels", ",".join(s["labels"]), "--work", "_work"],
         {"as_user": user, "cwd": sdir, "env": {"HOME": home},
          "secret_env": "ACTIONS_RUNNER_INPUT_TOKEN"}),
        ("require-root-owned", [slot_hooks_dir(s, slot)] + sorted(p for p in files
                                                                  if p.startswith(slot_hooks_dir(s, slot) + "/")), {}),
        ("run", ["systemctl", "enable", "--now", unit], {}),
    ]
    return steps


def render_plan(steps):
    """The plan as text: one line per step. A secret appears only as the name of the variable it goes into."""
    out = []
    for kind, target, opts in steps:
        if kind == "run":
            line = " ".join(shlex.quote(a) for a in target)
            extra = []
            if opts.get("as_user"):
                extra.append("as " + opts["as_user"])
            if opts.get("secret_env"):
                extra.append("%s=<the code from stdin>" % opts["secret_env"])
            if opts.get("unless_user"):
                extra.append("unless user %s exists" % opts["unless_user"])
            if opts.get("on_fail"):
                extra.append("on failure: " + " ".join(shlex.quote(a) for a in opts["on_fail"]))
            if opts.get("if_user"):
                extra.append("if user %s exists" % opts["if_user"])
            out.append("run: " + line + ("   [%s]" % "; ".join(extra) if extra else ""))
        elif kind == "write":
            out.append("write: %s (mode %o, %d bytes)" % (target, opts["mode"], len(opts["text"])))
        elif kind == "fetch":
            out.append("fetch: %s -> %s (sha256 %s)" % (target, opts["dest"], opts["sha256"]))
        elif kind == "copytree":
            out.append("copy: %s -> %s" % (target, opts["dest"]))
        elif kind == "secret-file":
            out.append("secret-file: %s (%s=<the code from stdin>, root only, removed once read)"
                       % (target, opts["var"]))
        else:
            out.append("%s: %s" % (kind, target))
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------------ executor

def _https_fetch(url):
    import urllib.request
    # A str URL only. This fetch follows GitHub's release redirect, so it must never carry a header: a
    # Request (which could hold an Authorization built elsewhere) is refused at run time, where the opener
    # inventory's per-scope rule cannot see it (Daisy's B2 residual on 56e5b84f).
    if not isinstance(url, str):
        raise Refused("bad-config", "fetch takes a URL string, never a Request")
    if not url.startswith("https://"):
        raise Refused("bad-config", "fetch must be https")
    with urllib.request.urlopen(url, timeout=120) as r:      # noqa: S310
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            yield chunk


def _write_secret_env(path, var, secret):
    """Linux only: the one-job runner's env file on /run (tmpfs), root-owned, read by systemd at unit start and
    removed straight after. O_EXCL: an existing file (a stale or planted one) refuses."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, ("%s=%s\n" % (var, secret.reveal())).encode("ascii"))
    finally:
        os.close(fd)


def _demote(user):
    import pwd
    pw = pwd.getpwnam(user)

    def fn():
        os.setgroups([])
        os.setgid(pw.pw_gid)
        os.setuid(pw.pw_uid)
    return fn


class Executor(object):
    """Runs a plan on this host. Every effect goes through `self.run`, `self.fetch` and the file functions, so a
    test can substitute them. The secret enters only `secret-file` steps and `secret_env` variables."""

    def __init__(self, secret=None, run=None, fetch=None, log=None, user_exists=None, euid=None, fsync=None):
        self._secret = secret
        self._euid = _euid() if euid is None else euid
        self._fsync = fsync or os.fsync
        self._run = run or self._subprocess_run
        self._fetch = fetch or _https_fetch
        self._log = log or (lambda line: sys.stderr.write("gb-actions: %s\n" % line))
        if user_exists is not None:
            self._user_exists = user_exists

    @staticmethod
    def _subprocess_run(argv, env=None, cwd=None, as_user=None):
        kw = {}
        if as_user:
            kw["preexec_fn"] = _demote(as_user)
        full = dict(os.environ)
        full.update(env or {})
        return subprocess.run(argv, env=full, cwd=cwd, stdin=subprocess.DEVNULL,
                              stdout=sys.stderr, stderr=sys.stderr, **kw).returncode

    def _user_exists(self, user):
        try:
            import pwd
            pwd.getpwnam(user)
            return True
        except (ImportError, KeyError):
            return False

    def execute(self, steps):
        cleanup = []
        try:
            for kind, target, opts in steps:
                getattr(self, "_step_" + kind.replace("-", "_"))(target, opts, cleanup)
        finally:
            for path in cleanup:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    def _step_run(self, argv, opts, cleanup):
        if opts.get("unless_user") and self._user_exists(opts["unless_user"]):
            return
        if opts.get("if_user") and not self._user_exists(opts["if_user"]):
            return
        env = dict(opts.get("env") or {})
        if opts.get("secret_env"):
            if self._secret is None:
                raise Refused("no-code")
            env[opts["secret_env"]] = self._secret.reveal()
        rc = self._run(list(argv), env=env, cwd=opts.get("cwd"), as_user=opts.get("as_user"))
        if opts.get("cleanup"):
            cleanup.append(opts["cleanup"])
        if rc != 0 and opts.get("on_fail"):
            self._run(list(opts["on_fail"]), env={}, cwd=None, as_user=None)
        if rc != 0 and opts.get("check", True):
            raise Refused("step-failed", "%s exited %s" % (os.path.basename(argv[0]), rc))

    def _step_require_inactive(self, unit, opts, cleanup):
        if self._run(["systemctl", "is-active", "--quiet", unit], env={}, cwd=None, as_user=None) == 0:
            raise Refused("busy", unit)

    def _step_mkdir(self, path, opts, cleanup):
        if opts.get("if_missing") and os.path.isdir(path):
            return
        os.makedirs(path, exist_ok=True)
        os.chmod(path, opts.get("mode", 0o755))

    def _step_rmtree(self, path, opts, cleanup):
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)

    def _step_copytree(self, src, opts, cleanup):
        shutil.copytree(src, opts["dest"], symlinks=True)

    def _step_write(self, path, opts, cleanup):
        durable_write(path, opts["text"], opts["mode"], fsync=self._fsync)

    def _step_slot_home(self, home, opts, cleanup):
        """A slot's home, made fresh without ever following a link at its path: an existing one must be a plain
        directory (lstat) and is removed; then mkdir 0700, opened O_DIRECTORY|O_NOFOLLOW, and chowned through
        that fd. A link or a non-directory there refuses, and nothing is chowned."""
        try:
            st = os.lstat(home)
        except FileNotFoundError:
            st = None
        if st is not None:
            if not stat_mod.S_ISDIR(st.st_mode):
                raise Refused("step-failed", "%s exists and is not a plain directory (a link?)" % home)
            shutil.rmtree(home)
        os.mkdir(home, 0o700)
        fd = os.open(home, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fchmod(fd, 0o700)
            self._chown_fd(fd, opts["uid"], opts["gid"], home)
        finally:
            os.close(fd)

    def _chown_fd(self, fd, uid, gid, path):
        os.fchown(fd, uid, gid)

    def _step_require_root_owned(self, paths, opts, cleanup):
        """Each path is there, not a link, not group/other-writable, and (run as root) owned by root."""
        for p in paths:
            try:
                st = os.lstat(p)
            except OSError:
                raise Refused("step-failed", "%s is missing" % p)
            if stat_mod.S_ISLNK(st.st_mode) or st.st_mode & 0o022 or (self._euid == 0 and st.st_uid != 0):
                raise Refused("step-failed", "%s must be root's alone (not a link, not group/other-writable)" % p)

    def _step_secret_file(self, path, opts, cleanup):
        if self._secret is None:
            raise Refused("no-code")
        cleanup.append(path)
        _write_secret_env(path, opts["var"], self._secret)

    def _step_fetch(self, url, opts, cleanup):
        dest = opts["dest"]
        part = dest + ".part"
        digest = hashlib.sha256()
        with open(part, "wb") as h:
            for chunk in self._fetch(url):
                digest.update(chunk)
                h.write(chunk)
        if digest.hexdigest() != opts["sha256"]:
            os.unlink(part)
            raise Refused("sha256-mismatch", url)
        os.replace(part, dest)


def durable_write(path, text, mode, fsync=None, tmp=None):
    """Write `text` to `path` durably and atomically: a fresh tmp file in the same directory (a stale one removed
    first; O_EXCL|O_NOFOLLOW, so a planted link is never followed), at `mode`, fsynced, renamed over `path`, then the
    directory fsynced (not on Windows, which cannot open a directory). A failure leaves no tmp file behind."""
    fsync = fsync or os.fsync
    tmp = tmp or path + ".gb-actions-tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        try:
            data = text.encode("utf-8")
            while data:
                data = data[os.write(fd, data):]
            if hasattr(os, "fchmod"):
                os.fchmod(fd, mode)
            fsync(fd)
        finally:
            os.close(fd)
        if not hasattr(os, "fchmod"):
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if os.name != "nt":
        dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            fsync(dfd)
        finally:
            os.close(dfd)


# --------------------------------------------------------------------------------------------- helper commands

def _is_admin():
    if os.name == "nt":
        try:
            import ctypes
            return bool(ctypes.WinDLL("shell32").IsUserAnAdmin())   # its own instance
        except (ImportError, AttributeError, OSError):
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def registered_slots(s, listdir=os.listdir, exists=os.path.exists):
    """The registered (option B) runner slots on this host: `repo-*` directories holding a `.runner`."""
    try:
        names = listdir(s["root"])
    except OSError:
        return []
    return sorted(n for n in names if n.startswith("repo-") and exists(_j(s, n, ".runner")))


def active_jit_units(capture=None):
    """The active one-job runner units (`gb-actions-jit@*`), or None when systemd cannot be asked."""
    rc, out = (capture or _capture)(["systemctl", "list-units", "--state=active", "--plain", "--no-legend",
                                     "--no-pager", "gb-actions-jit@*"])
    if rc != 0:
        return None
    names = [line.split()[0] for line in out.splitlines() if line.split()]
    return [n for n in names if re.match(r"^gb-actions-jit@[A-Za-z0-9_.-]+\.service\Z", n)]


def legacy_runner_url(path):
    """The `gitHubUrl` a legacy runner's `.runner` names (its repo's URL; the file holds no credential), or None.
    Opened with O_NOFOLLOW and read at most 64 KiB: the directory belongs to the shared account, not to root.
    And O_NONBLOCK: that account's own job could replace `.runner` with a FIFO, and a blocking open would then hang
    root while it holds the host lock. Non-blocking, the open returns and the S_ISREG check refuses the FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat_mod.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = os.read(fd, 64 * 1024)
    finally:
        os.close(fd)
    try:
        url = json.loads(raw.decode("utf-8-sig")).get("gitHubUrl")
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    return url if isinstance(url, str) else None


def helper_register(cfg, repo, kind, stdin, executor_factory=Executor, is_root=None, listdir=os.listdir,
                    exists=os.path.exists, accounts=None, slots_reader=None, lock=None, docker_members=None,
                    jit_units=None, legacy_url=None):
    """Read the code from stdin, gate the repo by name and allowlist, run the plan. Returns the outcome word.

    A SLOT PER REPO for registered runners: each repo's runner runs as its own account, in its own 0700 dir and
    home (`_register_slot`). Up to `helper.max_slots` slots (default 6) per host, legacy slots of the shared account
    counted, then `host-full`; registering a repo that already has a slot re-registers it (`--replace`). A repo the
    worker's config marks `docker` is the ONLY slot on its host (the docker group is root on the host), so it refuses
    beside any other slot and every other slot refuses beside it (`docker-exclusive`). A one-job runner, which runs
    as the shared account, refuses while any registered slot is here (`host-has-repo`).

    Everything from reading the slot map to the end of the plan runs under the host's helper lock (`helper_lock`),
    and the Docker rule is judged from the REAL docker group as well as the map: with more than one slot on the host,
    no account may be in it but a marked Docker slot's own."""
    s = helper_settings(cfg)
    gate_repo(repo, s["allow"])
    if kind not in KINDS:
        raise Refused("bad-kind")
    if not (is_root or _is_admin)():
        raise Refused("not-root", "the helper registers as root (sudo)")
    # the code is read and checked BEFORE the host lock: a caller that holds stdin open blocks only itself
    code = read_code_bounded(stdin, kind, s["code_read_timeout"])      # None: the default bound
    with (lock or helper_lock)(s):
        return _register_locked(s, repo, kind, code, executor_factory, listdir, exists, accounts, slots_reader,
                                docker_members or docker_group_members, jit_units or active_jit_units,
                                legacy_url or legacy_runner_url)


def _register_locked(s, repo, kind, code, executor_factory, listdir, exists, accounts, slots_reader,
                     docker_members, jit_units, legacy_url):
    slots = (slots_reader or read_slots)(s)
    have = sorted(set(registered_slots(s, listdir=listdir, exists=exists)) | set(slots))
    if kind == "jit":
        if have:
            raise Refused("host-has-repo", "this host runs a registered runner (%s); one-job runners share nothing "
                                           "with it" % have[0])
        steps = register_plan(s, repo, kind)
        executor_factory(secret=code).execute(steps)
        return "started"
    mine = slot_for(repo, "registration")
    others = [n for n in have if n != mine]
    if s["os"] == "linux":
        # the converse of the rule above: no slot beside a live one-job runner (the shared account)
        jits = jit_units()
        if jits is None:
            raise Refused("step-failed", "cannot ask systemd whether a one-job runner is active")
        if jits:
            raise Refused("host-has-repo", "a one-job runner is active on this host (%s); a slot shares nothing "
                                           "with it" % jits[0])
    if mine in have and mine not in slots:
        # a legacy slot is moved only by its own repo: two names can share a slot directory
        url = legacy_url(_j(s, mine, ".runner"))
        if url is None or url.rstrip("/").lower() != ("https://github.com/" + repo).lower():
            raise Refused("step-failed", "the legacy runner in %s is not %s's (or its .runner cannot be read)"
                          % (mine, repo))
    if repo_docker(s, repo) and others:
        raise Refused("docker-exclusive", "%s uses docker and must be the only slot on this host; %s is here"
                      % (repo, others[0]))
    docker_others = [n for n in others if n in slots and (slots[n]["docker"] or repo_docker(s, slots[n]["repo"]))]
    if docker_others:
        raise Refused("docker-exclusive", "slot %s uses docker and is the only slot this host takes" % docker_others[0])
    if others:
        allowed = set(slots[n]["user"] for n in others if n in slots and slots[n]["docker"])
        stray = [m for m in docker_members() if m not in allowed]
        if stray:
            raise Refused("docker-exclusive", "the docker group holds %s, and this host would have more than one "
                                              "slot" % ", ".join(stray))
    if len(others) >= s["max_slots"]:
        raise Refused("host-full", "this host has %d slots (helper.max_slots %d); remove one first"
                      % (len(others), s["max_slots"]))
    if s["os"] != "linux":
        raise Refused("unsupported-os", s["os"])
    entry, new_user = claim_slot(s, repo, slots, accounts or SystemAccounts(
        census=lambda: read_uid_census(s), timeout=s["uid_scan_timeout"], prefix=walk_prefix(s)))
    after = dict(slots)
    after[mine] = entry
    steps = register_plan(s, repo, kind, entry=entry, new_user=new_user, slots_after=after)
    executor_factory(secret=code).execute(steps)
    return "registered"


def remove_plan(s, repo, entry=None, slots_after=None, registered=True):
    """Deregister a registered runner: stop and disable its unit, `config.sh remove` with the removal token from
    stdin (in the environment), then delete its directory. A legacy slot (no `entry`: the shared account) stops
    there. A slot also loses its hooks, its drop-in, its home, its account and its line in the slot map; the other
    slots are not touched."""
    if s["os"] != "linux":
        raise Refused("unsupported-os", s["os"])
    slot = slot_for(repo, "registration")
    sdir = _j(s, slot)
    unit = "gb-actions-runner@%s.service" % slot
    if entry is None:
        return [
            ("run", ["systemctl", "disable", "--now", unit], {"check": False}),
            ("run", [sdir + "/config.sh", "remove"],
             {"as_user": s["user"], "cwd": sdir, "env": {"HOME": s["home"]},
              "secret_env": "ACTIONS_RUNNER_INPUT_TOKEN"}),
            ("rmtree", sdir, {}),
        ]
    steps = [("run", ["systemctl", "disable", "--now", unit], {"check": False})]
    if registered:
        steps.append(("run", [sdir + "/config.sh", "remove"],
                      {"as_user": entry["user"], "cwd": sdir, "env": {"HOME": entry["home"]},
                       "secret_env": "ACTIONS_RUNNER_INPUT_TOKEN"}))
    steps += [
        ("rmtree", sdir, {}),
        ("rmtree", slot_hooks_dir(s, slot), {}),
        ("rmtree", slot_dropin_dir(slot), {}),
        ("run", ["systemctl", "daemon-reload"], {}),
        ("rmtree", entry["home"], {}),
        ("run", ["userdel", entry["user"]], {"if_user": entry["user"]}),
        ("write", slots_path(s), {"text": slots_text(slots_after if slots_after is not None else {}),
                                  "mode": 0o600}),
    ]
    return steps


def helper_remove(cfg, repo, stdin, executor_factory=Executor, is_root=None, exists=os.path.exists,
                  slots_reader=None, lock=None):
    """Remove the runner registered for `repo`. Only the name's shape is checked: taking a runner away is never
    gated (a repo that left the allowlist, or turned public, is exactly the one to remove). Returns
    "removed", or "not-registered" (exit 3) when this host has no runner for it. Works on a legacy slot too."""
    s = helper_settings(cfg)
    check_format(repo)
    if not (is_root or _is_admin)():
        raise Refused("not-root", "the helper removes as root (sudo)")
    code = read_code_bounded(stdin, "registration", s["code_read_timeout"])   # before the lock, as for register
    with (lock or helper_lock)(s):
        return _remove_locked(s, repo, code, executor_factory, exists, slots_reader)


def _remove_locked(s, repo, code, executor_factory, exists, slots_reader):
    slot = slot_for(repo, "registration")
    registered = exists(_j(s, slot, ".runner"))
    slots = (slots_reader or read_slots)(s)
    entry = slots.get(slot)
    if entry is None and not registered:
        return "not-registered"
    if entry is not None and entry["repo"].lower() != repo.lower():
        raise Refused("step-failed", "slot %s belongs to another repo" % slot)
    after = dict((k, v) for k, v in slots.items() if k != slot)
    executor_factory(secret=code).execute(remove_plan(s, repo, entry=entry, slots_after=after,
                                                      registered=registered))
    return "removed"


def _capture(argv):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=30)
        return r.returncode, r.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return FAILED, ""


def _mem_available_mb(reader=None):
    try:
        if reader:
            text = reader()
        else:
            with open("/proc/meminfo", encoding="ascii") as h:
                text = h.read()
    except OSError:
        return None
    m = re.search(r"^MemAvailable:\s+(\d+) kB", text, re.M)
    return int(m.group(1)) // 1024 if m else None


def prerequisites(s, capture=_capture, meminfo=None):
    """What a job on this host expects to find, installed by root at setup: Node (major), the pinned ffmpeg, and
    free memory. Playwright's Chromium libraries are not probed (see the doc)."""
    rc, out = capture(["node", "--version"])
    m = re.match(r"^v(\d+)\.", out.strip()) if rc == 0 else None
    node = int(m.group(1)) if m else None
    res = {"node": out.strip() if m else None, "node_ok": bool(node and node >= s["node_major"])}
    if s["ffmpeg_path"]:
        rc, out = capture([s["ffmpeg_path"], "-version"])
        first = out.splitlines()[0] if rc == 0 and out else ""
        res["ffmpeg_ok"] = bool(first) and (not s["ffmpeg_version"] or s["ffmpeg_version"] in first)
    else:
        res["ffmpeg_ok"] = None
    mb = _mem_available_mb(meminfo)
    res["mem_available_mb"] = mb
    res["mem_ok"] = bool(mb is not None and mb >= s["min_free_mb"])
    return res


def _uptime():
    with open("/proc/uptime", encoding="ascii") as h:
        return float(h.read().split()[0])


def reap_idle_jit(s, run, capture, exists, uptime=_uptime):
    """C5: a one-job runner that is active, has started no job (no mark from job-started.sh in the runner home),
    and has been up longer than `jit_idle_max` seconds (a runner minted for a job that was cancelled, or taken by
    another runner) is stopped, which wipes its slot; else it would keep the host busy for ever. Returns True
    when one was stopped."""
    unit = "gb-actions-jit@jit.service"
    if exists(os.path.join(s["home"], ".gb-actions-job-started")):
        return False
    rc, out = capture(["systemctl", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", unit])
    try:
        since = int(out.strip()) / 1e6
        age = uptime() - since
    except (ValueError, OSError):
        return False
    if rc != 0 or since <= 0 or age < s["jit_idle_max"]:
        return False
    return run(["systemctl", "stop", unit]) == 0


#: The system trees scanned for files a non-root account could rewrite: what root runs and reads.
SYSTEM_SCAN_ROOTS = ("/usr", "/opt", "/etc")
FOREIGN_SCAN_LIMIT = 50
FOREIGN_SCAN_TIMEOUT = 60


def _uid_of(user):
    try:
        import pwd
        return pwd.getpwnam(user).pw_uid
    except (ImportError, KeyError):
        return None


def foreign_scan_argv(s, uids, exists=os.path.exists):
    """`find` over the system trees, one filesystem each (-xdev), the runner root pruned, for files owned by the
    given uids or by a uid with no passwd entry (an orphan a later useradd would adopt: how the runner hosts'
    /usr/local came to belong to the admin login)."""
    roots = [r for r in SYSTEM_SCAN_ROOTS if exists(r)]
    if not roots:
        return None
    who = []
    for uid in uids:
        who += ["-uid", str(int(uid)), "-o"]
    who += ["-nouser"]
    return (["find"] + roots + ["-xdev", "(", "-path", s["root"], "-prune", ")", "-o", "("] + who
            + [")", "-print"])


def _kill_group(p):
    try:
        if hasattr(os, "killpg"):
            os.killpg(p.pid, 9)
        else:
            p.kill()
    except OSError:
        pass


#: What `find` says, under LC_ALL=C, about a path that went away between listing its directory and visiting it.
_VANISHED = re.compile(r"^find: .+: No such file or directory\Z")
_MAX_ERR_LINES = 200


def _bounded_find(argv, limit=FOREIGN_SCAN_LIMIT, timeout=FOREIGN_SCAN_TIMEOUT, vanish_ok=False):
    """Run `argv` in its own process group with a HARD time cap: a reader thread collects its lines while this
    thread waits; at `limit` + 1 lines or at `timeout` seconds the whole group is killed and reaped, whether or not
    it prints anything. Returns (lines, status): status "complete" (it exited 0), "limit" (stopped at the limit),
    "timeout", or "failed" (it could not start, or exited non-zero). Only "complete" and "limit" are a result.

    With `vanish_ok`, an exit 1 whose every error line (LC_ALL=C) is `find: <path>: No such file or directory`
    is "complete": files that vanished mid-walk on a busy host, not a scan that failed. Any other error line, more
    than 200 of them, or no error line at all stays "failed"; a timeout is a timeout."""
    import threading
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE if vanish_ok else subprocess.DEVNULL, start_new_session=True,
                             env=dict(os.environ, LC_ALL="C") if vanish_ok else None)
    except OSError:
        return [], "failed"
    lines = []
    errs = []
    over = threading.Event()

    def read_err():
        try:
            for raw in p.stderr:
                if len(errs) <= _MAX_ERR_LINES:
                    errs.append(raw.decode("utf-8", "replace").rstrip("\n"))
        except (OSError, ValueError):
            pass
    err_reader = None
    if vanish_ok:
        err_reader = threading.Thread(target=read_err, daemon=True)
        err_reader.start()

    def read():
        try:
            for raw in p.stdout:
                lines.append(raw.decode("utf-8", "replace").rstrip("\n"))
                if len(lines) > limit:
                    over.set()
                    return
        except (OSError, ValueError):
            pass
    reader = threading.Thread(target=read, daemon=True)
    try:
        reader.start()
        reader.join(timeout)
        if reader.is_alive() or over.is_set():
            status = "limit" if over.is_set() else "timeout"
            _kill_group(p)
        else:
            status = None
        try:
            rc = p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill_group(p)
            rc = p.wait()
    finally:
        if p.poll() is None:                 # interrupted (a signal, an error): never leave the walk running
            _kill_group(p)
    reader.join(5)
    p.stdout.close()
    if err_reader is not None:
        err_reader.join(5)
        p.stderr.close()
    if status is None:
        status = "complete" if rc == 0 else "failed"
        if (status == "failed" and vanish_ok and rc == 1 and errs and len(errs) <= _MAX_ERR_LINES
                and all(_VANISHED.match(e) for e in errs)):
            status = "complete"
    return list(lines), status


def foreign_owned_system_files(s, uid_of=_uid_of, find=None, exists=os.path.exists, clock=time.time):
    """Files under /usr, /opt (outside the runner root) and /etc that the runner user, a slot's account, the admin
    login, or no account at all owns: each one a file a non-root account could rewrite and root then run (fix with
    `chown -h root:root`). {"status": "complete", "count", "more", "first": [up to 5]}, or {"status": "incomplete",
    "reason", "found_so_far", "first"} when the scan hit its cap or failed: never a count of 0 it did not earn.
    Slow (a full walk of three trees): only `helper check --scan` and the daily timer run it."""
    try:
        slot_uids = [e["uid"] for e in read_slots(s).values()]
    except Refused:
        # the slots' accounts cannot be named, so a clean scan would not be one
        return {"status": "incomplete", "reason": "slot-map-invalid", "found_so_far": 0, "first": [],
                "scanned_at": int(clock())}
    uids = sorted(set(u for u in [uid_of(s["user"]), uid_of(s["admin_user"])] + slot_uids if u is not None and u != 0))
    argv = foreign_scan_argv(s, uids, exists=exists)
    find = find or (lambda a: _bounded_find(a, timeout=s["foreign_scan_timeout"]))
    at = int(clock())
    if argv is None:
        return {"status": "complete", "count": 0, "more": False, "first": [], "scanned_at": at}
    lines, status = find(argv)
    hits = [l for l in lines if l][:FOREIGN_SCAN_LIMIT]
    if status in ("timeout", "failed"):
        return {"status": "incomplete", "reason": status, "found_so_far": len(hits), "first": hits[:5],
                "scanned_at": at}
    return {"status": "complete", "count": len(hits), "more": status == "limit", "first": hits[:5],
            "scanned_at": at}


SCAN_STALE_AFTER = 26 * 3600


def scan_cache_path(s):
    return _j(s, "state", "foreign-scan.json")


def write_scan_cache(s, result, fsync=None):
    """The scan's result, root-owned, mode 0600, under <root>/state/, through the durable writer."""
    path = scan_cache_path(s)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    durable_write(path, json.dumps(result, sort_keys=True), 0o600, fsync=fsync,
                  tmp="%s.%d.tmp" % (path, os.getpid()))


def read_scan_cache(s, clock=time.time):
    """The last scan with its age, for plain `helper check` (which never scans)."""
    try:
        with open(scan_cache_path(s), encoding="utf-8") as h:
            out = json.load(h)
        age = int(clock()) - int(out["scanned_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "never-scanned", "hint": "run `helper check --scan` (the daily timer does)"}
    out["age_s"] = age
    if age > SCAN_STALE_AFTER:
        out["stale"] = True
    return out


def uid_census_path(s):
    return _j(s, "state", "uid-census.json")


def _census_find(argv, timeout):
    """Run `argv` (a find that prints `<uid> <gid>` per file) with a HARD time cap, folding its output into two sets as
    it streams (never a list of every file). Returns (uids, gids, status): "complete", "timeout" or "failed"; an exit 1
    from files that vanished mid-walk only (LC_ALL=C) is complete, as in `_bounded_find`."""
    import threading
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True, env=dict(os.environ, LC_ALL="C"))
    except OSError:
        return set(), set(), "failed"
    uids, gids, errs, bad = set(), set(), [], []

    def read():
        try:
            for raw in p.stdout:
                f = raw.split()
                if len(f) == 2 and f[0].isdigit() and f[1].isdigit():
                    uids.add(int(f[0]))
                    gids.add(int(f[1]))
                else:
                    bad.append(1)
        except (OSError, ValueError):
            bad.append(1)

    def read_err():
        try:
            for raw in p.stderr:
                if len(errs) <= _MAX_ERR_LINES:
                    errs.append(raw.decode("utf-8", "replace").rstrip("\n"))
        except (OSError, ValueError):
            pass
    readers = [threading.Thread(target=read, daemon=True), threading.Thread(target=read_err, daemon=True)]
    for r in readers:
        r.start()
    readers[0].join(timeout)
    status = None
    if readers[0].is_alive():
        status = "timeout"
        _kill_group(p)
    try:
        rc = p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        _kill_group(p)
        rc = p.wait()
    for r in readers:
        r.join(5)
    p.stdout.close()
    p.stderr.close()
    if status is None:
        vanished = rc == 1 and errs and len(errs) <= _MAX_ERR_LINES and all(_VANISHED.match(e) for e in errs)
        status = "complete" if (rc == 0 or vanished) and not bad else "failed"
    return uids, gids, status


def uid_census(s, argv=None, clock=time.time):
    """Every uid and gid that owns a file on the root filesystem (`find / -xdev`, what the uid check walks), under
    `helper.uid_census_timeout`. {"version": 1, "complete": bool, "finished_at", "roots": ["/"], "xdev": true,
    "uids": [...], "gids": [...]} when complete; {"complete": false, "reason"} otherwise, and no sets."""
    uids, gids, status = _census_find(argv or ["find", "/", "-xdev", "-printf", "%U %G\\n"], s["uid_census_timeout"])
    at = int(clock())
    if status != "complete":
        return {"version": 1, "complete": False, "reason": status, "finished_at": at}
    return {"version": 1, "complete": True, "finished_at": at, "roots": ["/"], "xdev": True,
            "uids": sorted(uids), "gids": sorted(gids)}


def write_uid_census(s, result, fsync=None):
    durable_write(uid_census_path(s), json.dumps(result, sort_keys=True), 0o600, fsync=fsync)


def read_uid_census(s, clock=time.time, euid=None):
    """The census, as {"uids": set, "gids": set}, only when it can stand in for a live walk: a regular file (lstat,
    then opened O_NOFOLLOW|O_NONBLOCK and fstat), owned by the helper's own account (root) and mode 0600 or tighter,
    from a COMPLETE census of `/` with -xdev, finished within `helper.uid_scan_max_age_hours` and not in the future.
    Anything else is None, and the caller walks the filesystem itself."""
    path = uid_census_path(s)
    owner = _euid() if euid is None else euid
    try:
        st = os.lstat(path)
        if not stat_mod.S_ISREG(st.st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat_mod.S_ISREG(st.st_mode) or st.st_uid != owner or st.st_mode & 0o077:
            return None
        chunks = []
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            chunks.append(b)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        data = json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("complete") is not True or data.get("roots") != ["/"] \
            or data.get("xdev") is not True:
        return None
    at, now = data.get("finished_at"), clock()
    if (not isinstance(at, int) or isinstance(at, bool) or at > now + 300
            or now - at > s["uid_scan_max_age_hours"] * 3600):
        return None
    sets = {}
    for key in ("uids", "gids"):
        v = data.get(key)
        if not isinstance(v, list) or not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in v):
            return None
        sets[key] = set(v)
    return sets


def helper_scan(cfg, foreign=None, census=None):
    """The daily scans and nothing else (what the timer runs): no reap, no probes, no runner state. The ownership
    scan writes the cache plain `helper check` reports; the uid census writes `uid-census.json`, which says
    `complete: true` only when the walk finished (a timeout or a failure writes `complete: false`, so no older
    complete census outlives a failed run). Returns the ownership result with a `uid_census` summary."""
    s = helper_settings(cfg)
    if s["os"] != "linux":
        raise Refused("unsupported-os", s["os"])
    result = (foreign or foreign_owned_system_files)(s)
    write_scan_cache(s, result)
    out = dict(result)
    if not s["uid_census"]:
        # `helper.uid_census: false` (a host whose disk cannot afford a daily walk of /): no walk, and a census
        # that says so, so no older complete one outlives the switch. The uid check then walks / itself, bounded
        # and refusing when it cannot finish, exactly as with no census.
        write_uid_census(s, {"version": 1, "complete": False, "reason": "disabled", "finished_at": int(time.time())})
        out["uid_census"] = {"status": "disabled"}
        return out
    c = (census or uid_census)(s)
    write_uid_census(s, c)
    out["uid_census"] = ({"status": "complete", "uids": len(c["uids"]), "gids": len(c["gids"]),
                          "finished_at": c["finished_at"]} if c.get("complete") is True
                         else {"status": "incomplete", "reason": c.get("reason", "failed")})
    return out


def jit_idle_state(cfg, run=None, capture=_capture, exists=os.path.exists, uptime=_uptime):
    """The pre-mint question, and nothing else (it runs before every mint): is the one-job runner busy? An idle one
    past jit_idle_max is reaped first. No scan, no prerequisite probes. True when busy."""
    s = helper_settings(cfg)
    run = run or (lambda argv: subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL).returncode)
    busy = run(["systemctl", "is-active", "--quiet", "gb-actions-jit@jit.service"]) == 0
    if busy and reap_idle_jit(s, run, capture, exists, uptime=uptime):
        busy = False
    return busy


def helper_check(cfg, repo=None, run=None, exists=os.path.exists, listdir=os.listdir, capture=_capture,
                 meminfo=None, uptime=_uptime, foreign=None, scan=False, clock=time.time, slots_reader=None,
                 docker_members=None):
    """State without secrets: never opens a runner's credentials or an env file, only asks whether they exist."""
    s = helper_settings(cfg)
    run = run or (lambda argv: subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL).returncode)
    out = {"host": s["host"], "os": s["os"], "labels": s["labels"], "user": s["user"],
           "runner_version": s["version"] or None,
           "dist_installed": exists(_j(s, "dist", s["version"] or "unset", "run.sh" if s["os"] != "windows"
                                       else "run.cmd")),
           "hook_installed": exists(_j(s, "bin", "job-completed.sh" if s["os"] != "windows"
                                       else "job-completed.ps1"))}
    try:
        import pwd
        pwd.getpwnam(s["user"])
        out["user_exists"] = True
    except (ImportError, KeyError):
        out["user_exists"] = None if os.name == "nt" else False
    repos = [repo] if repo else list(s["allow"])
    regs = {}
    for r in repos:
        try:
            check_name(r)
        except Refused as exc:
            regs[r] = exc.word
            continue
        slot = slot_for(r, "registration")
        configured = exists(_j(s, slot, ".runner"))
        active = None
        if s["os"] == "linux":
            active = run(["systemctl", "is-active", "--quiet", "gb-actions-runner@%s.service" % slot]) == 0
        regs[r] = "active" if configured and active else "configured" if configured else "absent"
    out["registered"] = regs
    if s["os"] == "linux":
        out["jit_busy"] = run(["systemctl", "is-active", "--quiet", "gb-actions-jit@jit.service"]) == 0
        out["jit_reaped"] = bool(out["jit_busy"] and reap_idle_jit(s, run, capture, exists, uptime=uptime))
        if out["jit_reaped"]:
            out["jit_busy"] = False
        jits = active_jit_units(capture)
        out["jit_active_units"] = jits if jits is not None else "unknown"
        dirs = registered_slots(s, listdir=listdir, exists=exists)
        valid = True
        try:
            slots = (slots_reader or read_slots)(s)
            out["slots_state"] = "ok"
        except Refused as exc:
            slots = {}
            valid = False
            out["slots_state"] = "invalid: %s" % exc.detail
        legacy = [n for n in dirs if n not in slots]
        # every runner account, with the paths that are its own: a slot's dir and home, or the shared ones
        who = [(e["user"], [_j(s, n), e["home"]]) for n, e in sorted(slots.items())]
        if legacy:
            who.append((s["user"], [_j(s, n) for n in legacy] + [s["home"]]))
        readable = []
        for user in [s["user"]] + [u for u, _ in who if u != s["user"]]:
            for p in s["forbidden_paths"]:
                if p not in readable and run(["runuser", "-u", user, "--", "test", "-r", p]) == 0:
                    readable.append(p)
        out["forbidden_readable"] = readable
        cross = []
        for user, _own in who:
            for other, paths in who:
                if other == user:
                    continue
                for p in paths:
                    # readable, or traversable (a 0711 dir gives away the names inside it)
                    if run(["runuser", "-u", user, "--", "test", "-r", p, "-o", "-x", p]) == 0:
                        cross.append("%s: %s" % (user, p))
        out["cross_slot_readable"] = cross
        out["registered_slots"] = dirs
        out["slots"] = dict([(n, {"repo": e["repo"], "user": e["user"], "uid": e["uid"], "docker": e["docker"],
                                  "legacy": False}) for n, e in slots.items()]
                            + [(n, {"user": s["user"], "legacy": True}) for n in legacy])
        out["legacy_shared_user"] = bool(legacy)
        count = len(set(dirs) | set(slots))
        out["max_slots"] = s["max_slots"]
        out["slot_cap"] = "ok" if count <= s["max_slots"] else "over"
        docker = [n for n, e in slots.items() if e["docker"] or repo_docker(s, e["repo"])]
        group = list((docker_members or docker_group_members)())
        allowed = set(slots[n]["user"] for n in docker)
        runner_accounts = set([s["user"]] + [u for u, _ in who])
        out["docker_group"] = group
        out["docker_members"] = [m for m in group if m in runner_accounts or SLOT_USER_RE.match(m)]
        out["docker_members_ok"] = all(m in allowed for m in out["docker_members"])
        stray = [m for m in group if m not in allowed]
        out["docker_exclusive"] = "ok" if count <= 1 or not (docker or stray) else "violated"
        out["jit_beside_slots"] = ("unknown" if jits is None or not valid else bool(jits and count))
        if not valid:
            # without the map no slot can be told from another: nothing slot-shaped may read as clean
            for key in ("cross_slot_readable", "legacy_shared_user", "slot_cap", "docker_exclusive", "slots",
                        "docker_members_ok"):
                out[key] = "unknown"
        out["heavy_lock"] = (s["heavy_lock"] or None) and ("present" if exists(s["heavy_lock"]) else "missing")
        out["prerequisites"] = prerequisites(s, capture=capture, meminfo=meminfo)
        if scan:
            result = (foreign or foreign_owned_system_files)(s)
            write_scan_cache(s, result)
            result["age_s"] = 0
            out["foreign_owned_system_files"] = result
        else:
            out["foreign_owned_system_files"] = read_scan_cache(s, clock=clock)
    return out


# ----------------------------------------------------------------------------------------------- remote calls

def _safe_words(words):
    for w in words:
        if not isinstance(w, str) or not SAFE_WORD.match(w):
            raise Refused("bad-config", "a remote command word is not a plain word")
    return list(words)


def ssh_run(argv, data, timeout=900):
    """Run `argv` with `data` (bytes) on stdin; its output is discarded (the remote prints outcome words only,
    and nothing it says is echoed). Returns the exit code."""
    try:
        return subprocess.run(argv, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=timeout).returncode
    except (OSError, subprocess.SubprocessError):
        return FAILED


def remote_argv(ssh_prefix, helper_argv, *words):
    """The argv that runs the runner helper on another host. Every word is checked plain, because ssh joins
    them into a remote shell line; the code is never one of them."""
    return list(ssh_prefix) + _safe_words(list(helper_argv) + list(words))


# ---------------------------------------------------------------------------------------- the laptop (option B)

def gh_cli_token(run=None):
    """The operator's own GitHub login: `gh auth token`'s stdout, as a Secret. Never echoed."""
    run = run or subprocess.run
    r = run(["gh", "auth", "token"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL)
    tok = (r.stdout or b"").decode("ascii", "replace").strip() if r.returncode == 0 else ""
    if not tok:
        raise Refused("no-login", "`gh auth token` gave nothing; run `gh auth login` first")
    return Secret(tok)


def laptop_register(repos, ssh_prefix, helper_argv, token_source=gh_cli_token, github_factory=None,
                    run=ssh_run, out=None, dry_run=False, force=False, allow=None, personal_owner=None):
    """Option B. For each repo: gate it (name, the optional allowlist, private and not a fork by the API), skip it
    when the host already has its runner (unless `force`), mint a registration token with the operator's login
    and pipe it to the host's helper over ssh stdin. Prints only `<repo> <outcome>`. Returns the exit code."""
    out = out or sys.stdout
    github_factory = github_factory or (lambda tok: GitHub(tok))
    gh = github_factory(token_source())
    rc = OK
    owner = personal_owner
    for repo in repos:
        try:
            check_name(repo)
            if allow is not None:
                check_allowlist(allow, repo)
            if owner is None:
                owner = gh.me()                 # a personal repo must be the operator's own
            try:
                check_repo(gh, repo, owner)
            except Refused as exc:
                exc.alert = exc.word in ALERT_WORDS      # what GitHub says about the repo, not its name
                raise
            if not force and run(remote_argv(ssh_prefix, helper_argv, "check", "--repo", repo, "--quiet"),
                                 b"") == OK:
                out.write("%s already-registered\n" % repo)
                continue
            if dry_run:
                out.write("%s would-register\n" % repo)
                continue
            code = gh.registration_token(repo)
            got = run(remote_argv(ssh_prefix, helper_argv, "register", "--repo", repo, "--kind",
                                  "registration"), code.reveal().encode("ascii"))
            out.write("%s %s\n" % (repo, "registered" if got == OK else "failed"))
            if got != OK:
                rc = FAILED
        except Refused as exc:
            if getattr(exc, "alert", False):
                out.write(alert_line(repo, exc.word) + "\n")
            out.write("%s refused-%s\n" % (repo, exc.word))
            rc = rc if rc == FAILED else REFUSED
        except ApiError as exc:
            out.write("%s api-error-%s\n" % (repo, exc.status))
            rc = FAILED
    return rc


def laptop_remove(repos, ssh_prefix, helper_argv, token_source=gh_cli_token, github_factory=None, run=ssh_run,
                  out=None, dry_run=False):
    """Deregister each repo's runner on the host: a removal token (about an hour) minted with the operator's own
    login, piped to `helper remove` over ssh stdin. Only the name's shape is checked: removal is never gated."""
    out = out or sys.stdout
    github_factory = github_factory or (lambda tok: GitHub(tok))
    gh = github_factory(token_source())
    rc = OK
    for repo in repos:
        try:
            check_format(repo)
            if dry_run:
                out.write("%s would-remove\n" % repo)
                continue
            code = gh.remove_token(repo)
            got = run(remote_argv(ssh_prefix, helper_argv, "remove", "--repo", repo), code.reveal().encode("ascii"))
            word = {OK: "removed", NOT_REGISTERED: "not-registered"}.get(got, "failed")
            out.write("%s %s\n" % (repo, word))
            if word == "failed":
                rc = FAILED
        except Refused as exc:
            out.write("%s refused-%s\n" % (repo, exc.word))
            rc = rc if rc == FAILED else REFUSED
        except ApiError as exc:
            out.write("%s api-error-%s\n" % (repo, exc.status))
            rc = FAILED
    return rc


def ssh_prefix_for(target, options=()):
    if not SAFE_WORD.match(target or "") or target.startswith("-"):
        raise Refused("bad-target", "an ssh target is user@host")
    return ["ssh", "-T", "-o", "BatchMode=yes"] + list(options) + ["--", target]



# ------------------------------------------------------------------------------------------ the minter (path A)
#
# The PAT lives on ONE machine, the holder, which runs no CI jobs. The minter there gates the repo (name and
# allowlist BEFORE the PAT is read; private, not a fork, forking off by the API before anything is minted), mints a
# one-job runner config, and pipes it over ssh stdin to the target host's `helper register --kind jit`. The poller
# on the same holder does that for queued jobs. The PAT goes only into the Authorization header of an https request.

PAT_HOLDERS = ("posix-root", "windows-user")
SYSTEM_SID, ADMINS_SID = "S-1-5-18", "S-1-5-32-544"
#: SDDL abbreviations for the SIDs a private file may grant to: SYSTEM, Administrators, and OWNER RIGHTS.
_SDDL_ALIASES = {"SY": SYSTEM_SID, "BA": ADMINS_SID, "OW": "S-1-3-4"}
_ACE = re.compile(r"\(([^()]*)\)")


def windows_acl_problem(me, sddl):
    """None when the file's security descriptor (SDDL) lets only `me` (the holder's SID), SYSTEM and Administrators
    read it and is owned by one of them; else the reason. Pure, so it is tested on fixture output anywhere.
    Every ALLOW entry is judged whatever its rights: a grant of anything to anyone else refuses."""
    if not me or not sddl or not sddl.startswith("O:"):
        return "unreadable"
    trusted = {me, SYSTEM_SID, ADMINS_SID}
    owner = re.match(r"^O:([^:]+?)(?=[GDS]:)", sddl)
    if not owner:
        return "unreadable"
    if _SDDL_ALIASES.get(owner.group(1), owner.group(1)) not in trusted:
        return "wrong-owner"
    d = sddl.find("D:")
    if d < 0:
        return "unreadable"
    dacl = sddl[d + 2:]
    s = dacl.find("S:")
    if s >= 0:
        dacl = dacl[:s]
    if dacl.startswith("NO_ACCESS_CONTROL"):
        return "everyone"                                  # a NULL DACL
    for ace in _ACE.findall(dacl):
        parts = ace.split(";")
        if len(parts) < 6:
            return "unreadable"
        kind, flags, sid = parts[0], parts[1], parts[5]
        if "IO" in re.findall(r"..", flags):
            continue                                       # inherit-only: applies to children, not this file
        if kind not in ("A", "D"):
            return "unreadable"                            # object or callback entries: not judged, so refuse
        if kind == "A" and _SDDL_ALIASES.get(sid, sid) not in trusted:
            return "readable-by-others"
    return None


def powershell_path(environ=None):
    """The system PowerShell by absolute path: never a search of the cwd or PATH, where a planted powershell.exe
    could answer the ACL question with whatever it likes."""
    env = os.environ if environ is None else environ
    root = env.get("SystemRoot") or "C:\\Windows"
    if not re.match(r"^[A-Za-z]:\\[A-Za-z0-9 ._\\-]+\Z", root):
        root = "C:\\Windows"
    return "\\".join([root.rstrip("\\"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe"])


def read_windows_acl(path, runner=None):
    """(the current user's SID, the file's SDDL) from PowerShell. Metadata only: the file is never opened."""
    quoted = str(path).replace("'", "''")
    script = ("$ErrorActionPreference='Stop'; "
              "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
              "(Get-Acl -LiteralPath '%s').Sddl" % quoted)
    run = runner or subprocess.run
    try:
        r = run([powershell_path(), "-NoProfile", "-NonInteractive", "-Command", script], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "", ""
    lines = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines() if r.returncode == 0 else []
    return (lines[0].strip(), lines[1].strip()) if len(lines) >= 2 else ("", "")


def check_pat_file(path, holder, lstat=os.lstat, acl_reader=None):
    """Refuse unless the PAT file is private to its holder. posix-root: a regular file (not a link) owned by root,
    mode exactly 0600. windows-user: owned by the holder (or SYSTEM/Administrators) and readable by nobody else
    (`windows_acl_problem`). Compares metadata; never reads the content."""
    if holder not in PAT_HOLDERS:
        raise Refused("bad-config", "minter.holder must be one of %s" % ", ".join(PAT_HOLDERS))
    try:
        st = lstat(path)
    except OSError:
        raise Refused("pat-missing", path)
    if not stat_mod.S_ISREG(st.st_mode):
        raise Refused("pat-insecure", "not a regular file")
    if holder == "posix-root":
        if st.st_uid != 0:
            raise Refused("pat-insecure", "not owned by root")
        if (st.st_mode & 0o777) != 0o600:
            raise Refused("pat-insecure", "mode %o, must be 600" % (st.st_mode & 0o777))
        return
    me, sddl = (acl_reader or read_windows_acl)(path)
    problem = windows_acl_problem(me, sddl)
    if problem:
        raise Refused("pat-insecure", "the ACL: %s (owner, SYSTEM and Administrators only)" % problem)


def read_pat(cfg, lstat=os.lstat, acl_reader=None, opener=open):
    m = cfg.get("minter")
    if not isinstance(m, dict) or not m.get("pat_file"):
        raise Refused("bad-config", "no minter.pat_file")
    path = m["pat_file"]
    check_pat_file(path, m.get("holder", "posix-root"), lstat=lstat, acl_reader=acl_reader)
    try:
        with opener(path, "r", encoding="ascii", errors="strict") as h:
            text = h.read(4096).strip()
    except (OSError, UnicodeDecodeError):
        raise Refused("pat-unreadable", "the minter runs as the PAT's holder")
    if not text or len(text.split()) != 1:
        raise Refused("pat-unreadable", "empty or not one token")
    return Secret(text)


def host_labels(cfg, host):
    """A runner host as the holder knows it: Linux, and its labels. (The holder never reaches it.)"""
    hosts = cfg.get("hosts")
    h = hosts.get(host) if isinstance(hosts, dict) else None
    if not isinstance(h, dict):
        raise Refused("unknown-host", host)
    if h.get("os") != "linux":
        raise Refused("unsupported-os", "runner hosts are Linux")
    return labels_for(host, "linux", h.get("extra_labels") or ())


def ssh_argv(ssh, where):
    """An ssh argv that is non-interactive (`BatchMode=yes`) and ends `--`, target."""
    if (not isinstance(ssh, list) or len(ssh) < 3 or not all(isinstance(w, str) for w in ssh)
            or ssh[-2] != "--" or "BatchMode=yes" not in ssh or ssh[-1].startswith("-")):
        raise Refused("bad-config", "%s: [ssh, ..., -o, BatchMode=yes, --, user@host]" % where)
    _safe_words([ssh[-1]])
    return list(ssh)


def host_entry(cfg, host):
    """A runner host something delivers to: its labels, its ssh argv and the helper command on the far side."""
    labels = host_labels(cfg, host)
    h = cfg["hosts"][host]
    prefix = ssh_argv(h.get("ssh"), "hosts.%s.ssh" % host)
    helper = h.get("helper") or ["sudo", "-n", "/usr/local/bin/gb-actions", "helper"]
    _safe_words(list(helper))
    return {"labels": labels, "prefix": prefix, "helper": list(helper)}


def _github_for(cfg, github_factory, pat):
    """The client for the PAT. The config's own `api` key is ignored on purpose (C3): the base is pinned."""
    return (github_factory or (lambda tok: GitHub(tok)))(pat)


def mint(cfg, repo, host, github_factory=None, run=ssh_run, pat_reader=read_pat, clock=time.time):
    """Path A, one job: gate the repo by name and allowlist (before the PAT is touched); ask the host whether its
    one-job runner is idle (no code is minted for a busy host); read the PAT; gate by the API; mint a JIT config;
    pipe it over ssh stdin to `helper register --kind jit`. Returns (outcome word, exit code)."""
    check_name(repo)
    check_allowlist(cfg.get("allow_repos"), repo)
    entry = host_entry(cfg, host)
    if run(remote_argv(entry["prefix"], entry["helper"], "check", "--jit-idle"), b"") != OK:
        return "busy", TEMPFAIL
    gh = _github_for(cfg, github_factory, pat_reader(cfg))
    try:
        check_repo(gh, repo, cfg.get("personal_owner"))     # re-run right before every mint
    except Refused as exc:
        exc.alert = exc.word in ALERT_WORDS
        raise
    code = gh.jit_config(repo, ("%s-jit-%d" % (host, int(clock())))[:64], entry["labels"])
    rc = run(remote_argv(entry["prefix"], entry["helper"], "register", "--repo", repo, "--kind", "jit"),
             code.reveal().encode("ascii"))
    if rc == OK:
        return "started", OK
    return ({TEMPFAIL: "busy", REFUSED: "refused-by-host"}.get(rc, "failed"),
            TEMPFAIL if rc == TEMPFAIL else FAILED)


def mint_stdout(cfg, repo, host, out, isatty=None, github_factory=None, pat_reader=read_pat, clock=time.time):
    """C1, on the PAT's holder: the same gates as `mint` (name and allowlist before the PAT; the API gate, 3a
    included, right before minting), then the one-job config to `out` and NOTHING else: no ssh, no idle check
    (the side that delivers does those). Refuses a terminal. Every refusal raises before a byte is written."""
    if (isatty or (lambda: hasattr(out, "isatty") and out.isatty()))():
        raise Refused("stdout-is-a-tty", "mint --stdout writes a secret: pipe it")
    check_name(repo)
    check_allowlist(cfg.get("allow_repos"), repo)
    labels = host_labels(cfg, host)
    gh = _github_for(cfg, github_factory, pat_reader(cfg))
    try:
        check_repo(gh, repo, cfg.get("personal_owner"))
    except Refused as exc:
        exc.alert = exc.word in ALERT_WORDS
        raise
    code = gh.jit_config(repo, ("%s-jit-%d" % (host, int(clock())))[:64], labels)
    out.write(code.reveal().encode("ascii"))
    out.flush()
    return "minted"


def queue(cfg, github_factory=None, pat_reader=read_pat):
    """{repo: {"jobs": [...]}} for every allowlisted repo that passes the whole gate; a repo that fails it is
    listed as {"refused": word} and its jobs are never asked about. Job ids and labels only. The repos in
    `watch_repos` (any with a runner of ours that is not allowlisted, e.g. one registered by path B elsewhere)
    are re-checked the same way and never have jobs: the poller only deregisters for them."""
    gh = _github_for(cfg, github_factory, pat_reader(cfg))
    out = {}
    allow = list(cfg.get("allow_repos") or [])
    watch = [r for r in (cfg.get("watch_repos") or []) if r.lower() not in set(a.lower() for a in allow)]
    for repo in allow + watch:
        try:
            if repo in watch:
                # re-checked for its runners' sake (one registered by path B, or left from before), never minted for
                check_format(repo)
                check_repo(gh, repo, cfg.get("personal_owner"))
                out[repo] = {"jobs": [], "watch": True}
                continue
            gate_repo(repo, cfg.get("allow_repos"), gh, cfg.get("personal_owner"))
        except Refused as exc:
            out[repo] = {"refused": exc.word}
            continue
        except ApiError as exc:
            if exc.status in (403, 429):
                raise                       # rate limited: the whole cycle backs off
            out[repo] = {"refused": "api-error-%s" % exc.status}   # this repo unreadable; the others still checked
            continue
        try:
            out[repo] = {"jobs": gh.queued_jobs(repo)}
        except ApiError as exc:
            if exc.status in (403, 429):
                raise
            out[repo] = {"refused": "api-error-%s" % exc.status}
    return out


def recheck(cfg, out, github_factory=None, pat_reader=read_pat):
    """On the PAT's holder: the gate for every allowlisted and watched repo, one verdict line each (`<repo> ok`,
    an ALERT line plus the runners deleted, or `<repo> unreadable-<word>`). Returns the exit code: 2 when any
    repo alerted."""
    data = queue(cfg, github_factory=github_factory, pat_reader=pat_reader)
    rc = OK
    for repo in sorted(data):
        word = (data[repo] or {}).get("refused")
        if word in ALERT_WORDS:
            n = deregister(cfg, repo, github_factory=github_factory, pat_reader=pat_reader)
            out.write("%s; runners deregistered: %d\n" % (alert_line(repo, word), n))
            rc = REFUSED
        elif word:
            out.write("%s unreadable-%s\n" % (repo, word))
        else:
            out.write("%s ok\n" % repo)
    return rc


def holder_check(cfg, lstat=os.lstat, acl_reader=None):
    """C4: what the holder is, without secrets: its kind, the account recorded as holding the PAT, the file's path,
    and whether the file passes its check (never its content)."""
    m = cfg.get("minter") if isinstance(cfg.get("minter"), dict) else {}
    out = {"holder": m.get("holder", "posix-root"), "holder_account": m.get("holder_account") or None,
           "pat_file": m.get("pat_file") or None, "api": DEFAULT_API}
    try:
        check_pat_file(m.get("pat_file") or "", out["holder"], lstat=lstat, acl_reader=acl_reader)
        out["pat_file_check"] = "ok"
    except Refused as exc:
        out["pat_file_check"] = exc.word
    return out


def deregister(cfg, repo, github_factory=None, pat_reader=read_pat):
    """Delete every self-hosted runner registered to `repo` through the API (the runner hosts hold no token, so
    this runs on the PAT's holder). No visibility gate (taking runners away is never gated), but the repo must be
    one the holder lists in allow_repos or watch_repos. Returns how many were deleted."""
    check_format(repo)
    listed = set(r.lower() for r in list(cfg.get("allow_repos") or []) + list(cfg.get("watch_repos") or []))
    if repo.lower() not in listed:
        # a name from fabric's state file cannot reach a repo the holder does not list (allow or watch)
        raise Refused("not-listed", "%s is in neither allow_repos nor watch_repos" % repo)
    gh = _github_for(cfg, github_factory, pat_reader(cfg))
    n = 0
    for rid, _name in gh.runners(repo):
        gh.delete_runner(repo, rid)
        n += 1
    return n


# ---------------------------------------------------------------------------------------------- the poller

class LocalMinter(object):
    """The poller's minter when the poller runs as the PAT's holder (the Windows holder): in process."""

    def __init__(self, cfg, github_factory=None, run=ssh_run, pat_reader=read_pat):
        self.cfg, self._gf, self._run, self._pat = cfg, github_factory, run, pat_reader

    def queue(self):
        return queue(self.cfg, github_factory=self._gf, pat_reader=self._pat)

    def mint(self, repo, host):
        try:
            return mint(self.cfg, repo, host, github_factory=self._gf, run=self._run, pat_reader=self._pat)[1]
        except Refused as exc:
            return exc.code
        except ApiError as exc:
            return TEMPFAIL if exc.transient else FAILED

    def deregister(self, repo):
        """How many runners were deleted, or None when the API could not be used."""
        try:
            return deregister(self.cfg, repo, github_factory=self._gf, pat_reader=self._pat)
        except (Refused, ApiError):
            return None


class SudoMinter(object):
    """The poller's minter when the PAT is root's (posix-root): two root commands through sudo, so the poller
    itself never holds the PAT or a code; it sees job ids, labels and exit codes."""

    def __init__(self, argv, runner=None, timeout=300):
        self.argv = list(argv)
        self.timeout = timeout
        self._runner = runner or (lambda argv: subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                              stderr=subprocess.DEVNULL, timeout=self.timeout))

    def _run(self, argv):
        """One call to the other side, bounded by `timeout`: a hang, a dead ssh or a missing program comes back
        as None and never stalls or stops the poller."""
        try:
            return self._runner(argv)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def queue(self):
        r = self._run(self.argv + ["queue"])
        if r is None:
            raise ApiError(0)               # unreadable this cycle: U1 counts it, nothing is deleted
        try:
            data = json.loads((r.stdout or b"").decode("utf-8"))
        except ValueError:
            data = None
        if r.returncode != OK or not isinstance(data, dict) or "error" in data:
            d = data if isinstance(data, dict) else {}
            raise ApiError(d.get("status", 0) or 0, d.get("retry_after"))
        return data

    def mint(self, repo, host):
        r = self._run(self.argv + ["mint", "--repo", repo, "--host", host])
        return FAILED if r is None else r.returncode

    def deregister(self, repo):
        try:
            check_format(repo)              # the name comes from the state file: never send a malformed one
        except Refused:
            return None
        r = self._run(self.argv + ["deregister", "--repo", repo])
        if r is None:
            return None                     # U2: retried next cycle, the repo stays blocked
        try:
            return int((r.stdout or b"").decode("ascii").split()[-1]) if r.returncode == OK else None
        except (ValueError, IndexError):
            return None


class RelayMinter(SudoMinter):
    """C1, the poller on fabric, which holds no PAT. `queue` and `deregister` are the holder's own commands over
    ssh (job ids, labels, words and counts come back). `mint` asks the runner host whether it is idle, then starts
    `ssh holder gb-actions mint --stdout` and `ssh host helper register --kind jit` with the first one's stdout
    handed to the second as its stdin: this process never reads the pipe, so the code crosses only a kernel pipe
    between two ssh processes, never this process's memory, a file, an argv or a log."""

    def __init__(self, cfg, runner=None, popen=None, run=ssh_run, timeout=300):
        h = cfg.get("holder")
        if not isinstance(h, dict):
            raise Refused("bad-config", "no holder section")
        if cfg.get("watch_repos") or cfg.get("allow_repos"):
            # the lists live in the HOLDER's config, under its ACL; a copy here would be one nobody reads
            raise Refused("bad-config", "allow_repos and watch_repos belong in the holder's config, not fabric's")
        command = h.get("command") or ["gb-actions"]
        _safe_words(list(command))
        SudoMinter.__init__(self, ssh_argv(h.get("ssh"), "holder.ssh") + list(command), runner=runner,
                            timeout=int(h.get("timeout") or timeout))
        self.cfg = cfg
        self._popen = popen or subprocess.Popen
        self._ssh = lambda argv, data: run(argv, data, timeout=self.timeout) if run is ssh_run else run(argv, data)

    def mint(self, repo, host):
        try:
            entry = host_entry(self.cfg, host)
            check_format(repo)
        except Refused as exc:
            return exc.code
        idle = self._ssh(remote_argv(entry["prefix"], entry["helper"], "check", "--jit-idle"), b"")
        if idle == TEMPFAIL:
            return TEMPFAIL                 # busy: its one-job runner lives
        if idle != OK:
            return FAILED                   # unreachable, hung or refusing: retried with backoff, nothing minted
        try:
            minter = self._popen(self.argv + ["mint", "--stdout", "--repo", repo, "--host", host],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except (OSError, ValueError, subprocess.SubprocessError):
            return FAILED
        try:
            helper = self._popen(remote_argv(entry["prefix"], entry["helper"], "register", "--repo", repo,
                                             "--kind", "jit"),
                                 stdin=minter.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError, subprocess.SubprocessError):
            helper = None
        finally:
            minter.stdout.close()          # the helper's ssh holds the only read end now
        rcs = []
        for p in (helper, minter):
            if p is None:
                rcs.append(FAILED)
                continue
            try:
                rcs.append(p.wait(timeout=self.timeout))
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                rcs.append(FAILED)
        rc_helper, rc_minter = rcs
        if rc_minter != OK:
            return rc_minter if rc_minter in (REFUSED, TEMPFAIL) else FAILED
        return rc_helper if rc_helper in (OK, TEMPFAIL, REFUSED) else FAILED


class PollState(object):
    """What the poller remembers between cycles, and between `--once` runs through `save`/`load`: job ids, host
    names, times and the backoff. No secret, ever."""

    def __init__(self):
        self.next_at = 0.0
        self.backoff = 0
        self.minted = {}           # job id -> when
        self.inflight = {}         # host -> [job id, when]
        self.said = set()          # (key, word): one log line per decision, not one per cycle
        self.blocked = {}          # repo -> [word, when, runners deleted or None]: no mint until unblocked
        self.retry = {}            # job id -> [failures, not before]: a failed or refused mint retries with backoff
        self.unreadable = {}       # repo -> consecutive cycles its gate could not be read
        self.queue_unreadable = 0  # consecutive cycles the whole queue could not be read
        self.known_repos = []      # the repos the last readable queue covered
        self.cycles = 0            # cycles that ran (not skipped by next_at)
        self.broken = False        # the state was lost: every repo held blocked until a clean cycle (persisted)
        self.problem = None        # what went wrong loading it, ALERTed each cycle until resolved (not persisted)

    def to_json(self):
        return {"next_at": self.next_at, "backoff": self.backoff,
                "minted": dict((str(k), v) for k, v in self.minted.items()),
                "inflight": dict((h, list(v)) for h, v in self.inflight.items()),
                "said": sorted([str(k), w] for k, w in self.said),
                "blocked": dict((r, list(v)) for r, v in self.blocked.items()),
                "unreadable": dict(self.unreadable), "queue_unreadable": self.queue_unreadable,
                "retry": dict((str(k), list(v)) for k, v in self.retry.items()),
                "known_repos": list(self.known_repos), "broken": bool(self.broken)}

    @classmethod
    def from_json(cls, d):
        """STRICT: any field of the wrong shape raises ValueError. A damaged state never loads as an empty one, which
        would silently lift every block (load_state decides what to do instead)."""
        if not isinstance(d, dict):
            raise ValueError("the state is not an object")
        st = cls()
        try:
            st.broken = bool(d.get("broken", False))
            for r, v in (d.get("blocked") or {}).items():
                if not (isinstance(v, list) and len(v) == 3 and isinstance(v[0], str)
                        and (v[2] is None or isinstance(v[2], int))):
                    raise ValueError("a blocked entry")
                check_format(str(r))
            st.next_at = float(d.get("next_at", 0))
            st.backoff = int(d.get("backoff", 0))
            st.minted = dict((int(k), float(v)) for k, v in (d.get("minted") or {}).items())
            st.inflight = dict((str(h), (int(v[0]), float(v[1]))) for h, v in (d.get("inflight") or {}).items())
            st.said = set((k if not k.isdigit() else int(k), w) for k, w in (d.get("said") or []))
            st.blocked = dict((str(r), list(v)) for r, v in (d.get("blocked") or {}).items())
            st.unreadable = dict((str(r), int(v)) for r, v in (d.get("unreadable") or {}).items())
            st.queue_unreadable = int(d.get("queue_unreadable", 0))
            st.retry = dict((int(k), [int(v[0]), float(v[1])]) for k, v in (d.get("retry") or {}).items())
            st.known_repos = [str(r) for r in (d.get("known_repos") or [])]
        except (AttributeError, TypeError, ValueError, IndexError, KeyError, Refused) as exc:
            raise ValueError("a malformed state field (%s)" % type(exc).__name__)
        return st


_FRAGMENT_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


def _read_state(path):
    with open(path, encoding="utf-8", errors="strict") as h:
        return PollState.from_json(json.load(h))


def _fragment_repos(*paths):
    """Every OWNER/NAME-shaped string in whatever bytes the damaged files still hold."""
    found = set()
    for p in paths:
        try:
            with open(p, "rb") as h:
                text = h.read(1 << 20).decode("utf-8", "replace")
        except OSError:
            continue
        for m in _FRAGMENT_REPO.findall(text):
            try:
                check_format(m)
                found.add(m)
            except Refused:
                pass
    return sorted(found)


def load_state(path):
    """The poller's state, FAIL CLOSED. `path` and its last good copy `path + ".good"` (kept by save_state):
      * neither exists: a first run, a fresh state (the only case that starts clean);
      * `path` loads and validates: it;
      * `path` missing, truncated, corrupt or invalid, the good copy fine: the good copy, with `problem` set;
      * both unusable: a BROKEN state: every repo named in either file's remains (and every repo the next queue
        reports) is held blocked and unreadable until a clean cycle re-establishes the state, with an ALERT
        each cycle."""
    good = path + ".good"
    if not os.path.exists(path) and not os.path.exists(good):
        return PollState()
    try:
        return _read_state(path)
    except (OSError, ValueError) as exc:
        first = "missing" if not os.path.exists(path) else "unusable (%s)" % type(exc).__name__
    try:
        st = _read_state(good)
        st.problem = "the state file is %s; loaded the last good copy" % first
        return st
    except (OSError, ValueError):
        pass
    st = PollState()
    st.broken = True
    st.known_repos = _fragment_repos(path, good)
    st.problem = "the state file is %s and its last good copy too" % first
    return st


def save_state(path, state):
    """The state file, then its last good copy (`path + ".good"`), each atomically at mode 0600. A broken state
    (rebuilt after both were lost) is saved but never becomes the good copy. A clean save resolves `problem`."""
    _write_state(path, state)
    if not state.broken:
        _write_state(path + ".good", state)
        state.problem = None


def _write_state(path, state):
    """Atomically (a temp file in the same directory, then rename), mode 0600. The state holds job ids, times,
    repo names and words: no secret, but nobody else's business either."""
    durable_write(path, json.dumps(state.to_json(), sort_keys=True), 0o600, tmp="%s.%d.tmp" % (path, os.getpid()))


RECHECK_MAX = 900


def unblock(state, repo):
    """The operator's re-enable: True when `repo` was blocked."""
    return state.blocked.pop(repo, None) is not None


def poller_settings(cfg):
    p = cfg.get("poller")
    if not isinstance(p, dict) or p.get("enabled") is not True:
        raise Refused("disabled", "poller.enabled is not true")
    # the gate is re-checked every cycle; both bounds keep a cycle at least every 15 minutes while GitHub answers
    return {"interval": min(RECHECK_MAX, max(10, int(p.get("interval", 60)))),
            "max_backoff": min(RECHECK_MAX, max(60, int(p.get("max_backoff", 900)))),
            "max_per_cycle": max(1, int(p.get("max_per_cycle", 4))), "inflight_ttl": int(p.get("inflight_ttl", 900)),
            "state_file": p.get("state_file") or ""}


def match_host(job_labels, hosts):
    """The first host (by name) whose labels include every label the job asks for; a job must ask for
    self-hosted. None when nothing matches."""
    want = set(l.lower() for l in job_labels)
    if "self-hosted" not in want:
        return None
    for name in sorted(hosts):
        if want <= set(l.lower() for l in hosts[name]["labels"]):
            return name
    return None


def poll_once(cfg, minter, state, log, now):
    """One cycle. At most one one-job runner in flight per host, at most max_per_cycle in all, never twice for one
    job; any API error backs off (doubling from the interval, capped, at least GitHub's retry-after)."""
    ps = poller_settings(cfg)
    if now < state.next_at:
        return 0
    state.cycles += 1
    if state.problem or state.broken:
        log("ALERT state %s%s" % (state.problem or "was lost",
                                  "; every repo held blocked until a clean cycle" if state.broken else ""))
    # U2: a blocked repo whose runners could not be deleted is retried every cycle, listed or not
    for repo in sorted(r for r, v in state.blocked.items() if v[2] is None):
        gone = minter.deregister(repo)
        state.blocked[repo][2] = gone
        log("%s; runners deregistered: %s; minting stopped until `gb-actions unblock --repo %s`"
            % (alert_line(repo, state.blocked[repo][0]),
               "unknown (the API failed; retrying every cycle)" if gone is None else "%s (on retry)" % gone, repo))
    try:
        data = minter.queue()
    except (ApiError, Refused) as exc:
        # the holder unreachable, rate limited, or refusing (e.g. its PAT file fails its check): nothing re-checked
        why = ("status %s" % exc.status) if isinstance(exc, ApiError) else ("refused-%s" % exc.word)
        retry = int(getattr(exc, "retry_after", 0) or 0)
        state.backoff = min(ps["max_backoff"], max(ps["interval"], state.backoff * 2, retry))
        state.next_at = now + state.backoff
        state.queue_unreadable += 1
        log("queue unavailable (%s); backing off %ds" % (why, state.backoff))
        if state.queue_unreadable % UNREADABLE_ALERT == 0:
            log("ALERT queue unreadable: no repo re-checked for %d cycles" % state.queue_unreadable)
        for repo in state.known_repos:     # every repo the queue covers went unchecked this cycle
            state.unreadable[repo] = state.unreadable.get(repo, 0) + 1
            n = state.unreadable[repo]
            if n % UNREADABLE_ALERT == 0:
                log("ALERT %s unreadable: not re-checked for %d cycles (queue: %s); nothing deregistered"
                    % (repo, n, why))
        return 0
    state.backoff = 0
    state.queue_unreadable = 0
    if state.broken:
        # FAIL CLOSED: hold every repo the queue reports, and every one the damaged files named, blocked (no mint, no
        # delete) and unreadable; one fully readable cycle lifts the hold (the holder re-gates each repo itself)
        for repo in sorted(set(data) | set(state.known_repos)):
            if repo not in state.blocked:
                state.blocked[repo] = ["state-lost", now, 0]
            state.unreadable[repo] = state.unreadable.get(repo, 0) + 1
        clean = all(not (data[r] or {}).get("refused") for r in data)
        if clean:
            for repo in [r for r, v in state.blocked.items() if v[0] == "state-lost"]:
                del state.blocked[repo]
                state.unreadable.pop(repo, None)
            state.broken = False
            state.problem = None
            log("state re-established by a clean cycle: holds lifted for %d repos" % len(data))
            state.known_repos = sorted(data)
            state.next_at = now + ps["interval"]
            return 0                       # minting resumes next cycle
    state.known_repos = sorted(data)
    state.next_at = now + ps["interval"]
    hosts = {}
    for name in sorted(cfg.get("hosts") or {}):
        try:
            hosts[name] = host_entry(cfg, name)
        except Refused as exc:
            if (name, exc.word) not in state.said:
                state.said.add((name, exc.word))
                log("host %s refused-%s; not used" % (name, exc.word))
    queued = set()
    for repo in data:
        for job in (data[repo] or {}).get("jobs") or []:
            queued.add(job["id"])
    for host, (jid, when) in list(state.inflight.items()):
        if jid not in queued or now - when > ps["inflight_ttl"]:
            del state.inflight[host]
            if jid in queued:
                # C2: a one-job runner takes ANY matching queued job; if it took another one, the job it was minted
                # for is still waiting. Once the host's in-flight entry lapses, that job is eligible again.
                state.minted.pop(jid, None)
    for jid in list(state.retry):
        if jid not in queued:
            del state.retry[jid]
    for jid, when in list(state.minted.items()):
        if now - when > 86400:
            del state.minted[jid]
    minted = 0
    for repo in sorted(data):
        entry = data[repo] or {}
        word = entry.get("refused")
        # U1: count the cycles in which this repo's gate could not be read; a readable answer resets the count
        if word and word not in ALERT_WORDS:
            state.unreadable[repo] = state.unreadable.get(repo, 0) + 1
            n = state.unreadable[repo]
            if n % UNREADABLE_ALERT == 0:
                log("ALERT %s unreadable: not re-checked for %d cycles (%s); nothing deregistered" % (repo, n, word))
        elif not state.broken:              # while the state is lost every repo stays unreadable
            state.unreadable.pop(repo, None)
        # a condition that READS as failed deletes and blocks in every load mode: a "state-lost" hold means no mint,
        # never no delete, so it is replaced by the real (sticky) ALERT block here
        if word in ALERT_WORDS and state.blocked.get(repo, [None])[0] not in ALERT_WORDS:
            # a condition stopped holding: deregister every runner of the repo and stop minting until unblocked
            gone = minter.deregister(repo)
            state.blocked[repo] = [word, now, gone]
            for host, (jid, _w) in list(state.inflight.items()):
                if any(j["id"] == jid for j in entry.get("jobs") or []):
                    del state.inflight[host]
            log("%s; runners deregistered: %s; minting stopped until `gb-actions unblock --repo %s`"
                % (alert_line(repo, word), "unknown (the API failed; retrying every cycle)" if gone is None else gone,
                   repo))
        if repo in state.blocked:
            continue
        if word:
            if (repo, word) not in state.said:
                state.said.add((repo, word))
                log("%s refused-%s this cycle (could not be checked); not minted for" % (repo, word))
            continue
        for job in entry.get("jobs") or []:
            jid = job["id"]
            if jid in state.minted or now < state.retry.get(jid, [0, 0])[1]:
                continue
            host = match_host(job.get("labels") or [], hosts)
            if host is None:
                if (jid, "no-host") not in state.said:
                    state.said.add((jid, "no-host"))
                    log("%s job %s: no host matches its labels" % (repo, jid))
                continue
            if host in state.inflight or minted >= ps["max_per_cycle"]:
                continue
            rc = minter.mint(repo, host)
            if rc == OK:
                state.minted[jid] = now
                state.inflight[host] = (jid, now)
                state.retry.pop(jid, None)
                minted += 1
                log("%s job %s: one-job runner started on %s" % (repo, jid, host))
            elif rc == TEMPFAIL:
                if (jid, "busy") not in state.said:
                    state.said.add((jid, "busy"))
                    log("%s job %s: %s busy; retrying each cycle" % (repo, jid, host))
            else:
                # C2: a failure or refusal is retried with backoff (doubling from the interval, capped), not never
                n = state.retry.get(jid, [0, 0])[0] + 1
                wait = min(RECHECK_MAX, ps["interval"] * (2 ** (n - 1)))
                state.retry[jid] = [n, now + wait]
                if rc == REFUSED:
                    state.next_at = now        # re-check at once: the next queue says which condition failed
                    log("%s (job %s on %s); re-checking now; retry in %ds"
                        % (alert_line(repo, "mint-refused"), jid, host, wait))
                else:
                    log("%s job %s: mint on %s failed (exit %s); retry in %ds" % (repo, jid, host, rc, wait))
    log("cycle ok: %d repos, %d queued jobs, %d unreadable, %d blocked, %d minted"
        % (len(data), len(queued), sum(1 for r in data if (data[r] or {}).get("refused")
                                       and (data[r] or {})["refused"] not in ALERT_WORDS),
           len(state.blocked), minted))
    return minted


def run_poller(cfg, minter, log, sleep=time.sleep, clock=time.time, cycles=None, state=None, on_cycle=None):
    """The loop. `on_cycle(state)` runs after every cycle that ran (the CLI saves the state file there), so a loop
    that never returns still keeps its blocks, counts and in-flight entries across a restart."""
    state = state or PollState()
    n = 0
    while cycles is None or n < cycles:
        before = state.cycles
        poll_once(cfg, minter, state, log, clock())
        if on_cycle is not None and state.cycles != before:
            on_cycle(state)
        n += 1
        if cycles is not None and n >= cycles:
            break
        sleep(max(1.0, min(5.0, state.next_at - clock())))
    return state
