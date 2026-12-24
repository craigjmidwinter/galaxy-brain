"""stem-pin's logic: build a pin, move the links, restart stemd, smoke, revert.

The CLI and its selftest are bin/stem-pin; this file is the mechanism, and
every side effect it has goes through an `Env` so a test can hand it a scratch
HOME, a throwaway repo, a fake restart and a fake stem-status.

THE METHOD IT AUTOMATES is the hand install recipe recorded in two earlier
INSTALLED-<pin>.md notes:

  1. A pin is a detached worktree at <pins>/<prefix><sha7> (PIN_PREFIX below), built by
     cherry-picking (-x) reviewed commits onto the live pin, with each pick's
     patch-id equal to the reviewed commit's (1:1).
  2. The nine links in ~/.local/bin are moved to the new pin's bin/, each
     backed up first as <link>.bak-<YYYYmmddHHMM UTC>. A link outside the nine
     is added only when the caller names it.
  3. `systemctl --user restart stemd` with XDG_RUNTIME_DIR=/run/user/<uid>.
  4. Smoke: the newest daemon-start names build = sha256[:12] of the pin's
     bin/stemd, after a clean stop; `stem-status --no-probe` answers.
  5. Revert = move each link back from its .bak, restart, smoke again.

The changed tools' --selftest run BEFORE any link moves, against the built
pin, with a scratch state home. The gate is the reviewer's "0 new failures": a tool
whose selftest fails on the new pin counts only if it passes on the --onto pin
(or is new, so has no baseline). A known, pre-existing selftest failure on
the live pin line (stem-board-feed's check 7 once) is exactly the case that
rule exists for.

With --selftests-verified-at RECORD, a runner's evidence record that the changed tools passed
on the SAME bytes elsewhere replaces those local selftests, and only the smoke runs here; see
"selftests verified elsewhere" below for the record and every check it must pass.

THE BUS. One line per outcome, and nothing in it but ids, shas, stamps and
enums: no commit subjects, no paths, no error text. Where the human detail
lives is the INSTALLED-<pin>.md record (a real run only) and stderr.
"""
import _stem_flock as FL
import calendar
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import _stem as C

SOURCE = "stem-pin"

#: The nine links an install moves, in the order the hand recipe lists them.
LINKS = ("stemd", "stem-sweep", "stem-ask", "stem-notify", "stem-events",
         "stem-router", "stem-send", "stem-request", "stem-board-feed")

#: The pin directory prefix: a pin is <pins-dir>/<PIN_PREFIX><sha7>, and the bus line's
#: `pin` field is that name. In order: STEM_PIN_PREFIX (lowercase letters, digits and '-',
#: ending in '-'); else the prefix of the pin the live stemd link already points into, so an
#: installation keeps its own naming with nothing set; else DEFAULT_PIN_PREFIX.
DEFAULT_PIN_PREFIX = "pin-"
#: Any pin directory name: <prefix><sha7>.
PIN_RE = re.compile(r"([a-z0-9][a-z0-9-]{0,31}-)[0-9a-f]{7}\Z")
#: A real run writes its INSTALLED-<pin>.md record to --records-dir, else STEM_PIN_RECORDS,
#: else the pins dir itself, beside the pins it describes.


def _pin_prefix(value=None, live=""):
    """STEM_PIN_PREFIX (or `value`) when it is well formed, else `live` (the live pin's own
    prefix, when there is one), else DEFAULT_PIN_PREFIX."""
    v = os.environ.get("STEM_PIN_PREFIX", "") if value is None else value
    if v and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}-", v):
        return v
    fallback = live or DEFAULT_PIN_PREFIX
    if v:
        print("stem-pin: STEM_PIN_PREFIX %r is not a plain prefix ending in '-'; using %r"
              % (v, fallback), file=sys.stderr)
    return fallback


def live_prefix(bin_dir, pins_dir):
    """The prefix of the pin the live stemd link points into, or '' when it points nowhere
    under pins_dir."""
    real = os.path.realpath(os.path.join(bin_dir, "stemd"))
    pin_dir = os.path.dirname(os.path.dirname(real))
    if os.path.dirname(pin_dir) != os.path.realpath(pins_dir):
        return ""
    m = PIN_RE.match(os.path.basename(pin_dir))
    return m.group(1) if m else ""


PIN_PREFIX = _pin_prefix()
EV_INSTALLED = "pin-installed"
EV_REVERTED = "pin-reverted"
EV_REFUSED = "pin-install-refused"
SMOKE_OK = "ok"
SMOKE_FAILED = "failed"

# refusals (install and plan)
R_ONTO_MISSING = "onto-pin-missing"
R_DIRTY = "onto-pin-dirty"
R_LINKS = "links-not-on-onto"
R_UNKNOWN_COMMIT = "unknown-commit"
R_MERGE_COMMIT = "merge-commit"
R_CONFLICT = "cherry-pick-conflict"
R_PATCH_ID = "patch-id-mismatch"
R_BUILD_MISMATCH = "build-tree-mismatch"
R_TARGET_EXISTS = "target-pin-exists"
R_BACKUP_EXISTS = "backup-exists"
R_NEW_LINK = "new-link-invalid"
R_SELFTEST = "selftest-regression"
R_LOCKED = "install-in-progress"
R_GIT = "git-error"
REFUSALS = (R_ONTO_MISSING, R_DIRTY, R_LINKS, R_UNKNOWN_COMMIT, R_MERGE_COMMIT,
            R_CONFLICT, R_PATCH_ID, R_BUILD_MISMATCH, R_TARGET_EXISTS,
            R_BACKUP_EXISTS, R_NEW_LINK, R_SELFTEST, R_LOCKED, R_GIT)

# revert reasons: the ones a caller may give, and the ones a smoke produces
R_MANUAL = "manual"
R_SUITE = "suite-regression"     # the 24-hour suite check's entry point (not built here)
R_SMOKE = "smoke"                # a person who saw a smoke problem the program did not
MANUAL_REASONS = (R_MANUAL, R_SUITE, R_SMOKE)
R_RESTART = "smoke-restart-failed"
R_SMOKE_NO_START = "smoke-no-daemon-start"
R_SMOKE_BUILD = "smoke-wrong-build"
R_SMOKE_UNCLEAN = "smoke-not-clean-stop"
R_SMOKE_STATUS = "smoke-status-failed"
SMOKE_REASONS = (R_RESTART, R_SMOKE_NO_START, R_SMOKE_BUILD, R_SMOKE_UNCLEAN,
                 R_SMOKE_STATUS)
REASONS = REFUSALS + MANUAL_REASONS + SMOKE_REASONS

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_REVERTED = 3          # installed, smoke failed, reverted, reverted state smokes ok
EXIT_REVERT_FAILED = 4     # a revert whose own smoke failed: look at it now

POLL = 0.5                 # seconds between bus reads while waiting for daemon-start
SELFTEST_TIMEOUT = 1800    # stemd's own selftest is long; this is a hang guard (at an idle machine's speed)
SELFTEST_LOAD_CAP = 3      # the guard grows with load per core, up to this many times


def selftest_timeout(base=None, load=None, cores=None):
    """The hang guard for one selftest, scaled by the machine's load per core (1x idle, up to SELFTEST_LOAD_CAP x).
    A loaded host runs the same selftest slower, and a guard sized for an idle one refused pins for being busy
    (2026-12-01: stemd's selftest at load ~10 on 4 cores). It stays a hang guard: a true hang still ends."""
    base = SELFTEST_TIMEOUT if base is None else base
    try:
        load = os.getloadavg()[0] if load is None else load
        cores = (os.cpu_count() or 1) if cores is None else cores
    except (OSError, AttributeError):        # no getloadavg (Windows): the base guard
        return base
    return int(base * min(SELFTEST_LOAD_CAP, max(1.0, float(load) / max(1, cores))))
SCRUB_ENV = ("GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE", "TMUX")


class Refused(Exception):
    def __init__(self, reason, detail=""):
        Exception.__init__(self, reason)
        self.reason = reason
        self.detail = detail


# ----- the environment ---------------------------------------------------------


def _restart_stemd():
    if os.name == "nt":                         # systemd --user is Linux only (finding 9);
        return False                            # stem-pin's main() refuses on Windows by name
    env = dict(os.environ, XDG_RUNTIME_DIR="/run/user/%d" % os.getuid())
    try:
        r = subprocess.run(["systemctl", "--user", "restart", "stemd"], env=env,
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def run_tool_selftest(path):
    """`<path> --selftest` in a scratch world: scratch HOME, state home and
    TMUX_TMPDIR, the bus/state overrides and TMUX unset, no bytecode written
    into the pin. True when it exits 0."""
    tmp = tempfile.mkdtemp(prefix="stem-pin-selftest.")
    try:
        env = {k: v for k, v in os.environ.items() if k not in SCRUB_ENV}
        for d in ("home", "state"):
            os.makedirs(os.path.join(tmp, d))
        env.update(C.scratch_home(os.path.join(tmp, "home")))
        env.update({"CC_COCKPIT_STATE": os.path.join(tmp, "state"),
                    "TMUX_TMPDIR": tmp, "PYTHONDONTWRITEBYTECODE": "1"})
        name = os.path.basename(path)
        guard = selftest_timeout()
        try:
            r = subprocess.run([path, "--selftest"], env=env, cwd=tmp,
                               stdin=subprocess.DEVNULL, capture_output=True,
                               timeout=guard)
        except subprocess.TimeoutExpired:
            # SAY WHICH, so a refusal can be read: a hang guard on a loaded box is not a regression in the code
            # (2026-12-01: a pin was refused 'stemd' with nothing to tell a timeout from a failing case).
            sys.stderr.write("stem-pin: %s --selftest TIMED OUT after %d s (the hang guard, scaled for load)\n" % (name, guard))
            return False
        except (OSError, subprocess.SubprocessError) as e:
            sys.stderr.write("stem-pin: %s --selftest did not run: %s\n" % (name, e))
            return False
        if r.returncode != 0:
            tail = (r.stdout + b"\n" + r.stderr).decode("utf-8", "replace").strip().splitlines()[-12:]
            sys.stderr.write("stem-pin: %s --selftest rc %d; its last lines:\n%s\n"
                             % (name, r.returncode, "\n".join("    " + l[:200] for l in tail)))
        return r.returncode == 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Env:
    """Every path and side effect stem-pin uses. The defaults are the real
    host; the selftest replaces all of them."""

    def __init__(self, repo, pins_dir, bin_dir, records_dir):
        self.repo = repo
        self.pins_dir = pins_dir
        self.bin_dir = bin_dir
        self.records_dir = records_dir
        #: where a bare --selftests-verified-at run id is looked up
        self.runs_dir = os.environ.get("STEM_PIN_RUNS_DIR") or \
            os.path.join(os.path.expanduser("~"), RUNS_DIR_DEFAULT)
        self.restart = _restart_stemd
        self.status = self._status
        self.selftest = run_tool_selftest
        self.now = time.time
        self.sleep = time.sleep
        self.smoke_wait = 30.0
        self.write_record = False
        self.out = lambda s: print(s)
        self.err = lambda s: print(s, file=sys.stderr)

    @classmethod
    def default(cls, repo=None, pins_dir=None, bin_dir=None, records_dir=None):
        global PIN_PREFIX
        home = os.path.expanduser("~")
        pins_dir = pins_dir or os.path.join(home, ".local", "share", "brainstem-pins")
        bin_dir = bin_dir or os.path.join(home, ".local", "bin")
        e = cls(repo=repo or os.path.join(home, "workspace", "brainstem"),
                pins_dir=pins_dir, bin_dir=bin_dir,
                records_dir=records_dir or os.environ.get("STEM_PIN_RECORDS") or pins_dir)
        PIN_PREFIX = _pin_prefix(live=live_prefix(bin_dir, pins_dir))
        try:
            e.smoke_wait = float(os.environ.get("STEM_PIN_SMOKE_WAIT", "30"))
        except ValueError:
            pass
        return e

    def _status(self):
        cand = os.path.join(self.bin_dir, "stem-status")
        exe = cand if os.access(cand, os.X_OK) else shutil.which("stem-status")
        if not exe:
            return False
        try:
            r = subprocess.run([exe, "--no-probe"], capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return False
        return r.returncode == 0 and bool(r.stdout.strip())


# ----- git ---------------------------------------------------------------------


def _git(repo, *args, check=True, input=None):
    r = subprocess.run(["git", "-C", repo, "-c", "commit.gpgsign=false"] + list(args),
                       capture_output=True, text=True, input=input, timeout=300)
    if check and r.returncode != 0:
        raise Refused(R_GIT, "git %s: %s" % (" ".join(args[:2]), r.stderr.strip()[:300]))
    return r


def _rev(repo, rev):
    r = _git(repo, "rev-parse", "--verify", "--quiet", rev + "^{commit}", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def _pick_tree(repo, base, ours, theirs):
    """The merge that picks `theirs` (a commit whose parent is `base`) onto `ours`, as `git merge-tree
    --write-tree` over three throwaway commits: one root commit carrying base's tree, and one child of it for
    each side. Their only merge base is that root, so this is the three-way merge of (base, ours, theirs) and
    nothing else. `--merge-base=` says the same in one flag, but only from git 2.40; git 2.38 and 2.39 (Debian
    12 ships 2.39) refuse the flag, and that refusal used to be reported as "does not apply cleanly".
    Nothing references the three commits, and git gc collects them."""
    def tree_commit(rev, *parent):
        return _git(repo, "commit-tree", rev + "^{tree}", "-m", "stem-pin plan", *parent).stdout.strip()
    root = tree_commit(base)
    return _git(repo, "merge-tree", "--write-tree", "--no-messages",
                tree_commit(ours, "-p", root), tree_commit(theirs, "-p", root), check=False)


def _patch_id(repo, a, b):
    diff = _git(repo, "diff-tree", "-p", "--full-index", a, b).stdout
    if not diff.strip():
        return ""
    out = _git(repo, "patch-id", "--stable", input=diff).stdout.split()
    return out[0] if out else ""


def _blob_sha256(repo, tree, path):
    r = subprocess.run(["git", "-C", repo, "cat-file", "blob", "%s:%s" % (tree, path)],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        return None
    return hashlib.sha256(r.stdout).hexdigest()[:12]


def _tree_has(repo, tree, path):
    return _git(repo, "cat-file", "-e", "%s:%s" % (tree, path), check=False).returncode == 0


def _file_build(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except OSError:
        return "unknown"


# ----- the plan ----------------------------------------------------------------


class Step:
    def __init__(self, commit):
        self.commit = commit
        self.ok = False
        self.reason = None
        self.patch_id = ""
        self.picked_patch_id = ""
        self.subject = ""


class Plan:
    def __init__(self):
        self.onto = None
        self.onto_pin = None
        self.onto_dir = None
        self.commits = []
        self.steps = []
        self.final_tree = None
        self.changed = []
        self.build = None
        self.links = list(LINKS)
        self.new_links = []
        self.reason = None
        self.detail = ""


def pin_name(sha):
    return PIN_PREFIX + sha[:7]


def pin_of(path):
    """The pin dir name a link target lives in, or '' when it is not a pin."""
    d = os.path.basename(os.path.dirname(os.path.dirname(path)))
    return d if d.startswith(PIN_PREFIX) or PIN_RE.match(d) else ""


def _link_targets(env):
    return {t: os.path.realpath(os.path.join(env.bin_dir, t)) for t in LINKS}


def _changed_tools(repo, old_tree, new_tree):
    """The executables under bin/ the picks add or change, in LINKS order then
    by name. A change to library code (bin/_*) reaches every one of the nine."""
    names = _git(repo, "diff-tree", "-r", "--name-status", old_tree, new_tree,
                 "--", "bin/").stdout.split("\n")
    tools, lib = set(), False
    for line in names:
        parts = line.split("\t")
        if len(parts) < 2 or parts[0].startswith("D"):
            continue
        path = parts[-1]
        rel = path[len("bin/"):]
        if "/" in rel:
            continue
        if rel.startswith("_"):
            lib = lib or rel.endswith(".py")
            continue
        mode = _git(repo, "ls-tree", new_tree, path).stdout.split(" ")[0]
        if mode == "100755":
            tools.add(rel)
    if lib:
        tools.update(t for t in LINKS if _tree_has(repo, new_tree, "bin/" + t))
    return [t for t in LINKS if t in tools] + sorted(tools - set(LINKS))


def make_plan(env, onto, commits, new_links):
    """Everything install will check, done in the object store: no worktree,
    no ref and no link is touched. Returns a Plan; plan.reason is set when
    install would refuse."""
    p = Plan()
    try:
        _plan(env, p, onto, commits, new_links)
    except Refused as r:
        p.reason, p.detail = r.reason, r.detail
    return p


def _plan(env, p, onto, commits, new_links):
    repo = env.repo
    p.onto = _rev(repo, onto)
    if not p.onto:
        raise Refused(R_ONTO_MISSING, "--onto %s is not a commit in %s" % (onto, repo))
    p.onto_pin = pin_name(p.onto)
    p.onto_dir = os.path.join(env.pins_dir, p.onto_pin)
    if not os.path.isdir(p.onto_dir):
        raise Refused(R_ONTO_MISSING, "no pin dir %s" % p.onto_dir)
    head = _git(p.onto_dir, "rev-parse", "HEAD", check=False).stdout.strip()
    if head != p.onto:
        raise Refused(R_ONTO_MISSING, "%s is at %s, not %s" % (p.onto_dir, head[:12], p.onto[:12]))
    if _git(p.onto_dir, "status", "--porcelain").stdout.strip():
        raise Refused(R_DIRTY, "%s has uncommitted changes" % p.onto_dir)
    want = os.path.realpath(p.onto_dir)
    off = [t for t, v in _link_targets(env).items()
           if v != os.path.join(want, "bin", t)]
    if off:
        raise Refused(R_LINKS, "not on %s: %s" % (p.onto_pin, ", ".join(off)))

    cur = p.onto
    for c in commits:
        s = Step(c)
        p.steps.append(s)
        full = _rev(repo, c)
        if not full:
            s.reason = R_UNKNOWN_COMMIT
            raise Refused(R_UNKNOWN_COMMIT, "%s is not a commit" % c)
        s.commit = full
        p.commits.append(full)
        parents = _git(repo, "rev-list", "--parents", "-n1", full).stdout.split()[1:]
        if len(parents) != 1:
            s.reason = R_MERGE_COMMIT
            raise Refused(R_MERGE_COMMIT, "%s has %d parents" % (full[:12], len(parents)))
        s.subject = _git(repo, "log", "-1", "--format=%s", full).stdout.strip()
        m = _pick_tree(repo, parents[0], cur, full)
        if m.returncode == 1:                    # merge-tree's own "there were conflicts"
            s.reason = R_CONFLICT
            raise Refused(R_CONFLICT, "%s does not apply cleanly" % full[:12])
        if m.returncode != 0:                    # git itself failed: never reported as a conflict
            s.reason = R_GIT
            raise Refused(R_GIT, "git merge-tree: %s" % m.stderr.strip()[:300])
        tree = m.stdout.split()[0]
        prev_tree = _git(repo, "rev-parse", cur + "^{tree}").stdout.strip()
        s.patch_id = _patch_id(repo, parents[0], full)
        s.picked_patch_id = _patch_id(repo, prev_tree, tree)
        if not s.patch_id or s.patch_id != s.picked_patch_id:
            s.reason = R_PATCH_ID
            raise Refused(R_PATCH_ID, "%s picks as a different patch" % full[:12])
        s.ok = True
        # a throwaway commit object so the next pick has a commit to merge onto;
        # nothing references it, and git gc collects it
        cur = _git(repo, "commit-tree", tree, "-p", cur, "-m", "stem-pin plan").stdout.strip()
        p.final_tree = tree
    if p.final_tree is None:
        p.final_tree = _git(repo, "rev-parse", p.onto + "^{tree}").stdout.strip()

    onto_tree = _git(repo, "rev-parse", p.onto + "^{tree}").stdout.strip()
    p.changed = _changed_tools(repo, onto_tree, p.final_tree)
    p.build = _blob_sha256(repo, p.final_tree, "bin/stemd") or "unknown"
    for n in new_links:
        if (n in LINKS or n in p.new_links or "/" in n or n.startswith(".")
                or not _tree_has(repo, p.final_tree, "bin/" + n)
                or os.path.lexists(os.path.join(env.bin_dir, n))):
            raise Refused(R_NEW_LINK, "--new-link %s: must be a new bin/ file of the "
                          "pin that is not already in %s" % (n, env.bin_dir))
        p.new_links.append(n)


def plan_cli(env, onto, commits, new_links, verified_at=None):
    p = make_plan(env, onto, commits, new_links)
    out = env.out
    out("onto      %s  (%s)" % (p.onto_pin or "?", (p.onto or onto)[:12]))
    for s in p.steps:
        mark = "ok  " if s.ok else "FAIL"
        out("  pick %s %s %s%s" % (mark, s.commit[:12], s.subject[:60],
                                   "" if s.ok else "  [%s]" % s.reason))
        if s.patch_id:
            out("            patch-id %s -> %s" % (s.patch_id[:12], s.picked_patch_id[:12] or "(empty)"))
    if p.reason:
        out("REFUSED   %s: %s" % (p.reason, p.detail))
        return EXIT_REFUSED
    out("links     %s" % " ".join(p.links))
    if p.new_links:
        out("new links %s" % " ".join(p.new_links))
    out("selftests %s" % (" ".join(p.changed) or "(none: no tool changed)"))
    if verified_at is not None:
        for row in verdict_table(verify_record(env, verified_at, p.onto, p.final_tree, p.changed)):
            out(row)
    out("build     %s  (sha256[:12] of the pin's bin/stemd; the daemon-start must name it)"
        % p.build)
    out("dry run: nothing was built, linked or restarted")
    return EXIT_OK


# ----- selftests verified elsewhere (--selftests-verified-at) ------------------
#
# Bosun's design of 2026-12-01 and its content-matching amendment: the changed tools' selftests
# may run on another host (a testbox run, a fleet node) instead of here, and an install skips
# them locally when an EVIDENCE RECORD the runner wrote proves they passed on the same bytes.
# The record is JSON, written by the runner (never by stem-pin):
#   run_id, runner, host        plain ids (letters, digits, . _ -; at most 64)
#   finished_at                 UTC ISO, e.g. 2026-12-01T22:38:54Z
#   selftests                   {"<tool>": {"rc": 0, "seconds": N}, ...}
#   blobs                       {"<name under bin/>": "<blob sha>", ...}   (optional)
#   tree                        the tree of the tested bin/ dir             (optional)
#   brainstem_tree              the tree of the tested brainstem root       (optional)
# ALL of these must hold, else the local selftests run exactly as without the flag:
#   1. the record is a regular file (lstat: never a symlink), this user's, and not group- or
#      other-WRITABLE (_stem_winacl.trust_problem, the trust files' one test). A record of mode
#      0660 (or 0640 plus a group-write ACL, which shows as the group write bit) is refused:
#      the runner must write it 0600 or 0640.
#      Looked up by RUN ID, two more (review N1): the runs dir itself is not a symlink, is this
#      user's and not group- or other-writable (0700 or 0750; else record-untrusted), and the
#      record's run_id IS the id asked for (else record-invalid: a record renamed onto another
#      id). A path the operator typed is checked as the file alone.
#   2. its content is the built pin's: the record's `tree` is the pin's `<commit>:bin`, or its
#      `brainstem_tree` is the pin's root tree `<commit>^{tree}` (a galaxy-brain record writes
#      `<gb sha>:brainstem`, which IS the standalone root tree when the two hold the same bytes),
#      or, file by file, the record's `blobs` is the pin's WHOLE bin/ map: every file under bin/
#      in the pin is listed with its blob `<commit>:bin/<name>`, and the record lists nothing the
#      pin lacks (review M1: never only the files the record chose to list, since a changed
#      tool's selftest loads unchanged libraries and sibling tools). A missing name is
#      blob-missing; a differing blob, or a record file not in the pin, is blob-mismatch.
#   3. every changed tool has selftests[tool].rc == 0; a changed tool missing fails.
#   4. finished_at is at most 24 h old (and not more than 5 minutes in the future).
# Any failure to parse the record (bad UTF-8, deep nesting, a huge number) is record-invalid,
# and any unexpected error while checking it falls back too: the record is never a way to make
# install raise past its clean-up and its bus line (review N2).

#: where a bare run id is looked up: $STEM_PIN_RUNS_DIR, else this under the home directory
RUNS_DIR_DEFAULT = os.path.join("shared-agent-docs", "bosun", "testbox-runs")
RECORD_MAX_AGE = 24 * 3600
RECORD_MAX_SKEW = 300
RECORD_MAX_BYTES = 1 << 20
RECORD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
RECORD_SHA_RE = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?\Z")
RECORD_TIME_RE = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|\+00:00)\Z")
SELFTESTS_VERIFIED = "verified"
SELFTESTS_LOCAL = "local"
# why a record was not used (an enum: it goes on the bus as selftests_fallback)
V_UNREADABLE = "record-unreadable"
V_SYMLINK = "record-symlink"
V_NOT_REGULAR = "record-not-regular"
V_UNTRUSTED = "record-untrusted"
V_INVALID = "record-invalid"
V_STALE = "record-stale"
V_BLOB_MISSING = "blob-missing"
V_BLOB_MISMATCH = "blob-mismatch"
V_SELFTEST_MISSING = "selftest-missing"
V_SELFTEST_FAILED = "selftest-failed"
VERIFY_FALLBACKS = (V_UNREADABLE, V_SYMLINK, V_NOT_REGULAR, V_UNTRUSTED, V_INVALID, V_STALE,
                    V_BLOB_MISSING, V_BLOB_MISMATCH, V_SELFTEST_MISSING, V_SELFTEST_FAILED)


class Verdict:
    """What a record proves about one pin. `code` is None when it proves everything."""

    def __init__(self):
        self.code = V_INVALID
        self.detail = ""
        self.run_id = self.runner = self.host = self.finished_at = ""
        self.matched_by = ""          # "tree", "brainstem_tree" or "blobs"
        self.tree8 = ""               # the built pin's bin/ tree, first 8 hex
        self.tools = []               # the changed tools
        self.rows = []                # (name, "match" | "DIFF" | "MISSING", pin blob, record blob)
        self.rcs = []                 # (tool, rc or None)

    @property
    def ok(self):
        return self.code is None

    def line(self):
        return "selftests verified at %s (%s %s, %d tools, tree %s); local: smoke only" % (
            self.run_id, self.runner, self.host, len(self.tools), self.tree8)

    def fallback_line(self):
        return "stem-pin: selftests record not used (%s: %s); running the local selftests" % (
            self.code, self.detail)


def _is_path_arg(arg):
    return os.sep in arg or "/" in arg or arg.endswith(".json")


def resolve_record(env, arg):
    """A record argument is a PATH when it has a separator or ends in .json, else a RUN ID looked
    up as <runs dir>/<id>.json. Returns (path, None) or (None, (code, detail))."""
    if _is_path_arg(arg):
        return arg, None
    if RECORD_ID_RE.match(arg):
        return os.path.join(env.runs_dir, arg + ".json"), None
    return None, (V_INVALID, "neither a path nor a run id")


def record_trust_problem(st, path):
    """None, or why a record whose stat is `st` is not trusted: the trust files' one owner and
    writability test (POSIX: this uid, no group/other write bit; Windows: owner and ACL)."""
    import _stem_winacl as WACL
    return WACL.trust_problem(st, path)


def runs_dir_problem(d):
    """None, or why the runs dir a bare run id is read from is not trusted (review N1): it must
    not be a symlink, must be a directory, and must pass the same owner and writability test as
    the record (this user's, no group or other write bit). A dir that does not exist is None:
    the record lookup then says "no such record"."""
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        return None
    except OSError as e:
        return "cannot stat the runs dir: %s" % (e.strerror or e)
    if stat.S_ISLNK(st.st_mode):
        return "the runs dir is a symlink"
    if not stat.S_ISDIR(st.st_mode):
        return "the runs dir is not a directory"
    why = record_trust_problem(st, d)
    return "the runs dir: %s; it must be this user's, 0700 or 0750" % why if why else None


def read_record(path):
    """(the record, None) or (None, (code, detail)). The detail never names the path."""
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return None, (V_UNREADABLE, "no such record")
    except OSError as e:
        return None, (V_UNREADABLE, "cannot stat it: %s" % (e.strerror or e))
    if stat.S_ISLNK(lst.st_mode):
        return None, (V_SYMLINK, "the record is a symlink")
    if not stat.S_ISREG(lst.st_mode):
        return None, (V_NOT_REGULAR, "the record is not a regular file")
    fd = None
    try:
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError as e:
            return None, (V_UNREADABLE, "cannot open it: %s" % (e.strerror or e))
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != (lst.st_dev, lst.st_ino):
            return None, (V_NOT_REGULAR, "the record changed while it was opened")
        why = record_trust_problem(st, path)
        if why:
            return None, (V_UNTRUSTED, "%s; the runner must write it 0600 or 0640" % why)
        if st.st_size > RECORD_MAX_BYTES:
            return None, (V_INVALID, "over %d bytes" % RECORD_MAX_BYTES)
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(RECORD_MAX_BYTES + 1)
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > RECORD_MAX_BYTES:
        return None, (V_INVALID, "over %d bytes" % RECORD_MAX_BYTES)
    try:
        rec = json.loads(raw.decode("utf-8"))
    except Exception:                        # noqa: BLE001 -- ANY parse failure (bad UTF-8, a
        # syntax error, RecursionError from deep nesting, a number past the digit limit) is a
        # record that is not used, never an exception out of install (review N2)
        return None, (V_INVALID, "not parseable JSON")
    if not isinstance(rec, dict):
        return None, (V_INVALID, "not a JSON object")
    return rec, None


def _record_names(rec):
    """The record's blobs keyed by name under bin/ ('bin/x' and 'brainstem/bin/x' are 'x'),
    or None when they are malformed or two spellings of one name disagree."""
    blobs = rec.get("blobs", {})
    if not isinstance(blobs, dict):
        return None
    out = {}
    for k, v in blobs.items():
        if not isinstance(k, str) or not isinstance(v, str) or not RECORD_SHA_RE.match(v):
            return None
        for pre in ("brainstem/bin/", "bin/"):
            if k.startswith(pre):
                k = k[len(pre):]
                break
        if not k or out.get(k, v) != v:
            return None
        out[k] = v
    return out


def _parse_utc(s):
    m = RECORD_TIME_RE.match(s) if isinstance(s, str) else None
    if not m:
        return None
    try:
        return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def _bin_blobs(repo, rev):
    """{name under bin/: blob sha} for every blob under bin/ in `rev` (a commit or a tree)."""
    out = {}
    for ent in _git(repo, "ls-tree", "-r", "-z", rev, "--", "bin/").stdout.split("\0"):
        if "\t" not in ent:
            continue
        meta, path = ent.split("\t", 1)
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob" and path.startswith("bin/"):
            out[path[len("bin/"):]] = parts[2]
    return out


def _changed_bin_files(repo, old, new):
    """Every path under bin/ (as a name under bin/) that differs between `old` and `new`."""
    out = _git(repo, "diff-tree", "-r", "-z", "--name-only", old, new, "--", "bin/").stdout
    return sorted(p[len("bin/"):] for p in out.split("\0") if p.startswith("bin/"))


def verify_record(env, arg, onto_rev, pin_rev, tools):
    """Check a --selftests-verified-at record against the pin `pin_rev` (the built commit, or
    the planned tree) built on `onto_rev`, whose changed tools are `tools`. Read-only. A git
    failure is a verdict that falls back to the local selftests, never a refusal."""
    try:
        return _verify_record(env, arg, onto_rev, pin_rev, tools)
    except Refused:
        v = Verdict()
        v.tools = list(tools)
        v.code, v.detail = V_INVALID, "git could not read the pin to compare it"
        return v
    except Exception as e:                   # noqa: BLE001 -- fail to the local selftests, so
        # install still cleans up and writes its bus line (review N2); the type only, no text
        v = Verdict()
        v.tools = list(tools)
        v.code, v.detail = V_INVALID, "the record could not be checked (%s)" % type(e).__name__
        return v


def _verify_record(env, arg, onto_rev, pin_rev, tools):
    v = Verdict()
    v.tools = list(tools)
    repo = env.repo
    v.tree8 = _git(repo, "rev-parse", pin_rev + ":bin", check=False).stdout.strip()[:8]
    path, err = resolve_record(env, arg)
    by_id = err is None and not _is_path_arg(arg)
    if by_id:
        why = runs_dir_problem(env.runs_dir)
        if why:
            err = (V_UNTRUSTED, why)
    rec = None
    if err is None:
        rec, err = read_record(path)
    if err is None:
        for k in ("run_id", "runner", "host"):
            if not isinstance(rec.get(k), str) or not RECORD_ID_RE.match(rec[k]):
                err = (V_INVALID, "%s is missing or not a plain id" % k)
                break
    if err is None and by_id and rec["run_id"] != arg:
        # a record looked up by run id must BE that run (review N1: a rename onto another id)
        err = (V_INVALID, "the record's run_id is not the run id asked for")
    names = None
    if err is None:
        names = _record_names(rec)
        tests = rec.get("selftests", {})
        if names is None:
            err = (V_INVALID, "blobs is not a map of names to blob shas")
        elif not isinstance(tests, dict) or not all(isinstance(x, dict) for x in tests.values()):
            err = (V_INVALID, "selftests is not a map of tools to results")
    if err is not None:
        v.code, v.detail = err
        return v
    v.run_id, v.runner, v.host = rec["run_id"], rec["runner"], rec["host"]
    v.finished_at = rec.get("finished_at") if isinstance(rec.get("finished_at"), str) else ""
    fails = []
    when = _parse_utc(rec.get("finished_at"))
    now = env.now()
    if when is None:
        fails.append((V_INVALID, "finished_at is missing or not a UTC time"))
    elif now - when > RECORD_MAX_AGE:
        fails.append((V_STALE, "finished %d h ago; at most 24 h" % ((now - when) // 3600)))
    elif when - now > RECORD_MAX_SKEW:
        fails.append((V_STALE, "finished_at is in the future"))

    bin_tree = _git(repo, "rev-parse", pin_rev + ":bin", check=False).stdout.strip()
    root_tree = _git(repo, "rev-parse", pin_rev + "^{tree}").stdout.strip()
    pin_blobs = _bin_blobs(repo, pin_rev)
    # THE WHOLE bin/ MAP, never only what the record chose to list (review M1): every file under
    # bin/ in the pin (unchanged libraries and sibling tools included: a changed tool's selftest
    # loads them), every file the picks delete, and every file the record lists. That is the
    # tree match, file by file: a missing name, a differing blob, or a record file the pin does
    # not have, and the record is not used.
    required = (set(pin_blobs) | set(_changed_bin_files(repo, onto_rev, pin_rev)) | set(tools)
                | set(names))
    if bin_tree and rec.get("tree") == bin_tree:
        v.matched_by = "tree"
    elif rec.get("brainstem_tree") == root_tree:
        v.matched_by = "brainstem_tree"
    else:
        v.matched_by = "blobs"
    for name in sorted(required):
        pb, rb = pin_blobs.get(name), names.get(name)
        if v.matched_by != "blobs":
            state = "match"
        elif pb is None:                       # not in the pin (deleted, or only in the record)
            state = "match" if rb is None else "DIFF"
        elif rb is None:
            state = "MISSING"
        else:
            state = "match" if rb == pb else "DIFF"
        v.rows.append((name, state, pb or "", rb or ""))
    for name, state, pb, _rb in v.rows:
        if state == "MISSING":
            fails.append((V_BLOB_MISSING, "%s is required but not in the record's blobs" % name))
            break
        if state == "DIFF":
            fails.append((V_BLOB_MISMATCH, ("%s differs from the record's blob" if pb
                                            else "%s is in the record but not in the pin") % name))
            break
    tests = rec.get("selftests", {})
    for t in v.tools:
        rc = tests.get(t, {}).get("rc")
        rc = rc if isinstance(rc, int) and not isinstance(rc, bool) else None
        v.rcs.append((t, rc))
    for t, rc in v.rcs:
        if rc is None:
            fails.append((V_SELFTEST_MISSING, "%s has no selftest rc in the record" % t))
            break
        if rc != 0:
            fails.append((V_SELFTEST_FAILED, "%s rc %d in the record" % (t, rc)))
            break
    if fails:
        v.code, v.detail = fails[0]
    else:
        v.code, v.detail = None, ""
    return v


def verdict_table(v):
    """The per-file and per-tool rows of a verdict, for `plan`: names and blobs only."""
    rows = []
    if v.run_id:
        rows.append("record    %s (%s %s, finished %s)" % (v.run_id, v.runner, v.host,
                                                          v.finished_at or "?"))
    if v.matched_by in ("tree", "brainstem_tree"):
        rows.append("  content matched by the record's %s: every file is the pin's (bin/ tree %s)"
                    % (v.matched_by, v.tree8))
    for name, state, pb, rb in v.rows:
        if v.matched_by != "blobs":
            continue
        if state == "match":
            rows.append("  match    %-22s blob %s" % (name, (pb or "(absent)")[:12]))
        elif state == "MISSING":
            rows.append("  MISSING  %-22s pin %s, not in the record's blobs" % (name, pb[:12]))
        else:
            rows.append("  DIFF     %-22s pin %s record %s" % (name, (pb or "(absent)")[:12], rb[:12]))
    for t, rc in v.rcs:
        rows.append("  %-8s %s" % ("no rc" if rc is None else "rc %d" % rc, t))
    if v.ok:
        rows.append("verified  install would skip the local selftests: " + v.line())
    else:
        rows.append("NOT VERIFIED  %s: %s; install would run the local selftests" % (v.code, v.detail))
    return rows


# ----- the bus -----------------------------------------------------------------


def _emit(env, state, **fields):
    ev = {"ts": int(env.now()), "session": "", "state": state, "source": SOURCE}
    ev.update(fields)
    if state == EV_INSTALLED:
        ev["msg"] = "%s from %s smoke-%s" % (fields["pin"], fields["from"], fields["smoke"])
    elif state == EV_REVERTED:
        ev["msg"] = "%s to %s %s smoke-%s" % (fields["pin"], fields["to"],
                                              fields["reason"], fields["smoke"])
    else:
        ev["msg"] = "refused %s" % fields["reason"]
    C.append_event(ev)
    return ev


def _bus_lines(offset=0, source=None, state=None):
    """Stream the bus from `offset`, parsing only the lines that can match."""
    needle = None
    if source:
        needle = ('"source": "%s"' % source).encode()
    elif state:
        needle = ('"%s"' % state).encode()
    try:
        f = open(C.events_path(), "rb")
    except OSError:
        return
    with f:
        f.seek(offset)
        for raw in f:
            if needle and needle not in raw:
                continue
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if source and ev.get("source") != source:
                continue
            if state and ev.get("state") != state:
                continue
            yield ev


def _bus_size():
    try:
        return os.path.getsize(C.events_path())
    except OSError:
        return 0


def _smoke(env, expect_build, need_clean):
    """Restart stemd, then: a daemon-start after the restart names
    `expect_build` (after a clean stop, when `need_clean`), and stem-status
    answers. Returns None, or the failure reason."""
    off = _bus_size()
    if not env.restart():
        return R_RESTART
    ds = None
    tries = max(1, int(math.ceil(env.smoke_wait / POLL)))
    for i in range(tries + 1):
        for ev in _bus_lines(off, state=C.DAEMON_START):
            if ev.get("source") == "stemd":
                ds = ev
        if ds is not None:
            break
        if i < tries:
            env.sleep(POLL)
    if ds is None:
        return R_SMOKE_NO_START
    if ds.get("build") != expect_build:
        env.err("stem-pin: daemon-start build %s, expected %s" % (ds.get("build"), expect_build))
        return R_SMOKE_BUILD
    if need_clean and ds.get("after") != C.CLEAN_STOP:
        return R_SMOKE_UNCLEAN
    if not env.status():
        return R_SMOKE_STATUS
    return None


# ----- install -----------------------------------------------------------------


def _stamp(env):
    return time.strftime("%Y%m%d%H%M", time.gmtime(env.now()))


def selftest_regressions(env, new_dir, old_dir, tools):
    """The tools whose --selftest fails on the new pin and did not fail on
    the old one (or that the old one does not have): 0 new failures."""
    bad = []
    for t in tools:
        if env.selftest(os.path.join(new_dir, "bin", t)):
            continue
        old = os.path.join(old_dir, "bin", t)
        if os.path.exists(old) and not env.selftest(old):
            env.err("stem-pin: %s --selftest fails on both pins: not a new failure" % t)
            continue
        bad.append(t)
    return bad


def _relink(link, target):
    tmp = link + ".stem-pin-tmp"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, link)


def _remove_worktree(env, path):
    _git(env.repo, "worktree", "remove", "--force", path, check=False)
    if os.path.lexists(path):
        shutil.rmtree(path, ignore_errors=True)
    _git(env.repo, "worktree", "prune", check=False)


def _lock(env):
    os.makedirs(env.pins_dir, exist_ok=True)
    fd = os.open(os.path.join(env.pins_dir, ".stem-pin.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        FL.lock_ex(fd, block=False)
    except OSError:
        os.close(fd)
        raise Refused(R_LOCKED, "another stem-pin holds %s/.stem-pin.lock" % env.pins_dir)
    return fd


def _unlock(fd):
    if fd is not None:
        FL.unlock(fd)
        os.close(fd)


def install(env, onto, commits, new_links, verified_at=None):
    """`verified_at`: a --selftests-verified-at record (a path or a run id), or None for the
    local selftests exactly as before."""
    fd = None
    try:
        fd = _lock(env)
        return _install(env, onto, commits, new_links, verified_at)
    except Refused as r:
        env.err("stem-pin: REFUSED %s: %s" % (r.reason, r.detail))
        _emit(env, EV_REFUSED, reason=r.reason)
        return EXIT_REFUSED
    finally:
        _unlock(fd)


def _install(env, onto, commits, new_links, verified_at=None):
    p = make_plan(env, onto, commits, new_links)
    if p.reason:
        raise Refused(p.reason, p.detail)
    stamp = _stamp(env)
    clash = [t for t in LINKS if os.path.lexists(os.path.join(env.bin_dir, t + ".bak-" + stamp))]
    if clash:
        raise Refused(R_BACKUP_EXISTS, "backups at %s already exist: %s" % (stamp, ", ".join(clash)))

    # build: cherry-pick -x for real in a scratch worktree, then check it is
    # the tree the plan computed, then give it its name
    build = os.path.join(env.pins_dir, ".stem-pin-build-%d" % os.getpid())
    if os.path.lexists(build):
        _remove_worktree(env, build)
    _git(env.repo, "worktree", "add", "-q", "--detach", build, p.onto)
    try:
        for c in p.commits:
            r = _git(build, "cherry-pick", "-x", c, check=False)
            if r.returncode != 0:
                _git(build, "cherry-pick", "--abort", check=False)
                raise Refused(R_CONFLICT, "%s did not cherry-pick: %s" % (c[:12], r.stderr.strip()[:200]))
        if _git(build, "rev-parse", "HEAD^{tree}").stdout.strip() != p.final_tree:
            raise Refused(R_BUILD_MISMATCH, "the built tree is not the planned tree")
        sha = _git(build, "rev-parse", "HEAD").stdout.strip()
        pin = pin_name(sha)
        target = os.path.join(env.pins_dir, pin)
        if os.path.lexists(target):
            raise Refused(R_TARGET_EXISTS, "%s already exists" % target)
        _git(env.repo, "worktree", "move", build, target)
    except Refused:
        _remove_worktree(env, build)
        raise
    build_id = _file_build(os.path.join(target, "bin", "stemd"))

    # a record proving the changed tools passed elsewhere ON THESE BYTES replaces the local
    # selftests; anything short of that runs them exactly as without the flag
    ver = None
    extra = {}
    if verified_at is not None:
        ver = verify_record(env, verified_at, p.onto, sha, p.changed)
        if ver.ok:
            env.out(ver.line())
            extra = {"selftests": SELFTESTS_VERIFIED, "selftests_run": ver.run_id}
        else:
            env.err(ver.fallback_line())
            extra = {"selftests": SELFTESTS_LOCAL, "selftests_fallback": ver.code}
    if ver is None or not ver.ok:
        bad = selftest_regressions(env, target, p.onto_dir, p.changed)
        if bad:
            _remove_worktree(env, target)
            raise Refused(R_SELFTEST, "new --selftest failures: %s" % ", ".join(bad))

    # back up, then move: each backup is a copy of the live link, so the live
    # link is never absent, and revert is os.replace(bak, link)
    for t in LINKS:
        link = os.path.join(env.bin_dir, t)
        os.symlink(os.readlink(link), link + ".bak-" + stamp)
    for t in LINKS:
        _relink(os.path.join(env.bin_dir, t), os.path.join(target, "bin", t))
    for n in p.new_links:
        os.symlink(os.path.join(target, "bin", n), os.path.join(env.bin_dir, n))
    env.out("stem-pin: links on %s (backups .bak-%s); restarting stemd" % (pin, stamp))

    why = _smoke(env, build_id, need_clean=True)
    smoke = SMOKE_OK if why is None else SMOKE_FAILED
    _emit(env, EV_INSTALLED, pin=pin, build=build_id, commits=p.commits,
          links=list(LINKS), new_links=p.new_links, backup_stamp=stamp, smoke=smoke,
          **dict(extra, **{"from": p.onto_pin}))
    info = {"pin": pin, "from": p.onto_pin, "build": build_id, "plan": p,
            "stamp": stamp, "smoke": why, "verified": ver}
    _record_install(env, info)
    if why is None:
        env.out("stem-pin: installed %s, build %s, smoke ok" % (pin, build_id))
        return EXIT_OK
    env.err("stem-pin: smoke FAILED (%s): reverting to %s" % (why, p.onto_pin))
    rc = _revert(env, stamp, why, pin, p.new_links)
    _record_revert(env, pin, stamp, why, rc)
    return EXIT_REVERTED if rc == EXIT_OK else rc


# ----- revert ------------------------------------------------------------------


def _last_install(stamp=None):
    last = None
    for ev in _bus_lines(source=SOURCE, state=EV_INSTALLED):
        if stamp is None or ev.get("backup_stamp") == stamp:
            last = ev
    return last


def revert(env, stamp=None, reason=R_MANUAL):
    fd = None
    try:
        fd = _lock(env)
        if reason not in MANUAL_REASONS:
            raise Refused(reason, "--reason must be one of %s" % ", ".join(MANUAL_REASONS))
        line = _last_install(stamp)
        if stamp is None:
            if line is None:
                raise Refused("no-install", "no pin-installed line on the bus; give --stamp")
            stamp = line.get("backup_stamp", "")
        have = [t for t in LINKS if os.path.lexists(os.path.join(env.bin_dir, t + ".bak-" + stamp))]
        if not have:
            raise Refused("no-backups", "no <link>.bak-%s in %s: nothing to revert "
                          "(already reverted?)" % (stamp, env.bin_dir))
        pin = (line or {}).get("pin") or pin_of(os.path.realpath(os.path.join(env.bin_dir, "stemd")))
        new_links = (line or {}).get("new_links") or []
        rc = _revert(env, stamp, reason, pin, new_links)
        _record_revert(env, pin, stamp, reason, rc)
        return rc
    except Refused as r:
        # a refused revert changes nothing, so it writes no bus line
        env.err("stem-pin: revert refused: %s" % r.detail)
        return EXIT_REFUSED
    finally:
        _unlock(fd)


def _revert(env, stamp, reason, pin, new_links):
    moved = []
    for t in LINKS:
        bak = os.path.join(env.bin_dir, t + ".bak-" + stamp)
        if os.path.lexists(bak):
            os.replace(bak, os.path.join(env.bin_dir, t))
            moved.append(t)
    for n in new_links:
        link = os.path.join(env.bin_dir, n)
        if os.path.islink(link) and pin and pin_of(os.readlink(link)) == pin:
            os.unlink(link)
    stemd = os.path.realpath(os.path.join(env.bin_dir, "stemd"))
    to = pin_of(stemd) or "unknown"
    why = _smoke(env, _file_build(stemd), need_clean=False)
    _emit(env, EV_REVERTED, pin=pin or "unknown", to=to, reason=reason,
          backup_stamp=stamp, links=moved, smoke=SMOKE_OK if why is None else SMOKE_FAILED)
    if why is None:
        env.out("stem-pin: reverted %s -> %s, smoke ok" % (pin, to))
        return EXIT_OK
    env.err("stem-pin: REVERTED to %s BUT ITS SMOKE FAILED (%s): look at stemd now" % (to, why))
    return EXIT_REVERT_FAILED


# ----- status ------------------------------------------------------------------


def status_text(env):
    rows = []
    for t in LINKS + tuple(sorted(_extra_links(env))):
        link = os.path.join(env.bin_dir, t)
        if not os.path.lexists(link):
            rows.append("  %-16s (missing)" % t)
            continue
        real = os.path.realpath(link)
        rows.append("  %-16s %s" % (t, pin_of(real) or real))
    tail = list(_bus_lines(source=SOURCE))[-5:]
    rows.append("last stem-pin lines:" if tail else "no stem-pin line on the bus yet")
    for ev in tail:
        rows.append("  %s %s %s" % (time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ev.get("ts", 0))),
                                    ev.get("state"), ev.get("msg", "")))
    return "links in %s:\n%s" % (env.bin_dir, "\n".join(rows))


def _extra_links(env):
    """Links outside the nine that an install added (new_links)."""
    out = set()
    for ev in _bus_lines(source=SOURCE, state=EV_INSTALLED):
        out.update(ev.get("new_links") or [])
    return out - set(LINKS)


# ----- the record (a real run only) --------------------------------------------


def _record_path(env, pin):
    return os.path.join(env.records_dir, "INSTALLED-%s.md" % pin)


def _write(env, path, text, append):
    if not env.write_record:
        return
    if not os.path.isdir(env.records_dir):
        env.err("stem-pin: %s does not exist; no record written" % env.records_dir)
        return
    with open(path, "a" if append else "w", encoding="utf-8", newline="") as f:
        f.write(text)
    env.out("stem-pin: record %s" % path)


def _record_install(env, info):
    p = info["plan"]
    utc = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(env.now()))
    lines = ["# INSTALLED: pin %s (brainstem, %s, by stem-pin)" % (info["pin"], utc), "",
             "- **Pin:** %s = live pin %s + cherry-picks (-x) of %d commit(s). All applied clean; "
             "patch-ids equal the reviewed commits %d/%d."
             % (info["pin"], info["from"], len(p.commits), len(p.steps), len(p.commits))]
    for s in p.steps:
        lines.append("  - %s %s (patch-id %s)" % (s.commit[:12], s.subject, s.patch_id[:12]))
    ver = info.get("verified")
    if ver is not None and ver.ok:
        lines.append("- **Selftests:** %s. Content-matched by the record's %s%s; rc 0 in the "
                     "record for: %s." % (ver.line(), ver.matched_by,
                                          " on all %d bin/ files" % len(ver.rows)
                                          if ver.matched_by == "blobs" and ver.rows else "",
                                          ", ".join(ver.tools) or "none: no tool changed"))
    else:
        lines.append("- **Selftests (scratch state, 0 new failures):** %s"
                     % (", ".join(p.changed) or "none: no tool changed"))
        if ver is not None:
            lines.append("  - the --selftests-verified-at record was not used (%s: %s)"
                         % (ver.code, ver.detail))
    lines += ["", "## Links moved (backups: <link>.bak-%s)" % info["stamp"],
              "%s: %s -> %s." % (", ".join(LINKS), info["from"], info["pin"])]
    if p.new_links:
        lines.append("New link(s), named on the command line, no backup: %s." % ", ".join(p.new_links))
    lines += ["", "## Verify"]
    if info["smoke"] is None:
        lines.append("- `systemctl --user restart stemd`; daemon-start build %s = sha256[:12] of "
                     "%s/bin/stemd, after a clean stop; `stem-status --no-probe` answers."
                     % (info["build"], info["pin"]))
    else:
        lines.append("- SMOKE FAILED (%s). stem-pin reverted the links to %s by itself; see "
                     "the Reverted section." % (info["smoke"], info["from"]))
    lines += ["", "## Rollback", "`stem-pin revert --stamp %s`, or by hand:" % info["stamp"],
              "1. For each moved link: `mv ~/.local/bin/<t>.bak-%s ~/.local/bin/<t>`." % info["stamp"],
              "2. `XDG_RUNTIME_DIR=/run/user/%s systemctl --user restart stemd`."
              % (getattr(os, "getuid", lambda: "<uid>")()), ""]
    _write(env, _record_path(env, info["pin"]), "\n".join(lines), append=False)


def _record_revert(env, pin, stamp, reason, rc):
    utc = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(env.now()))
    text = ("\n## Reverted %s (stem-pin, reason %s)\nLinks moved back from .bak-%s; "
            "smoke of the reverted state: %s.\n"
            % (utc, reason, stamp, "ok" if rc == EXIT_OK else "FAILED"))
    _write(env, _record_path(env, pin), text, append=True)
