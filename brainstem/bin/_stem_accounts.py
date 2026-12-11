"""Multi-account allocation and moves (multi-account S4).

The operator, relayed by operator-b and confirmed by their yes to the reviewer (2026-11-09): balance
roughly 2:1 between their Ultra and Max accounts, detect when one runs out and
switch sessions over to keep going, and switch some back when usage resets.

ALLOCATION, NOT USAGE. There is no usage signal without credentials, and none
is added: a pane says only "out" (stemd's `limited` class, S1) and "back at
<time>". So the balance is by SESSION COUNT, weighted by the configured tier
weights, and an account is either available or limited.

THIS MODULE DECIDES; IT DOES NOT ACT. plan() is a pure function of the fleet,
the config, the remembered state and the clock, and returns at most ONE move
plus the holds and notices that go with it. execute() carries out one move
through functions it is handed (stop, relaunch, alive), so every path is
tested with fakes and nothing here can reach a live lane on its own.

The rules, each traceable to a ruling:
  - An unrecorded session is `unknown` and is left out of the count (G1).
  - Only sessions named in the config's `movable` list are ever moved. It is
    empty by default, so a fresh install moves nothing (the loop brief: no
    live lane moves until restore.sh --account ships, throwaways only).
  - A move needs the pane idle and nothing deferred or typing in stemd for it.
  - One move at a time.
  - Both accounts limited: hold every limited session and say so ONCE per
    episode, with the reset times. No churn between two empty accounts.
  - Reset: an account comes back when its stated reset time has passed and no
    session on it still reads `limited`. With no stated time, it does not come
    back by itself; that is said once, never guessed (F2).
  - Switch-back moves only idle (`prompt-idle`) sessions, and only when the
    move strictly improves the balance, so it cannot oscillate.
  - The old claude process must be gone before the relaunch starts (F3). If
    it does not exit, the move is held with that reason.
  - A blocked relaunch (the permission classifier, auto mode) is a held move
    with its reason, surfaced once and never retried (the Conductor's input 2).
  - Never a /usage reset or any credit (F1). Nothing here types anything.
"""
import errno
import json
import os
import re
import time

UNKNOWN = "unknown"
LIMITED = "limited"
IDLE = "prompt-idle"


# ----- config ----------------------------------------------------------------

def config_path(home):
    return os.path.join(home, "accounts.json")


def state_path(home):
    return os.path.join(home, "accounts-state.json")


class Movable(frozenset):
    """The sessions a move may touch: the names listed, or every session when
    the list holds "*", less never_move, which always wins."""

    def __new__(cls, names=(), never=()):
        self = super().__new__(cls, names)
        self.never = frozenset(never)
        return self

    def __contains__(self, name):
        if name in self.never:
            return False
        return frozenset.__contains__(self, "*") or frozenset.__contains__(self, name)


def load_config(home):
    """(config, problem). config is {"weights": {name: int}, "movable": set};
    problem is a sentence when the config is absent or unusable, in which case
    nothing is planned at all."""
    try:
        with open(config_path(home), encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None, "no accounts.json: which account is which tier is not stated yet"
    except (OSError, ValueError) as e:
        return None, "accounts.json unreadable: %s" % e
    return parse_config(raw)


def parse_config(raw):
    accts = (raw or {}).get("accounts")
    if not isinstance(accts, dict) or len(accts) < 2:
        return None, "accounts.json names fewer than two accounts"
    weights = {}
    for name, spec in accts.items():
        w = (spec or {}).get("weight") if isinstance(spec, dict) else None
        if not isinstance(name, str) or name == UNKNOWN or not name:
            return None, "accounts.json has a bad account name: %r" % (name,)
        if not isinstance(w, int) or isinstance(w, bool) or w < 1:
            return None, "account %s needs a positive integer weight" % name
        weights[name] = w
    movable = raw.get("movable") or []
    if not isinstance(movable, list) or not all(isinstance(m, str) for m in movable):
        return None, "accounts.json movable must be a list of session names"
    never = raw.get("never_move") or []
    if not isinstance(never, list) or not all(isinstance(m, str) for m in never):
        return None, "accounts.json never_move must be a list of session names"
    if "*" in movable and "conductor" not in never:
        # "*" is every lane; the Conductor is never moved by a wildcard
        return None, "accounts.json movable \"*\" needs never_move to name conductor"
    dirs = {}
    for name, spec in accts.items():
        d = spec.get("config_dir")
        if d is None:
            continue
        if not isinstance(d, str) or not d.strip():
            return None, "account %s: config_dir must be a path" % name
        p = norm_dir(d)
        if not os.path.isabs(p):
            return None, "account %s: config_dir must be absolute (or ~/...)" % name
        if p == norm_dir(DEFAULT_ROOT):
            return None, ("account %s: config_dir is the default folder; leave "
                          "config_dir out for the default login" % name)
        if p in dirs.values():
            return None, "account %s: config_dir is shared with another account" % name
        dirs[name] = p
    # THE DEFAULT LOGIN is the one account launched with no folder: the
    # "default" key when given (it must not name a folder account), else the
    # only account without a config_dir. Two folderless accounts and no key
    # leave it None, and stem-open --account refuses both rather than land
    # either on ~/.claude (critic L4 #1).
    bare = [n for n in weights if n not in dirs]
    dflt = raw.get("default")
    if dflt is not None and (dflt not in weights or dflt in dirs):
        return None, ("accounts.json default %r must name an account with no "
                      "config_dir" % (dflt,))
    if dflt is None and len(bare) == 1:
        dflt = bare[0]
    near = dict(NEAR_DEFAULT)
    rn = raw.get("near")
    if rn is not None:
        # "five_hour" or "five_hour_pct" (the spelling the fleet's accounts.json
        # uses); both at once is ambiguous and refused
        if isinstance(rn, dict):
            rn = {(k[:-4] if isinstance(k, str) and k.endswith("_pct") else k): v
                  for k, v in raw["near"].items()}
        if not isinstance(rn, dict) or len(rn) != len(raw["near"]) \
                or not set(rn) <= set(NEAR_DEFAULT):
            return None, "accounts.json near must map five_hour/seven_day to a percent"
        for w, v in rn.items():
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 1 <= v <= 100:
                return None, "accounts.json near.%s must be a percent, 1-100" % w
            near[w] = float(v)
    relaunch = raw.get("relaunch", RELAUNCH_DEFAULT)
    if not isinstance(relaunch, str) or not os.path.isabs(os.path.expanduser(relaunch)):
        return None, "accounts.json relaunch must be an absolute path to restore.sh"
    ts = raw.get("trust_sync", False)
    if not isinstance(ts, bool):
        return None, "accounts.json trust_sync must be true or false"
    mml = raw.get("move_menu_lanes", False)
    if not isinstance(mml, bool):
        return None, "accounts.json move_menu_lanes must be true or false"
    return {"weights": weights, "movable": Movable(movable, never), "dirs": dirs,
            "default": dflt, "near": near,
            "relaunch": os.path.expanduser(relaunch),
            # run's per-pass trust sync: OFF until review N1 (a B claude's
            # sessions/<pid>.json observed) is closed; prepare/sync-trust
            # are by hand and unaffected
            "trust_sync": ts,
            # a lane at the limit menu hides the footer that shows background
            # agents; moving it anyway is an owner's call (third critic)
            "move_menu_lanes": mml}, None


def load_state(home):
    try:
        with open(state_path(home), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("limited", {})   # account -> {"since": ts, "until": ts|None}
    st.setdefault("held", {})      # session -> reason (blocked or did-not-exit)
    st.setdefault("said", [])      # notice keys already given, once each
    st.setdefault("back_at", {})   # account -> when it last came back
    st.setdefault("near", {})      # account -> until: near its limit (U3)
    st.setdefault("rescued", {})   # session -> when it was last rescued (rule 0)
    return st


def save_state(home, st):
    tmp = state_path(home) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in st.items() if not k.startswith("_")}, f, sort_keys=True)
    os.replace(tmp, state_path(home))


# ----- config folders (review C1-C4, the review's RC1-RC3) -----------------------
#
# A setup token cannot open Remote Control, so an account other than the
# default login runs from its OWN Claude config folder (CLAUDE_CONFIG_DIR),
# logged in once there by the operator. accounts.json names it per account:
#   {"accounts": {"max": {"weight": 1, "config_dir": "~/.claude-b"}, ...}}
# An account with no config_dir is the default login (~/.claude).
#
# NOTHING HERE OPENS A FILE IN A CONFIG FOLDER. check_dir() and prepare_dir()
# lstat and symlink; a credentials file is looked at for its type, owner and
# mode only, never read, never copied (RC4), never created.

DEFAULT_ROOT = "~/.claude"
# review S2/U3: restore.sh --relaunch NAME --account X does a move.
RELAUNCH_DEFAULT = "~/.fabric/tools/reboot-restore/restore.sh"
# C1: shared by symlink into the default folder, so a lane on another account
# keeps the stem hooks (settings.json) and its transcripts stay where
# _stem.CLAUDE_PROJECTS, stem-recall and the transcript check read (RC2).
SHARED = ("projects", "settings.json", "plugins", "skills", "CLAUDE.md")
# C2: account-scoped, never a link. A prefix match covers the *.json siblings.
NEVER_SHARED = (".credentials.json", ".claude.json", "policy-limits",
                "remote-settings", "sessions", "state", "daemon",
                "session-env", "history.jsonl")
CREDS = ".credentials.json"
TOKEN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"
DIR_VAR = "CLAUDE_CONFIG_DIR"


def norm_dir(path):
    return os.path.normpath(os.path.expanduser(os.path.expandvars(path)))


def account_for_dir(dirs, path):
    """The account whose config_dir is PATH, else None. Compared on the
    normalised path and, where both exist, on the real path."""
    p = norm_dir(path)
    for name, d in dirs.items():
        if d == p or (os.path.exists(d) and os.path.exists(p)
                      and os.path.realpath(d) == os.path.realpath(p)):
            return name
    return None


SHELL_OPS = (";", "&", "|", "$(", "`", "\n", "<(", ">(")


def is_simple(cc_cmd):
    """True when cc_cmd holds none of the shell operators that make it more
    than one command. Only a simple command can take a launch prefix: on
    "cd x && claude", `env -u ...` would try to run `cd` (review L4 N4)."""
    return not any(op in (cc_cmd or "") for op in SHELL_OPS)


def launch_account(cc_cmd, dirs, default_name):
    """The account a launch command runs on, read from the command alone, or
    None when it cannot be known (RC3: the folder decides, not the token).

    The command must be ONE simple command: leading VAR=value words, then
    optionally `env` with its options (-u VAR, --unset=VAR, -i) followed by
    its own VAR=value words, then a program named claude. Anything else is
    None: shell operators (; & | $( backticks, newlines), a program other
    than claude, an env option this does not model, or env meeting an option
    after an assignment (it would run a program called "-u"). Over that one
    command, in order:
      - CLAUDE_CODE_OAUTH_TOKEN left set -> None (the token outranks a login);
      - CLAUDE_CONFIG_DIR left set       -> that folder's account, or None;
      - neither                          -> default_name.
    CLAUDE_CONFIG_DIR naming the default folder itself is None, not the
    default login, on purpose (review N1): no account maps it, and G1 leaves an
    unknown lane out of the count rather than guess."""
    import shlex
    cmd = cc_cmd or ""
    if not is_simple(cmd):
        return None
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None
    isvar = lambda w: "=" in w and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)  # noqa: E731
    env, i = {}, 0
    while i < len(words) and isvar(words[i]):
        k, v = words[i].split("=", 1)
        env[k] = v
        i += 1
    while i < len(words) and words[i] == "env":
        i += 1
        while i < len(words) and words[i].startswith("-"):
            w = words[i]
            if w in ("-u", "--unset") and i + 1 < len(words):
                env.pop(words[i + 1], None)
                i += 2
            elif w.startswith("--unset="):
                env.pop(w.split("=", 1)[1], None)
                i += 1
            elif w in ("-i", "--ignore-environment"):
                env.clear()
                i += 1
            elif w == "--":
                i += 1
                break
            else:
                return None
        while i < len(words) and isvar(words[i]):
            k, v = words[i].split("=", 1)
            env[k] = v
            i += 1
    if i >= len(words) or os.path.basename(words[i]) != "claude":
        return None
    if TOKEN_VAR in env:
        return None
    if DIR_VAR in env:
        # only an absolute folder as written: the shell may hand claude a
        # literal "~/..." or "$HOME/..." (quoted, or zsh without
        # magic_equal_subst), and what claude does with that is unmeasured
        # a $ is expanded by the lane's shell, not by this reader (review N2)
        if not os.path.isabs(env[DIR_VAR]) or "$" in env[DIR_VAR]:
            return None
        return account_for_dir(dirs, env[DIR_VAR])
    return default_name


def launch_prefix(dirs, name):
    """The words a launch on NAME starts with (RC1/C3): the token variable is
    always unset, so it can never outrank the folder's login; a folder account
    sets CLAUDE_CONFIG_DIR, the default login unsets it."""
    import shlex
    d = dirs.get(name)
    if d:
        return "env -u %s %s=%s" % (TOKEN_VAR, DIR_VAR, shlex.quote(d))
    return "env -u %s -u %s" % (TOKEN_VAR, DIR_VAR)


def _shared_name(entry):
    return any(entry == n or entry.startswith(n) for n in NEVER_SHARED)


def check_dir(path, root=DEFAULT_ROOT, uid=None):
    """None when PATH is fit to launch from, else the first problem (C4):
    a real directory owned by UID, mode 0700, a regular 0600 credentials file
    owned by UID (stat only, never read), every C1 entry a link into ROOT
    where ROOT has it, and no C2 entry a link."""
    import stat as S
    import _stem_winacl as WACL
    # WINDOWS (finding 9): no uid and no mode bits, so "owned by me, 0700 / 0600" is the owner and
    # ACL by SID (_stem_winacl.private_problem: nobody else may even read). An explicit `uid`
    # (the selftests) keeps the POSIX test.
    nt = os.name == "nt" and uid is None
    uid = WACL.uid() if uid is None else uid
    p, r = norm_dir(path), norm_dir(root)
    try:
        st = os.lstat(p)
    except OSError:
        return "%s does not exist" % p
    if not S.S_ISDIR(st.st_mode):
        return "%s is not a real directory" % p
    if nt:
        why = WACL.private_problem(st, p, nt=True)
        if why:
            return "%s is not private (%s)" % (p, why)
    elif st.st_uid != uid:
        return "%s is not owned by uid %d" % (p, uid)
    elif S.S_IMODE(st.st_mode) != 0o700:
        return "%s is mode %o, not 700" % (p, S.S_IMODE(st.st_mode))
    try:
        cs = os.lstat(os.path.join(p, CREDS))
    except OSError:
        return "%s has no login yet (the operator: /login in that folder)" % p
    if nt:
        if not S.S_ISREG(cs.st_mode) or WACL.private_problem(cs, os.path.join(p, CREDS), nt=True):
            return "%s/%s is not a regular private file of this user" % (p, CREDS)
    elif not S.S_ISREG(cs.st_mode) or cs.st_uid != uid or S.S_IMODE(cs.st_mode) != 0o600:
        return "%s/%s is not a regular 0600 file owned by uid %d" % (p, CREDS, uid)
    if cs.st_nlink != 1:
        return ("%s/%s has %d hard links; a login is per folder and must not be "
                "shared (RC4)" % (p, CREDS, cs.st_nlink))
    for n in SHARED:
        if not os.path.lexists(os.path.join(r, n)):
            continue
        q = os.path.join(p, n)
        if not os.path.islink(q) or norm_dir(os.readlink(q)) != os.path.join(r, n):
            return "%s is not a link to %s (a lane would lose it)" % (q, os.path.join(r, n))
    for n in os.listdir(p):
        if _shared_name(n) and os.path.islink(os.path.join(p, n)):
            return "%s/%s is a link; it is per account and must not be shared" % (p, n)
    return None


def prepare_dir(path, root=DEFAULT_ROOT, uid=None, dry_run=False):
    """(actions, problem). Make PATH a config folder for a second login:
    create it 0700 if absent and link each C1 entry ROOT has. Idempotent. It
    refuses, changing nothing more, when something is in the way: never
    overwrites, never touches a credentials file, never links a C2 entry."""
    import stat as S
    import _stem_winacl as WACL
    nt = os.name == "nt" and uid is None           # finding 9: see check_dir
    uid = WACL.uid() if uid is None else uid
    p, r = norm_dir(path), norm_dir(root)
    if p == r:
        return [], "%s is the default folder" % p
    acts = []
    # The C1 links this call must make, and anything in their way, BEFORE anything is changed: a
    # conflict or a missing symlink right refuses with nothing created (never a partial setup).
    todo = []
    for n in SHARED:
        src, q = os.path.join(r, n), os.path.join(p, n)
        if not os.path.lexists(src):
            continue
        if os.path.islink(q) and norm_dir(os.readlink(q)) == src:
            continue
        if os.path.lexists(q):
            return acts, "%s exists and is not a link to %s; left alone" % (q, src)
        todo.append((src, q))
    if todo and not dry_run:
        why = symlink_problem()
        if why:
            return acts, why
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        st = None
    if st is None:
        acts.append("mkdir -m 700 %s" % p)
        if not dry_run:
            try:
                os.mkdir(p, 0o700)
                os.chmod(p, 0o700)
            except OSError as e:
                return acts, "cannot create %s: %s" % (p, e.strerror or e)
            if nt and not WACL.restrict(p):            # 0700's twin: owner, SYSTEM, Administrators
                return acts, "cannot make %s private (icacls/PowerShell failed)" % p
    elif not S.S_ISDIR(st.st_mode):
        return acts, "%s exists and is not a real directory" % p
    elif nt:
        why = WACL.private_problem(st, p, nt=True)
        if why == "not owned by this user" or (why and why.startswith("the ACL is unreadable")):
            return acts, "%s is not private (%s)" % (p, why)
        if why:
            acts.append("restrict the ACL of %s to its owner" % p)
            if not dry_run and not WACL.restrict(p):
                return acts, "cannot make %s private (icacls/PowerShell failed)" % p
    elif st.st_uid != uid:
        return acts, "%s is not owned by uid %d" % (p, uid)
    elif S.S_IMODE(st.st_mode) != 0o700:
        acts.append("chmod 700 %s" % p)
        if not dry_run:
            os.chmod(p, 0o700)
    made = []
    for src, q in todo:
        acts.append("ln -s %s %s" % (src, q))
        if dry_run:
            continue
        try:
            # a directory link must say so on Windows, or it is a FILE link to a directory (broken)
            (_SYMLINK or os.symlink)(src, q, target_is_directory=os.path.isdir(src))
        except OSError as e:
            for done in made:                          # all or nothing: undo this call's links
                try:
                    os.unlink(done)
                except OSError:
                    try:
                        os.rmdir(done)                 # a directory link on Windows
                    except OSError:
                        pass
            return acts, "cannot link %s (%s); no link was kept" % (q, e.strerror or type(e).__name__)
        made.append(q)
    return acts, None


#: Test seam for prepare_dir's os.symlink (and symlink_problem's probe).
_SYMLINK = None
#: WinError 1314, ERROR_PRIVILEGE_NOT_HELD: os.symlink without SeCreateSymbolicLinkPrivilege.
WINERROR_PRIVILEGE_NOT_HELD = 1314


def symlink_problem():
    """None when this process can make a symbolic link, else why not (the folder account cannot
    be set up). Measured by making one in a fresh temp folder and removing it.

    THE C1 ENTRIES MUST BE SYMBOLIC LINKS, so there is no fallback. On Windows a link needs the
    SeCreateSymbolicLink privilege (Developer Mode, or an elevated shell); without it os.symlink
    raises WinError 1314. A directory junction needs no privilege, but settings.json and CLAUDE.md
    are FILES, which a junction cannot link; a hard link or a copy of settings.json is broken by
    the first atomic rewrite (the copy keeps stale stem hooks, silently), and transcripts must stay
    in the ONE projects folder the readers use (RC2). So the setup is refused, by name, before
    anything is created."""
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="stem-accounts-symlink-probe-")
    try:
        target = os.path.join(d, "target")
        open(target, "w").close()
        try:
            (_SYMLINK or os.symlink)(target, os.path.join(d, "link"))
        except (OSError, NotImplementedError, AttributeError) as e:
            if getattr(e, "winerror", None) == WINERROR_PRIVILEGE_NOT_HELD or os.name == "nt":
                return ("cannot create symbolic links here (%s): on Windows a folder account needs "
                        "Developer Mode turned on (Settings > System > For developers), or an elevated "
                        "shell; nothing was created" % (getattr(e, "strerror", None) or type(e).__name__))
            return "cannot create symbolic links here (%s); nothing was created" % (
                getattr(e, "strerror", None) or type(e).__name__)
        return None
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ----- trust and onboarding into a folder account (review 2026-11-10) ---------
#
# A lane moved into a new config folder stops at the folder-trust dialog and
# the first-run screens, which agents never answer. A reviewer mirrored the operator's
# existing grants by hand during the S3 proof; this keeps them in step.
#
# THE OPERATOR'S RULING (ask 20261110-2355e2, on the Wire): "Allow: copy trust +
# first-run flags only, never print, never other keys". So: ONLY the
# allowlisted keys below (trust: only ever set True), NOTHING printed but
# counts, and the target's own keys (its login identity) are left alone. A
# grant is never removed and never invented: only a folder the source already
# trusts is trusted in the target. The files are opened O_NOFOLLOW and must be
# regular, ours and singly linked; the target is written only while no claude
# runs from its folder (its sessions/<pid>.json names a live claude), because
# a running claude rewrites the file and the last writer wins.

# the review's exact list (2026-11-10): hasCompletedOnboarding alone still showed
# the theme screen until lastOnboardingVersion came too, so the whole list.
# Copied when present in the source and different; scalars only. Identity,
# account and cache keys (oauthAccount, userID, *Cache*, cachedGrowthBook*,
# clientDataCacheSlots, ...) are never on it and never copied.
# review N2 ruling (2026-11-10): the onboarding pair only. The notice flags
# (remoteDialogSeen, hasSeenAutoModeOutsideReadPrompt, hasSeenAutoDefaultNotice,
# hasSeenTasksHint) are not first-run screens, and lastReleaseNotesSeen comes
# back only if it is observed to block an unattended start.
TRUST_TOP_KEYS = ("hasCompletedOnboarding", "lastOnboardingVersion")
TRUST_PROJECT_FLAGS = ("hasTrustDialogAccepted",)


def sync_trust(src, dst):
    """(new_dst, added): dst with each allowlisted top-level scalar copied
    from src when present and different, each project's trust flag set True
    where src has it True, and nothing else changed. added counts changes.
    Pure: the file rules (no claude running there, no links) are
    sync_trust_files'."""
    if not isinstance(src, dict):
        return dst, 0
    out = dict(dst) if isinstance(dst, dict) else {}
    added = 0
    for k in TRUST_TOP_KEYS:
        v = src.get(k)
        # a boolean is only ever raised to True: a False in the source never
        # takes back a screen the target already got past
        if v is False or not isinstance(v, (bool, int, str)):
            continue
        if out.get(k) != v:
            out[k] = v
            added += 1
    sp = src.get("projects")
    if isinstance(sp, dict):
        dp = dict(out.get("projects")) if isinstance(out.get("projects"), dict) else {}
        for path, rec in sp.items():
            if not isinstance(path, str) or not os.path.isabs(path) or not isinstance(rec, dict):
                continue
            cur = dict(dp.get(path)) if isinstance(dp.get(path), dict) else {}
            for k in TRUST_PROJECT_FLAGS:
                if rec.get(k) is True and cur.get(k) is not True:
                    cur[k] = True
                    added += 1
            if cur:
                dp[path] = cur
        if dp or "projects" in out:
            out["projects"] = dp
    return out, added


def default_state_file():
    """The default login's .claude.json: $HOME/.claude.json (Claude Code keeps
    it beside, not inside, ~/.claude when CLAUDE_CONFIG_DIR is unset)."""
    return os.path.join(os.path.expanduser("~"), ".claude.json")


def live_claude_pids():
    """Every live process whose comm is claude or the native binary's
    version. /proc/<pid>/comm only: no cmdline, no environ."""
    out = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for n in names:
        if n.isdigit():
            c = _comm(int(n))
            if c and (c == "claude" or c[:1].isdigit()):
                out.append(int(n))
    return out


def dir_in_use(dst_dir, comm=None, pids=None, default=None):
    """True when a claude may run from DST_DIR.

    N1 OBSERVED FALSE (review, 2026-11-10): a claude running from a folder
    account does NOT write sessions/<pid>.json there (~/.claude-b/sessions
    stayed empty through a day of account-b lanes). So a folder account is in
    use when ANY live claude has no record in the default folder's sessions/
    (every default-folder claude sampled had one): an unattributable claude
    might be running from DST_DIR. Names only, no environ, no record opened.
    A record of a live claude in DST_DIR's own sessions/ counts too, and an
    unreadable sessions/ is in use. Errs toward a skipped sync, never a
    clobbered file."""
    comm = comm or (lambda pid: _comm(pid))
    dflt = norm_dir(default or DEFAULT_ROOT)
    if norm_dir(dst_dir) != dflt:
        live = live_claude_pids() if pids is None else pids
        for p in live:
            if not os.path.lexists(os.path.join(dflt, "sessions", "%d.json" % p)):
                return True
    sd = os.path.join(norm_dir(dst_dir), "sessions")
    try:
        names = os.listdir(sd)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    for n in names:
        m = re.fullmatch(r"([0-9]{1,9})\.json", n)
        if not m:
            continue
        c = comm(int(m.group(1)))
        if c and (c == "claude" or c[:1].isdigit()):
            return True
    return False


def _comm(pid):
    try:
        with open("/proc/%d/comm" % pid) as f:
            return f.read().strip()
    except OSError:
        return None


#: Test seam: _stem_winacl's PowerShell runner for _read_state's Windows owner check.
_ACL_RUNNER = None


def _read_state(path):
    """(obj, problem). PATH opened O_NOFOLLOW; it must be a regular file we
    own with one link, else nothing is read. The content never reaches a
    message: problems name the error class only."""
    import stat as S
    try:
        if os.name == "nt" and os.path.islink(path):   # no O_NOFOLLOW there (finding 9)
            return None, "unopenable (a link)"
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None, "missing"
    except OSError as e:
        return None, "unopenable (%s)" % ("a link" if e.errno == errno.ELOOP else type(e).__name__)
    with os.fdopen(fd, encoding="utf-8") as f:
        st = os.fstat(f.fileno())
        import _stem_winacl as WACL
        if not S.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None, "not a plain file of ours"
        if os.name == "nt":                            # the owner by ACL, not st_uid (finding 9)
            # FAIL CLOSED (review on 52cba46): anything but "ours" refuses, an unreadable ACL
            # included. STRICT owner-only (private_problem), by the owner-only ruling of
            # 2026-12-01: this is Claude Code's whole .claude.json, and although only the
            # onboarding and trust flags are used here, that file can hold secret values
            # (primaryApiKey under API-key login, user-scope mcpServers env and headers), so no
            # principal but me / SYSTEM / Administrators may hold any right on it.
            if WACL.private_problem(st, path, nt=True, runner=_ACL_RUNNER):
                return None, "not a plain file of ours"
        elif st.st_uid != WACL.uid():
            return None, "not a plain file of ours"
        try:
            return json.load(f), None
        except ValueError:
            return None, "not JSON"


def sync_trust_files(src_path, dst_dir, dry_run=False, in_use=dir_in_use):
    """(added, problem). Reads src_path and dst_dir/.claude.json, writes the
    target atomically at 0600 only when something is added, and only while
    no claude runs from dst_dir (checked before reading and again before the
    swap). The target must already exist (made by the login): this never
    creates one, so it cannot get ahead of the login."""
    d = norm_dir(dst_dir)
    dst = os.path.join(d, ".claude.json")
    if in_use(d):
        return 0, "a claude is running from it"
    dst_obj, why = _read_state(dst)
    if why == "missing":
        return 0, "no .claude.json there yet (log in there first)"
    if why:
        return 0, "target %s" % why
    src_obj, why = _read_state(src_path)
    if why:
        return 0, "source %s" % why
    new, added = sync_trust(src_obj, dst_obj)
    if not added or dry_run:
        return added, None
    tmp = "%s.%d.tmp" % (dst, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(new, f, indent=2)
        if in_use(d):
            os.unlink(tmp)
            return 0, "a claude started from it"
        os.replace(tmp, dst)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return 0, "write failed (%s)" % type(e).__name__
    return added, None


def trusted(state, cwd):
    """True when STATE (a .claude.json object) has the first-run done and
    trusts CWD itself. EXACT folder only (review N3): that Claude Code also
    honours a trusted parent is unobserved until account-b resets, so a lane in
    a child of a trusted folder is skipped, not moved onto a trust prompt."""
    # Review: without lastOnboardingVersion the theme screen still shows
    if not isinstance(state, dict) or state.get("hasCompletedOnboarding") is not True \
            or not state.get("lastOnboardingVersion"):
        return False
    pj = state.get("projects")
    if not isinstance(pj, dict) or not isinstance(cwd, str) or not os.path.isabs(cwd):
        return False
    rec = pj.get(os.path.normpath(cwd))
    return isinstance(rec, dict) and rec.get("hasTrustDialogAccepted") is True


def trust_problem(dst_dir, cwd):
    """None when a lane in CWD can start from DST_DIR without the trust or
    first-run screens; else why not (no path, no content)."""
    obj, why = _read_state(os.path.join(norm_dir(dst_dir), ".claude.json"))
    if why:
        return "target account's state file %s" % why
    if not trusted(obj, cwd):
        return "target account has not trusted this folder yet"
    return None


# ----- usage per account (U2) ------------------------------------------------
#
# stem-usage-capture leaves one sample per tmux pane: {ts, pane, pid,
# session_id, rate_limits}. A sample speaks for an account only while its pid
# is the claude the pane's account stamp names (G2), so it cannot outlive that
# process or be credited to the account a later relaunch in the pane is on.

USAGE_WINDOWS = ("five_hour", "seven_day")
# An account at or past either line is NEAR its limit (U3): never a
# destination, and its idle movable sessions move off before the hard stop.
# The weekly line sits higher because a 7-day window is slow to move and
# closing in on it early would idle an account for days.
# The review's ruling as owner (2026-11-10): 85 / 95, a margin because a move
# waits for prompt-idle.
NEAR_DEFAULT = {"five_hour": 85.0, "seven_day": 95.0}


def near_accounts(use, near=None):
    """{account: until} for each account at or past a near line, where until
    is the latest resets_at among the windows past their line (the account
    has headroom again only when all of them have reset)."""
    near = near or NEAR_DEFAULT
    out = {}
    for a, ws in (use or {}).items():
        past = [v["resets_at"] for w, v in ws.items()
                if w in near and v.get("used", 0) >= near[w]]
        if past:
            out[a] = max(past)
    return out


# a usage window ends within days; a reset time further out than this is junk
MAX_WINDOW_AHEAD = 400 * 86400
_PANE_ID_RE = re.compile(r"^%[0-9]{1,6}$")


def _in(v, lo, hi):
    """v is a real, finite number in [lo, hi] (bools, NaN, infinities and
    ints too big for a float are not)."""
    if _num(v) is None:
        return False
    try:
        f = float(v)
    except OverflowError:
        return False
    return lo <= f <= hi


def _sample_ok(smp, now):
    """The fields a usage sample must have, typed, before anything reads it.
    stem-usage-capture writes exactly these; anything else is not trusted."""
    return isinstance(smp, dict) and isinstance(smp.get("pane"), str) \
        and bool(_PANE_ID_RE.match(smp["pane"])) \
        and isinstance(smp.get("pid"), int) and not isinstance(smp.get("pid"), bool) \
        and smp["pid"] > 1 and _in(smp.get("ts"), 0, now + 86400)


def account_usage(samples, stamps, now):
    """{account: {window: {"used": pct, "resets_at": t, "pane": p, "ts": ts}}}.

    samples: the per-pane records. stamps: {pane_id: (account, pid)} for panes
    whose stamp is valid now. Per account and window, the NEWEST matching
    sample wins (usage only rises inside a window, and a newer sample has seen
    more of it); a window whose resets_at has passed is dropped, since that
    window is over and its number no longer applies."""
    out = {}
    for smp in samples:
        if not _sample_ok(smp, now):
            continue
        st = stamps.get(smp.get("pane"))
        if not st or smp.get("pid") != st[1]:
            continue
        acct = st[0]
        rl = smp.get("rate_limits") or {}
        for w in USAGE_WINDOWS:
            v = rl.get(w) if isinstance(rl, dict) else None
            if not isinstance(v, dict):
                continue
            pct, at, ts = v.get("used_percentage"), v.get("resets_at"), smp.get("ts", 0)
            # plausible numbers only: json reads NaN/Infinity and 10**400, and
            # one bad file must not stop every pass (critics on db22d60, 88affee)
            if not _in(pct, 0, 1000) or not _in(at, now, now + MAX_WINDOW_AHEAD) or at <= now:
                continue
            cur = out.setdefault(acct, {}).get(w)
            if cur is None or ts > cur["ts"]:
                out[acct][w] = {"used": float(pct), "resets_at": int(at),
                                "pane": smp.get("pane"), "ts": ts}
    return out


# ----- the count -------------------------------------------------------------

def counts(sessions, weights):
    """{account: sessions on it}. unknown and unconfigured names are left out."""
    out = {a: 0 for a in weights}
    for s in sessions:
        if s.get("account") in out:
            out[s["account"]] += 1
    return out


def deficit(cnt, weights, total=None):
    """{account: target share minus actual}, for the accounts given."""
    total = sum(cnt.values()) if total is None else total
    wsum = sum(weights.values()) or 1
    return {a: total * weights[a] / wsum - cnt.get(a, 0) for a in weights}


def imbalance(cnt, weights):
    return sum(abs(v) for v in deficit(cnt, weights).values())


def pick(cnt, weights, available):
    """The available account furthest below its share, or None. Ties go to
    the heavier weight, then the name, so the choice is deterministic."""
    d = deficit(cnt, weights)
    cands = [a for a in weights if a in available]
    if not cands:
        return None
    return sorted(cands, key=lambda a: (-d[a], -weights[a], a))[0]


# ----- account limits --------------------------------------------------------

def update_limits(st, sessions, weights, now):
    """Fold this pass's panes into the remembered per-account limits.
    Returns the set of accounts that came back this pass.

    STALENESS IS JUDGED AGAINST THE EPISODE, NOT THE CLOCK (review R1 on
    ecac507). A held lane keeps its banner, so its newest `usage-limited` line
    keeps saying the same reset time after that time has passed. Reading
    "past, yet still limited" as stale erased a STATED time, and the account
    never came back. Now:
      - a reset_at earlier than its own line's ts is NOT stale: S1 writes
        one when stemd restarts after a time-only reset already passed today
        (its 6h guard), so it means "already passed" and the account is due
        back at once;
      - a stated time is kept, and once it passes the account is back, even
        while a pane still shows the old banner ("due back");
      - that same line does not reopen the limit: only a line written AFTER
        the account came back (a new episode) does, which S1 writes when a
        pane goes limited again.
    A pane reading limited with no line yet (the daemon ahead of the bus) is
    not counted until its line lands."""
    lim = st["limited"]
    back_at = st.setdefault("back_at", {})
    reading = {}
    for s in sessions:
        a = s.get("account")
        if a not in weights or s.get("pane") != LIMITED:
            continue
        ts = s.get("limited_ts")
        if ts is None or ts <= back_at.get(a, float("-inf")):
            continue                      # no line yet, or the old episode's
        r = s.get("reset_at")
        reading.setdefault(a, []).append(r)
    for a, resets in reading.items():
        # Any limited pane without a stated time makes the account's reset
        # unknown; otherwise the LATEST stated time is when it is surely back.
        until = None if any(r is None for r in resets) else max(resets)
        cur = lim.get(a)
        if cur is None:
            lim[a] = {"since": now, "until": until}
        elif until is None and cur.get("by") == "human" and cur.get("until") is not None:
            pass                          # a human's stated time beats an unreadable one
        elif until is None or cur.get("until") is None:
            cur["until"] = until          # an unstated time wins: no guess
        else:
            cur["until"] = max(cur["until"], until)
    working = {s.get("account") for s in sessions if s.get("pane") == "working"}
    back = set()
    for a in list(lim):
        # A stated time passing is the reset. A turn RUNNING on the account is
        # evidence too, the only way back for a limit whose time was never
        # stated, unless a fresh line says a pane on it is limited right now.
        if _passed(lim[a], now) or (a in working and a not in reading):
            del lim[a]
            back_at[a] = now
            back.add(a)
    return back


def _passed(rec, now):
    return rec.get("until") is not None and now >= rec["until"]


# ----- the plan --------------------------------------------------------------

def limit_until(ws):
    """When an account that is out comes back, from its usage windows: the
    window that is actually exhausted (>= 99.5%), the latest if both are;
    else the fullest window. None with no windows. Not simply the latest
    window past a near line: 5h out with 7d at 97% is back in hours, not
    days (critic on e06fcd5)."""
    ws = {w: v for w, v in (ws or {}).items() if isinstance(v, dict)}
    if not ws:
        return None
    full = [v["resets_at"] for v in ws.values() if v.get("used", 0) >= 99.5]
    if full:
        return max(full)
    return max(ws.values(), key=lambda v: (v.get("used", 0), v["resets_at"]))["resets_at"]


def remember_near(st, use, near_lines, now):
    """{account: until}, from a near set REMEMBERED in st per window.

    Usage is credited only from panes live on an account, so moving the last
    lane off a near account takes its usage with it: re-derived each pass,
    the account would look fresh and switch-back would move a lane straight
    back (critic on e06fcd5). So each window past its line is remembered
    until its own resets_at; only a live sample of THAT window under its line
    (the window turned over) ends it early. A sample that lacks the window
    says nothing about it (critic on 689a8f4)."""
    lines = near_lines or NEAR_DEFAULT
    mem = st.setdefault("near", {})
    # an entry in 3c451b0's format ({acct: until}) is dropped first, or the
    # loop below would crash every pass on it (critic on 91c0609)
    for a in [a for a, ws in mem.items() if not isinstance(ws, dict)]:
        del mem[a]
    for a, ws in (use or {}).items():
        for w, v in ws.items():
            if w not in lines:
                continue
            if v.get("used", 0) >= lines[w]:
                mem.setdefault(a, {})[w] = v["resets_at"]
            elif w in mem.get(a, {}):
                del mem[a][w]
    for a in list(mem):
        for w in list(mem[a]):
            if now >= mem[a][w]:
                del mem[a][w]
        if not mem[a]:
            del mem[a]
    return {a: max(ws.values()) for a, ws in mem.items()}


MENU_NOTE = ("%s is held at the limit menu, not moved (a menu hides its "
             "background work); it can move on the guarded path once option 1, "
             "Stop and wait, is chosen there")


def plan(sessions, cfg, st, now, use=None):
    """_plan(), plus ONE notice per lane held at the limit menu (Conductor's
    ruling 2026-11-11: move_menu_lanes stays false; a menu lane is flagged
    by name, never moved, and a human dismisses the menu). The key is
    dropped when the lane leaves the menu, so a new episode says it again."""
    out = _plan(sessions, cfg, st, now, use)
    if cfg.get("move_menu_lanes"):
        return out
    moving = (out["move"] or {}).get("session")
    at_menu = sorted(s["session"] for s in sessions
                     if s.get("menu") and s.get("pane") == LIMITED and not s.get("cleared")
                     and s["session"] in cfg["movable"] and s["session"] != moving)
    # the key is dropped only on POSITIVE evidence the lane left the menu: seen,
    # readable, and not at it. A pass that misses the lane or cannot read its
    # frame says nothing (re-critic on 121ce62), as in fold_banners.
    left = {s["session"] for s in sessions if s.get("readable", True)
            and s["session"] not in at_menu}
    st["said"] = [k for k in st["said"] if not k.startswith("menu:")
                  or k[5:] not in left]
    for sess in at_menu:
        if "menu:" + sess not in st["said"]:
            st["said"].append("menu:" + sess)
            out["notices"].append({"key": "menu:" + sess, "text": MENU_NOTE % sess})
    return out


def _plan(sessions, cfg, st, now, use=None):
    """One pass. sessions: [{session, account, pane, reset_at, limited_ts,
    busy}], where limited_ts is the ts of the session's newest
    `usage-limited` line and busy means stemd has something deferred or
    typing for it. Mutates st (the
    remembered limits and notices). Returns
      {"move": {session, from, to, why} | None,
       "holds": [{session, reason}], "notices": [{key, text}], "back": [...]}

    use is account_usage()'s map (U3). With it, an account near its limit is
    no destination, its idle movable sessions move off one at a time, and a
    limited account with no stated reset takes its time from resets_at.
    Without it (None) the plan is the count-only plan, unchanged."""
    weights, movable = cfg["weights"], cfg["movable"]
    near = remember_near(st, use, cfg.get("near"), now) if use is not None else {}
    # A BANNER S1 HAS CLEARED IS STALE (brainstem's corrected contract): a
    # quiet lane keeps the old banner on screen past its time, and S1 writes
    # usage-cleared at reset + 5 min. Such a pane is idle with a stale banner:
    # not stuck, not a reason to keep its account out of the destinations.
    sessions = [dict(s, pane=IDLE) if s.get("pane") == LIMITED and s.get("cleared")
                else s for s in sessions]
    out = {"move": None, "holds": [], "notices": [], "back": []}
    out["back"] = sorted(update_limits(st, sessions, weights, now))
    for a in out["back"]:
        # a new episode may be said again
        st["said"] = [k for k in st["said"] if not k.startswith("exhausted:")
                      and k != "no-reset:" + a]
    # A LIMITED ACCOUNT WITH NO STATED RESET takes resets_at from its own
    # usage when a window is past its line: that is Claude Code's own number
    # for when the window ends, which a banner parse can only approximate.
    for a, rec in st["limited"].items():
        if rec.get("until") is None and (use or {}).get(a):
            rec["until"] = limit_until(use[a])
    limited = set(st["limited"])
    available = set(weights) - limited
    # A DESTINATION must show no banner at all (review M2 on a415f30). An
    # account with a pane reading limited whose line has not landed yet is
    # not in `limited`, but it may well be out: moving a session onto it is
    # the wrong move. It is still a SOURCE for switch-back only if idle panes
    # on it are movable, which the rules below already decide.
    showing = {s.get("account") for s in sessions if s.get("pane") == LIMITED}
    hard_targets = available - showing
    targets = hard_targets - set(near)
    cnt = counts(sessions, weights)
    st["said"] = [k for k in st["said"] if not k.startswith("near:")
                  or k[5:] in near]

    def say(key, text):
        if key not in st["said"]:
            st["said"].append(key)
            out["notices"].append({"key": key, "text": text})

    for sess, reason in sorted(st["held"].items()):
        say("held:" + sess, "move of %s is held: %s (stem-accounts clear %s "
            "after a human looked)" % (sess, reason, sess))
    for a in sorted(limited):
        if st["limited"][a].get("until") is None:
            # a banner with no time S1 could parse; worded "no reset time we
            # can rely on" rather than "not stated", which may be untrue
            say("no-reset:" + a, "account %s is limited with no reset time we "
                "can rely on: it is not assumed back until a turn runs on it, a "
                "pane states a new time, or stem-accounts clear --account %s"
                % (a, a))

    # 0. RESCUE (go-live 2026-11-10): a lane at the limit banner whose
    # account nobody recorded. Lanes launched before the launchers stamped
    # (or carrying an inherited token) read unknown, and they are exactly the
    # ones stuck now. It moves to the default login (a relaunch always unsets
    # the token, so it really lands there), else to any account with
    # headroom. Once per lane per RESCUE_EVERY: a lane still limited after
    # that is stamped by its relaunch and the ordinary rules take over.
    # a move skipped in the last SKIP_COOLDOWN sits out, so one lane that is
    # skipped every pass cannot starve the rest (third critic on 22520de)
    sk = st.setdefault("skipped", {})
    for k in [k for k, v in sk.items() if v.get("at", 0) <= now - SKIP_COOLDOWN]:
        del sk[k]
    st["_move_menu"] = bool(cfg.get("move_menu_lanes"))
    rescued = st.setdefault("rescued", {})
    for k in [k for k, t in rescued.items() if t <= now - RESCUE_EVERY]:
        del rescued[k]
    for s in sorted(sessions, key=lambda s: s["session"]):
        if s.get("account") != UNKNOWN or s.get("pane") != LIMITED:
            continue
        why = _blocker(s, movable, st)
        if not why and s["session"] in rescued:
            why = "rescued already at %s; waiting for its stamp" % _fmt(rescued[s["session"]])
        if why:
            out["holds"].append({"session": s["session"], "reason": why})
            continue
        dflt = cfg.get("default")
        to = dflt if dflt in targets else (
            pick(cnt, weights, targets) or (dflt if dflt in hard_targets else None)
            or pick(cnt, weights, hard_targets))
        if to is None:
            out["holds"].append({"session": s["session"],
                                 "reason": "no account available"})
            continue
        out["move"] = {"session": s["session"], "from": UNKNOWN, "to": to,
                       "why": "out of usage, account unknown"}
        return out

    # 1. OUT OF USAGE: limited sessions move to an account with headroom.
    # STUCK MEANS ITS ACCOUNT IS LIMITED, not merely that a banner shows
    # (review R2 on 3943d10). A banner on an account that is due back is
    # S1's held send to release, not a move; a banner whose line has not
    # landed waits for it. Either way a move would relaunch the session onto
    # its own account, and in the second case onto the one that is out.
    stuck = [s for s in sessions
             if s.get("pane") == LIMITED and s.get("account") in limited]
    if stuck and not available:
        times = {a: st["limited"][a].get("until") for a in sorted(limited)}
        key = "exhausted:" + ",".join(sorted(limited))
        say(key, "every account is limited; holding %d session(s) until the "
            "first reset (%s)" % (len(stuck), ", ".join(
                "%s %s" % (a, _fmt(t)) for a, t in times.items())))
        for s in stuck:
            out["holds"].append({"session": s["session"], "reason": "all accounts limited"})
        return out
    for s in sorted(stuck, key=lambda s: s["session"]):
        why = _blocker(s, movable, st)
        if why:
            out["holds"].append({"session": s["session"], "reason": why})
            continue
        if out["move"] is None:
            # never the session's own account, so a move always has to != from.
            # REDUNDANT TODAY, AND KEPT: `stuck` requires a limited account and
            # `available` excludes every limited one, so deleting this changes
            # no test (measured: that mutation alone survives; with the stuck
            # rule also broken it fails). It is the rule stated where the move
            # is built, so the invariant does not rest on a filter 20 lines up.
            # an account near its limit beats one that is out: prefer headroom,
            # fall back to near rather than stay stuck
            to = pick(cnt, weights, targets - {s["account"]}) or \
                pick(cnt, weights, hard_targets - {s["account"]})
            if to is None:
                out["holds"].append({"session": s["session"],
                                     "reason": "no other account available"})
                continue
            out["move"] = {"session": s["session"], "from": s["account"],
                           "to": to, "why": "out of usage"}
        else:
            out["holds"].append({"session": s["session"], "reason": "one move at a time"})
    if out["move"]:
        return out

    # 1b. NEAR THE LIMIT (U3): move idle movable sessions off an account at or
    # past a near line before it stops them mid-turn. Only onto an account
    # with headroom; when every account is near, nothing moves (no churn
    # between two accounts that are both about to stop) and it is said once.
    for a in sorted(set(near) & available):
        say("near:" + a, "account %s is near its limit (back %s): idle movable "
            "sessions move off it, one at a time" % (a, _fmt(near[a])))
    for s in sorted(sessions, key=lambda s: s["session"]):
        a = s.get("account")
        if a not in near or a not in available or s.get("pane") != IDLE \
                or _blocker(s, movable, st):
            continue
        to = pick(cnt, weights, targets - {a})
        if to is None:
            continue
        out["move"] = {"session": s["session"], "from": a, "to": to,
                       "why": "near its limit"}
        return out

    # 2. SWITCH-BACK: restore the ratio, one idle session, only if it helps.
    if len(available) < 2:
        return out
    base = imbalance(cnt, weights)
    best = None
    for s in sorted(sessions, key=lambda s: s["session"]):
        a = s.get("account")
        if a not in available or s.get("pane") != IDLE or _blocker(s, movable, st):
            continue
        for b in sorted(targets - {a}):
            trial = dict(cnt)
            trial[a] -= 1
            trial[b] += 1
            gain = base - imbalance(trial, weights)
            if gain > 1e-9 and (best is None or gain > best[0]):
                best = (gain, s, b)
    if best:
        _, s, b = best
        out["move"] = {"session": s["session"], "from": s["account"], "to": b,
                       "why": "restore the ratio"}
    return out


# ----- the limit banner, read from the lane's own frame (go-live, 2026-11-10)
#
# S1's usage-limited lines are not on main, so on the live fleet nothing ever
# put a limited pane in front of the planner (measured: 0 such lines on the
# bus while a lane sat at "You've hit your weekly limit"). The banner is read
# here from the same frame the background-work guard already captures. It
# counts only when it is the LAST thing the lane said: no prompt typed after
# it. A banner whose stated reset has passed is stale (cleared).
_MONTHS = {m: i + 1 for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
UNKNOWN = "unknown"
RESCUE_EVERY = 6 * 3600
SKIP_COOLDOWN = 30 * 60
SHELL_COMMS = ("bash", "sh", "zsh", "dash", "fish")


def has_shell_below(pid, children, comm, depth=4):
    """True when any process under PID (to DEPTH) is a shell: a background
    Bash the menu frame cannot show. comm only."""
    frontier = [pid]
    for _ in range(depth):
        nxt = []
        for p in frontier:
            for c in children(p) or []:
                if comm(c) in SHELL_COMMS:
                    return True
                nxt.append(c)
        frontier = nxt
    return False


def parse_reset(text, tz, now):
    """Epoch seconds for "Nov 13, 6am" / "6am" / "6:30pm" in zone TZ (the
    next such time after NOW when no date is given), or None."""
    import datetime as dt
    try:
        try:
            from zoneinfo import ZoneInfo
        except ImportError:  # Python 3.8: backports.zoneinfo (docs/INSTALL.md)
            from backports.zoneinfo import ZoneInfo
        z = ZoneInfo(tz) if tz else None
    except Exception:  # noqa: BLE001 -- an unknown zone is an unstated time
        return None
    if z is None:
        return None
    m = re.fullmatch(r"\s*(?:([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*",
                     text or "", re.I)
    if not m:
        return None
    mon, day, hh, mm, ap = m.groups()
    if not 1 <= int(hh) <= 12 or int(mm or 0) > 59:
        return None                       # "13am", "0am": not a clock time
    h = int(hh) % 12 + (12 if ap.lower() == "pm" else 0)
    base = dt.datetime.fromtimestamp(now, z)
    try:
        if mon:
            mo = _MONTHS.get(mon.lower())
            if not mo:
                return None
            t = base.replace(month=mo, day=int(day), hour=h, minute=int(mm or 0),
                             second=0, microsecond=0)
            if t.timestamp() < now - 180 * 86400:
                t = t.replace(year=t.year + 1)
        else:
            t = base.replace(hour=h, minute=int(mm or 0), second=0, microsecond=0)
            if t.timestamp() <= now:
                t += dt.timedelta(days=1)
    except ValueError:
        return None
    return int(t.timestamp())


def fold_banners(st, rows, now):
    """Give each banner row a STABLE episode (critic on db4360d). A banner
    stays on a quiet lane's screen; stamping it limited_ts=now every pass made
    it a new episode each time, re-limiting its account after the reset.
    Now the first pass that sees a banner on a session keeps its time and
    its reset (computed then, so a time-only "6am" stays the 6am it meant);
    once that reset passes, or its account has come back since, the banner
    is cleared. A session without a banner forgets its record."""
    seen = st.setdefault("banners", {})
    back_at = st.get("back_at", {})
    names = set()
    for r in rows:
        if not r.get("banner"):
            continue
        sess = r["session"]
        names.add(sess)
        rec = seen.get(sess)
        if rec is None or rec.get("acct") != r.get("account"):
            # a banner on a different account than the record's (the lane
            # moved) is a new episode (third critic on 22520de)
            rec = seen[sess] = {"first": int(now), "at": r.get("banner_at"),
                                "acct": r.get("account")}
        at = rec.get("at")
        if (at is not None and at <= now) or rec["first"] <= back_at.get(r.get("account"), -1):
            r["cleared"] = True
            r["reset_at"], r["limited_ts"] = None, None
        else:
            r["reset_at"], r["limited_ts"] = at, rec["first"]
    # A record is forgotten only on POSITIVE evidence of a new turn (the lane
    # seen working) or 8 days unseen: a pass that merely misses the banner (a
    # flicker, an unreadable frame, a row stemd dropped) must not let the
    # same banner come back as a new episode (re-critic on c2346de).
    working = {r["session"] for r in rows if r.get("pane") == "working"}
    for k in list(seen):
        if k in names:
            seen[k]["last"] = int(now)
        elif k in working or seen[k].get("last", seen[k]["first"]) <= now - 8 * 86400:
            del seen[k]
    return rows


# The banner is recognised by the SHAPE of the bottom of the frame, never by
# its words alone (re-critic on c2346de: a lane quoting the banner, or a
# permission dialog under a transcript that quotes the menu, read limited).
# Reading up from the bottom, only these may sit below a real banner:
#   - the empty composer with a rule line directly above and below it, and
#     anything under it (the footer: modes, shells, agents, subagent rows);
#   - OR the limit menu as a block ending the frame: "Enter to confirm", its
#     options with option 1 "Stop and wait for limit to reset", "What do you
#     want to do?", and the ▔ rule over it (operator-c, meadow, 2026-11-10);
#   - right-aligned hints (/clear, Update installed, /restart), blanks;
#   - the turn-end line ("✻ Cooked for 6s · done 5:55 PM");
#   - the "/upgrade or /usage-credits ..." line under the banner.
# The banner itself must be a tool-result line ("⎿  You've hit ..."). Any
# other line in between: not the lane's last word, not limited (the safe
# answer). Nothing in the menu is ever chosen (F1: usage credits are the operator's);
# a relaunch only closes it.
BANNER_RE = re.compile(r"^\s*⎿\s*You've hit your [\w\- ]*limit\b(?:\s*·\s*resets\s+([^()\n]+?)"
                       r"(?:\s*\(([A-Za-z_]+/[A-Za-z_/]+)\))?)?\s*$")
_RULE_RE = re.compile(r"^\s*[─━]{8,}\s*$")
_MENU_RULE_RE = re.compile(r"^\s*▔{8,}\s*$")
_COMPOSER_RE = re.compile(r"^\s*❯\s*$")
_HINT_RE = re.compile(r"^\s{20,}.*(?:/clear|/restart|Update installed)")
_TURN_END_RE = re.compile(r"^\s*[^\w\s]\s+[A-Z][a-z]+ for \d+[dhms]")
_UPGRADE_RE = re.compile(r"^\s*/upgrade or /usage-credits\b")
_OPTION_RE = re.compile(r"^\s*(?:❯\s*)?(\d+)\.\s+(.*?)\s*$")
# a tool-call header: "● Bash(grep ...)", "⏺ Read(x)", "● srv - tool (MCP)(...)"
# The NAME has a tool's shape: one or two Capitalised words ("Bash(",
# "Web Search("), or an MCP tool ("srv - tool (MCP)("), with the "(" right
# after it. Prose naming code ("● Fixed plan() ...", "● Pushed x to main(o)")
# is not a header (re-critic on 121ce62): a real banner sits under prose.
# Also one token naming an agent type or tool id ("general-purpose(",
# "mcp__srv__tool(", "S3Upload("; critic on 10b76d1).
_TOOL_CALL_RE = re.compile(r"^\s*[●⏺]\s+(?:[A-Z][A-Za-z0-9]*(?: [A-Z][A-Za-z0-9]*)?"
                           r"|[a-z][\w-]*|[^()\n]+ - [^()\n]+ \(MCP\))\(")


def _blank(l):
    return not (l or "").strip()


def _menu_top(lines):
    """Index of the ▔ rule over the limit menu when the frame ENDS in that
    menu, else None."""
    k = len(lines) - 1
    while k >= 0 and _blank(lines[k]):
        k -= 1
    if k < 0 or not lines[k].strip().startswith("Enter to confirm"):
        return None
    k -= 1
    opts = {}
    while k >= 0 and (_blank(lines[k]) or _OPTION_RE.match(lines[k])):
        m = _OPTION_RE.match(lines[k])
        if m:
            opts[m.group(1)] = m.group(2)
        k -= 1
    if opts.get("1") != "Stop and wait for limit to reset":
        return None
    if k < 0 or lines[k].strip() != "What do you want to do?":
        return None
    k -= 1
    while k >= 0 and _blank(lines[k]):
        k -= 1
    return k if k >= 0 and _MENU_RULE_RE.match(lines[k]) else None


def _composer_top(lines):
    """Index of the rule over the LOWEST empty composer, else None."""
    for k in range(len(lines) - 2, 0, -1):
        if _COMPOSER_RE.match(lines[k]) and _RULE_RE.match(lines[k - 1]) \
                and _RULE_RE.match(lines[k + 1]):
            return k - 1
    return None


def _echo_of_tool(lines, k):
    """True when the ⎿ line at K is the FIRST result line of a tool call:
    the header ("● Bash(...") directly above, or above only the header's own
    wrapped continuation lines (indented, no ⎿). review N6 + critic on 25f6004."""
    j = k - 1
    while j >= 0 and j > k - 8 and lines[j][:1] == " " and lines[j].strip() \
            and "⎿" not in lines[j] and not lines[j].lstrip().startswith(("●", "⏺")):
        j -= 1
    return j >= 0 and bool(_TOOL_CALL_RE.match(lines[j]))


def limit_menu(lines):
    return _menu_top([(l or "").rstrip() for l in (lines or [])]) is not None


def limit_banner(lines, now):
    """(limited, reset_at or None, stale): limited only when the frame ends
    in the banner's own shape (above). A time-only reset means "the next
    6am", so only a dated reset can read stale here; fold_banners keeps the
    episode's first reading for the rest."""
    lines = [(l or "").rstrip() for l in (lines or [])]
    top = _menu_top(lines)
    if top is None:
        top = _composer_top(lines)
    if top is None:
        return False, None, False
    k = top - 1
    while k >= 0 and (_blank(lines[k]) or _HINT_RE.match(lines[k])
                      or _TURN_END_RE.match(lines[k]) or _UPGRADE_RE.match(lines[k])):
        k -= 1
    m = BANNER_RE.match(lines[k]) if k >= 0 else None
    if not m:
        return False, None, False
    if _echo_of_tool(lines, k):
        # review N6: a tool call whose output is the banner text (a grep of
        # a log, a cat of a frame) is an echo, not the lane's own limit
        return False, None, False
    at = parse_reset(m.group(1), m.group(2), now) if m.group(1) else None
    return True, at, at is not None and at <= now


# R1 (review L5-L6): a pane whose turn ended while background agents or a
# dynamic workflow still run reads prompt-idle, and that work lives in the
# claude process a move stops. Wider than _stem._BG_WAIT on purpose: any
# "Waiting for N ... to finish" line skips the move; a false skip costs a
# pass, a false move kills hours of work.
BG_WAIT_RE = re.compile(r"\bWaiting for \d+ .*\bto finish\b", re.I)
# B3 (2026-11-10, measured on a limited pane): an idle composer can
# still own running work, shown only in the footer and the turn's last line:
#   "⏵⏵ bypass permissions on · 4 shells · ← 1 agent"
#   "✻ Baked for 2h 57m 49s · done 5:55 PM · 4 shells still running"
# A relaunch kills those shells and that agent, so either holds the lane.
# Fourth critic (live brainstem pane, 77 columns): "· 2 monitors ·" and
# "← 2 a…" (an agents count cut by a narrow pane) slipped past a list of
# known nouns. So ANY counted item is background work, whatever its noun,
# and a footer cut short is unreadable, which holds too:
#   "· N <anything>"        a counted footer item (shells, monitors, ...)
#   "← N"                   background agents, however truncated
#   "still running"         the turn-end line's own summary
#   a ⏵⏵ / "·" footer line ending in "…"
BG_RUN_RES = (
    re.compile(r"·\s*\d+\s+\S"),
    re.compile(r"←\s*\d+"),
    re.compile(r"^\s*[^\w\s]\s+[A-Z][a-z]+ for \d.*\bstill running\b"),   # turn-end line only
    re.compile(r"^\s*(?:⏵⏵|.*\s·\s).*…\s*$"),
)


def bg_waiting(lines):
    """True when the frame shows work a relaunch would kill: a wait line
    (R1), or running shells / agents / workflows in the footer (B3)."""
    for l in (lines or []):
        l = l or ""
        if BG_WAIT_RE.search(l) or any(r.search(l) for r in BG_RUN_RES):
            return True
    return False


def _blocker(s, movable, st):
    if s["session"] not in movable:
        return "not movable (not in accounts.json movable)"
    if s["session"] in st["held"]:
        return "held: " + st["held"][s["session"]]
    if s.get("busy"):
        return "stemd has a send deferred or typing for it"
    if s.get("bg_wait"):
        return "background shells, agents or a workflow still running in it"
    if s.get("menu_shells"):
        return "shell processes under its claude"
    if s.get("menu") and not st.get("_move_menu"):
        # the menu hides the footer that shows background agents; only an
        # owner's move_menu_lanes says moving such a lane is acceptable
        return "at the limit menu: background work not visible (move_menu_lanes)"
    if s.get("draft") and (s.get("pane") == IDLE
                           or (s.get("pane") == LIMITED and not s.get("menu"))):
        # a relaunch would drop half-typed text in the composer (5th critic)
        return "the composer is not empty"
    if s["session"] in st.get("skipped", {}):
        return "skipped recently: %s" % st["skipped"][s["session"]]["why"]
    if s.get("pane") not in (LIMITED, IDLE):
        return "pane is %s, not idle" % s.get("pane")
    return ""


# ----- the read-only view Overview renders (the review's Overview Lap 3) ---------
#
# Identifiers, fixed codes, percentages and epochs ONLY: no pane text, no
# hold prose (a hold reason can quote a relaunch error), no paths. The hold
# reason is mapped to a fixed code; anything unmapped is "other".
VIEW_VERSION = 1
HOLD_CODES = (("not movable", "not-movable"), ("held:", "held"), ("stemd has", "busy"),
              ("background", "background"), ("shell processes", "shells"),
              ("at the limit menu", "menu"), ("the composer is not empty", "draft"),
              ("skipped recently", "skipped"), ("pane is", "pane"),
              ("rescued already", "rescued"), ("no account available", "no-account"),
              ("no other account available", "no-account"),
              ("all accounts limited", "all-limited"), ("one move at a time", "queued"))


def hold_code(reason):
    for pre, code in HOLD_CODES:
        if (reason or "").startswith(pre):
            return code
    return "other"


def _num(v):
    # finite only: json accepts NaN/Infinity, and int(round(nan)) raises
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) \
        and v == v and v not in (float("inf"), float("-inf")) else None


# The contract (REPLY-brainstem-accounts-view-contract-2026-11-11): labels,
# never an address; anything else is dropped (a lane) or "unknown" (an account)
VIEW_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def _window(w):
    """{"pct": int 0-100, "reset_at": epoch|None} or None."""
    if not isinstance(w, dict) or _num(w.get("used")) is None:
        return None
    at = _num(w.get("resets_at"))
    return {"pct": int(round(min(max(w["used"], 0), 100))),
            "reset_at": int(at) if at else None}


def view_path(home):
    return os.path.join(home, "accounts-view.json")


def write_view(home, v):
    """The last `run` pass's view, for `view --cached` (the review's budget: a
    live view costs ~0.8-1.4 s on fabric). Atomic, 0600, our own output."""
    path = view_path(home)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(v, f, sort_keys=True, allow_nan=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def view(rows, cfg, st, use, p, now):
    """`moving` is the PLAN's move for this pass, before its recheck.
    {v, at, accounts: {name: {state, reset_at, default, five_hour,
    seven_day}}, lanes: [{session, account, limit, reset_at, menu, hold,
    moving}]}, the contract: a window is {pct, reset_at} or null; an
    account's reset_at is the one that clears its CURRENT limit (null unless
    limited or near); a lane's limit is "limited" or "none" (no banner on
    screen, which says nothing about the account); names match
    VIEW_NAME_RE. From one pass's folded rows, the state AFTER plan() and its
    result. Account state: "limited" (a remembered limit, or a lane of it at
    the banner), "near" (past a near line), "ok" (a live lane or a usage
    sample on it), else "unknown" (no evidence either way: an account with
    no stamped lane is NOT reported ok)."""
    use = use or {}
    lanes, banner_at = [], {}
    holds = {h["session"]: h["reason"] for h in p.get("holds", [])}
    moving = (p.get("move") or {}).get("session")
    for r in sorted(rows, key=lambda r: r["session"]):
        if not VIEW_NAME_RE.match(r.get("session") or ""):
            continue
        limited = r.get("pane") == LIMITED and not r.get("cleared")
        at = _num(r.get("reset_at")) or _num(r.get("banner_at")) if limited else None
        acct = r.get("account") or UNKNOWN
        if not VIEW_NAME_RE.match(acct):
            acct = UNKNOWN
        if limited and acct != UNKNOWN:
            banner_at.setdefault(acct, []).append(at)
        lanes.append({"session": r["session"], "account": acct,
                      "limit": "limited" if limited else "none",
                      "reset_at": int(at) if at else None,
                      "menu": bool(limited and r.get("menu")),
                      "hold": hold_code(holds[r["session"]]) if r["session"] in holds else None,
                      "moving": r["session"] == moving})
    accounts = {}
    seen = {r.get("account") for r in rows}
    for a in sorted(cfg["weights"]):
        if not VIEW_NAME_RE.match(a):
            continue
        rec = st.get("limited", {}).get(a)
        nr = [t for t in (st.get("near", {}).get(a) or {}).values()
              if _num(t) and t > now] if isinstance(st.get("near", {}).get(a), dict) else []
        if rec is not None or a in banner_at:
            state = "limited"
            ts = [t for t in [(rec or {}).get("until")] + banner_at.get(a, []) if _num(t)]
            reset = max(ts) if ts else None
        elif nr:
            state, reset = "near", max(nr)
        elif a in seen or a in use:
            state, reset = "ok", None
        else:
            state, reset = "unknown", None
        u = use.get(a) or {}
        accounts[a] = {"state": state, "reset_at": int(reset) if reset else None,
                       "default": a == cfg.get("default"),
                       "five_hour": _window(u.get("five_hour")),
                       "seven_day": _window(u.get("seven_day"))}
    return {"v": VIEW_VERSION, "at": int(now), "accounts": accounts, "lanes": lanes}


def _fmt(ts):
    if ts is None:
        return "reset unstated"
    try:
        return time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(ts))
    except (OverflowError, OSError, ValueError, TypeError):
        return "reset time unreadable"


# ----- is a process still running --------------------------------------------

_STILL_ACTIVE = 259                     # GetExitCodeProcess: the process has not exited
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000               # needed to WAIT on the handle
_WAIT_OBJECT_0 = 0x00000000             # the process has exited (its handle is signalled)
_WAIT_TIMEOUT = 0x00000102              # still running
_ERROR_ACCESS_DENIED = 5                # OpenProcess refused: the process EXISTS, it is just not ours


def _pid_alive_windows(pid, k32=None):
    """Windows: OpenProcess + WaitForSingleObject(h, 0), GetExitCodeProcess only if the wait fails. NEVER os.kill here: on Windows os.kill(pid, 0) is not a probe,
    it TERMINATES the process (any signal other than the two console events goes to TerminateProcess), so a
    liveness check that used it would kill the very claude it was waiting on. `k32` is the kernel32 handle
    (injected by the tests off Windows); a non-positive pid is never alive."""
    if pid <= 0:
        return False
    if k32 is None:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        code = wintypes.DWORD()
        last_error = ctypes.get_last_error
    else:
        import ctypes
        from ctypes import wintypes
        code = wintypes.DWORD()
        last_error = k32.GetLastError
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
    if not handle:
        return last_error() == _ERROR_ACCESS_DENIED     # denied = exists; invalid parameter = no such pid
    try:
        # WaitForSingleObject(h, 0) is the authority: a process that really EXITED with code 259 (= STILL_ACTIVE)
        # has a signalled handle, which GetExitCodeProcess alone cannot tell from a running one.
        waited = k32.WaitForSingleObject(handle, 0)
        if waited == _WAIT_TIMEOUT:
            return True
        if waited == _WAIT_OBJECT_0:
            return False
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):      # WAIT_FAILED: fall back to the code
            return False
        return code.value == _STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def pid_alive(pid):
    """Is process `pid` still running? True/False, never raises, on every OS.

    POSIX: `os.kill(pid, 0)` (no signal is sent): ProcessLookupError is dead, PermissionError is alive (it exists,
    it is another user's). Reading /proc was the old test and it is only true on Linux, so on macOS and Windows it
    was always False and an account move relaunched before the old claude had exited (F3).
    A zombie (exited, not yet reaped) is NOT running: on Linux, where /proc says so, it answers False. It holds
    no file, lock or terminal, and nothing may ever reap it: in a container whose PID 1 is not an init, an
    orphan stays a zombie until the container stops, and "alive" there never ends. /proc only ever turns a
    live answer into "exited"; where it cannot be read (macOS, a hidden /proc) the signal's answer stands,
    so an unreaped child still answers alive there, as it does to ps.
    State Z alone is not that proof. A process whose first thread has exited (pthread_exit) while its other
    threads run on also shows Z, and it IS running; only Z with one thread left is over (see _proc_state).
    A zombie can be reaped between the signal and the read. Then /proc has no entry, which must not read as
    "alive": where /proc works, a pid it cannot describe is asked a second time, and a reaped one is gone.
    Windows: see _pid_alive_windows."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        return _pid_alive_windows(pid)
    if pid <= 0:
        return False                    # kill(0, 0) is the caller's process group, kill(-n, 0) a group
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass                            # it exists, and it is another user's
    except OSError:
        return False
    state = _proc_state(pid)
    if state is None and _proc_state(os.getpid()) is not None:
        # /proc works here and has nothing to say about this pid. Either the entry is hidden, or the process
        # was a zombie when the signal was answered and its parent reaped it before the read. Only the second
        # is over, and a second signal tells them apart: a reaped pid no longer answers.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
    return state != "zombie"


def _proc_state(pid, opener=open):
    """What /proc says of process `pid`: "zombie" (the whole process has exited and awaits its parent),
    "running", or None when it cannot say (no /proc, an unreadable or malformed file, no thread count).

    A zombie is state Z in /proc/<pid>/stat AND `Threads: 1` in /proc/<pid>/status. The state in stat is the
    first thread's own. When that thread exits by itself (pthread_exit) and the others run on, the kernel keeps
    it as a zombie until the last one ends, so stat reads Z for a process that still holds its files and locks.
    The thread count tells the two apart: the exited first thread stays counted, so a live process reads 2 or
    more and a finished one reads 1. A zombie can start no thread, so Z with one thread never goes back to
    running.
    The state is the field after the LAST ')': the command name before it may hold spaces and parentheses.
    (In status the kernel escapes a newline in the name, so a name cannot forge a `Threads:` line.)"""
    try:
        with opener("/proc/%d/stat" % pid, "rb") as f:
            rest = f.read().rpartition(b")")[2].split()
        if not rest:
            return None
        if rest[0] != b"Z":
            return "running"
        with opener("/proc/%d/status" % pid, "rb") as f:
            for line in f.read().splitlines():
                if line.startswith(b"Threads:"):
                    count = line[len(b"Threads:"):].split()
                    if len(count) != 1 or not count[0].isdigit() or int(count[0]) < 1:
                        return None
                    return "zombie" if int(count[0]) == 1 else "running"
    except (OSError, ValueError):
        return None
    return None


def _is_zombie(pid, opener=open):
    """True only when /proc says so (see _proc_state). No /proc, or one that cannot say: False."""
    return _proc_state(pid, opener) == "zombie"


# ----- carrying out one move -------------------------------------------------

def execute(move, st, old_pid, stop, alive, relaunch, wait=20.0, step=0.5,
            sleep=time.sleep, clock=time.monotonic, recheck=None, no_claude=False):
    """Carry out ONE planned move. Returns (status, detail):
      ("moved", to)           relaunched on the new account
      ("held", reason)        not done, and recorded as held so it is not retried
    stop(session, pid) asks the old claude to exit; alive(pid) says whether it
    still runs; relaunch(session, account) -> ("ok"|"blocked"|"failed", text).
    F3: relaunch is never called while old_pid is alive. An old_pid of None
    means the pid was NOT FOUND, not that there is none: it is held unless the
    caller has positively shown no claude runs in the pane (no_claude=True).
    recheck() -> reason or "" re-reads the pane and stemd at the last moment,
    because a lane can start working between the plan and the move."""
    sess = move["session"]
    if recheck is not None:
        why = recheck(sess)
        if why:
            return "skipped", why          # not held: the plan just went stale
    if old_pid is None and not no_claude:
        return _hold(st, sess, "old claude pid unknown")
    if old_pid is not None:
        refused = stop(sess, old_pid)
        if isinstance(refused, str) and refused:
            # the stop path declined to type into the pane (a limit menu on Windows): HELD, not waited on
            return _hold(st, sess, "old claude not stopped: " + refused)
        deadline = clock() + wait
        while alive(old_pid):
            if clock() >= deadline:
                return _hold(st, sess, "old claude process did not exit")
            sleep(step)
    status, text = relaunch(sess, move["to"])
    if status == "ok":
        return "moved", move["to"]
    # R3 (review L5-L6): the old claude is already gone, so a failed move
    # would leave the lane with no claude at all. Try once to bring it back
    # where it was; a lane on a near-limit account beats a dead one.
    why = "relaunch %s: %s" % ("blocked" if status == "blocked" else "failed", text)
    if old_pid is not None or no_claude:
        back, btext = relaunch(sess, move["from"])
        why += "; back on %s: %s" % (move["from"], "ok" if back == "ok"
                                     else "%s (%s), LANE DOWN" % (back, btext))
    return _hold(st, sess, why)


def clear_hold(st, sess):
    """Lift a held move and let a NEW hold on it be said again."""
    st["said"] = [k for k in st["said"] if k != "held:" + sess]
    return st["held"].pop(sess, None) is not None


def clear_limit(st, account):
    """A human's override: the account is back. The only way out for a
    limit nothing on the panes will ever lift."""
    st["said"] = [k for k in st["said"] if k != "no-reset:" + account
                  and not k.startswith("exhausted:")]
    return st["limited"].pop(account, None) is not None


def parse_until(text, now, tz=None):
    """A human's reset time, in the future and at most MAX_WINDOW_AHEAD
    ahead. Returns (epoch, problem). Without TZ: ISO 8601 WITH a zone ("Z" or
    an offset). With TZ (an IANA zone, e.g. America/Chicago): the banner's
    own words ("Nov 13, 6am", read as parse_reset reads a banner) or an ISO
    time with NO zone, converted through zoneinfo, so a changed offset (a
    government moving its zone, as Manitoba did in 2026) is the zone database's, never hand
    arithmetic. A zoneless time inside a DST fold (a repeated hour) takes fold=0, the
    first of the two."""
    import datetime as dt
    t = (text or "").strip()
    if tz is not None:
        try:
            try:
                from zoneinfo import ZoneInfo
            except ImportError:  # Python 3.8: backports.zoneinfo (docs/INSTALL.md)
                from backports.zoneinfo import ZoneInfo
            z = ZoneInfo(tz)
        except Exception:  # noqa: BLE001 -- a bad name or a missing database
            return None, "unknown time zone: %r" % tz
        at = parse_reset(t, tz, now)
        if at is None:
            try:
                d = dt.datetime.fromisoformat(t)
            except ValueError:
                return None, "not banner words or an ISO time: %r" % text
            if d.tzinfo is not None:
                return None, "give --tz or a zone in the time, not both: %r" % text
            try:
                at = d.replace(tzinfo=z).timestamp()
            except (OverflowError, OSError, ValueError):
                return None, "time out of range: %r" % text
    else:
        if t.endswith(("Z", "z")):
            t = t[:-1] + "+00:00"
        try:
            d = dt.datetime.fromisoformat(t)
        except ValueError:
            return None, "not an ISO time: %r" % text
        if d.tzinfo is None or d.utcoffset() is None:
            return None, "the time needs a zone (Z or +HH:MM), or --tz: %r" % text
        try:
            at = d.timestamp()
        except (OverflowError, OSError, ValueError):
            return None, "time out of range: %r" % text
    if not _in(at, now, now + MAX_WINDOW_AHEAD) or at <= now:
        return None, "the time must be in the future and within 400 days: %r" % text
    return int(at), None


def set_limit(st, account, until, now):
    """A human's record of a limit seen on screen (the counterpart of
    clear_limit): the account is limited until UNTIL, which the human states,
    so it replaces any remembered time. It is lifted as any limit is: the
    time passing, a turn running on the account, or clear --account."""
    rec = st["limited"].get(account)
    since = rec.get("since") if isinstance(rec, dict) and _num(rec.get("since")) else int(now)
    st["limited"][account] = {"since": since, "until": int(until), "by": "human"}
    st["said"] = [k for k in st["said"] if k != "no-reset:" + account]
    return rec is None


def _hold(st, sess, reason):
    st["held"][sess] = reason
    return "held", reason


# ----- selftest --------------------------------------------------------------

def _frames():
    """Verbatim frames from the live fleet, 2026-11-10, for the banner tests
    (both selftests). \xa0 is what Claude Code prints after ⎿ and ❯."""
    rule, hr = "────────────────────────────────────────────────────────────", "▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔"
    maple = ["● There are 122 commits on main.",
             "  ⎿ \xa0You've hit your weekly limit · resets Nov 13, 6am (America/Chicago)",
             "     /upgrade or /usage-credits to finish what you're working on.", "",
             "✻ Baked for 2h 57m 49s · done 5:55 PM · 4 shells still running",
             "                                                                 ✔ Update installed · /restart to apply",
             rule, "❯\xa0", rule, "",
             "  ⏵⏵ bypass permissions on · 4 shells · ← 1 agent", "",
             "  ● main", "  ◯ general-purpose  Running status and wire-cards tests  38m 12s"]
    operator_c = ["❯ Conductor: URGENT, your account (account-b) just hit its WEEKLY limit.",
            "  ⎿ \xa0You've hit your weekly limit · resets Nov 13, 6am (America/Chicago)", "",
            "✻ Cooked for 6s · done 5:55 PM", hr, "   What do you want to do?", "",
            "   ❯ 1. Stop and wait for limit to reset",
            "     2. Wait here, then continue automatically at Nov 13, 6am",
            "     3. Add funds to continue with usage credits", "     4. Upgrade your plan", "",
            "   Enter to confirm · Esc to cancel"]
    katra = ["  doesn't need it.", "", "✻ Cogitated for 27s · done 10:20 AM",
             "                                                                 new task? /clear to save 187.7k tokens",
             rule, "❯\xa0", rule, "",
             "  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 2 agents"]
    # the re-critic's attacks on c2346de
    quoted = ["● The pane said, verbatim:",
              "  ⎿ \xa0You've hit your weekly limit · resets Nov 13, 6am (America/Chicago)",
              "  so I asked the Conductor to move it.", "", "✻ Baked for 9s · done 6:01 PM",
              rule, "❯\xa0", rule, "", "  ⏵⏵ bypass permissions on"]
    perm = ["● Notes: the menu says Stop and wait for limit to reset, and the banner",
            "  ⎿ \xa0You've hit your weekly limit · resets Nov 13, 6am (America/Chicago)",
            hr, " Bash command", "   rm -rf build", " Do you want to proceed?",
            " ❯ 1. Yes", "   2. Yes, and don't ask again", "   3. No, and tell Claude what to do",
            "", " Esc to cancel · Tab to amend"]
    fake_menu = ["  ⎿ \xa0You've hit your weekly limit", "", hr, "   What do you want to do?", "",
                 "   ❯ 1. Yes", "     2. Stop and wait for limit to reset", "",
                 "   Enter to confirm · Esc to cancel"]
    # review N6: a tool result that IS the banner text, then an idle composer
    echo = ["● Bash(grep -h \"hit your\" ~/notes/limits.log)"] + maple[1:]
    echo_wrap = ["● Bash(grep -rh \"hit your\" ~/notes/limits.log ~/notes/older/limits.log",
                 "      ~/notes/more.log)"] + maple[1:]
    echo_space = ["● Web Search(\"hit your weekly limit\")"] + maple[1:]
    echo_mcp = ["● claude.ai Gmail - search (MCP)(q: \"limit\")"] + maple[1:]
    echo_agent = ["● general-purpose(Grep the limit log)"] + maple[1:]
    echo_mcp2 = ["● mcp__srv__tool(x)"] + maple[1:]
    prose_paren = ["● There are 122 commits (on main) to go."] + maple[1:]
    prose_code = ["● Fixed plan() so menu lanes are flagged once."] + maple[1:]
    prose_code2 = ["● Pushed 121ce62 to main(origin)."] + maple[1:]
    prose_wrap = ["● The fix touches limit_banner(lines) and stem_send() and it",
                  "  wraps onto a second line."] + maple[1:]
    # the walk-up stops at 7 continuation lines, and at an indented ● line
    long_wrap = ["● Bash(grep x)"] + ["      cont %d" % i for i in range(8)] + maple[1:]
    nested = ["● Bash(grep x)", "   ● Agent says hi"] + maple[1:]
    after_tool = ["● Bash(make)", "  ⎿  built", "  ⎿  done"] + maple[1:]
    return {"maple": maple, "operator-c": operator_c, "katra": katra, "quoted": quoted,
            "perm": perm, "fake_menu": fake_menu, "echo": echo, "echo_wrap": echo_wrap,
            "echo_space": echo_space, "echo_mcp": echo_mcp, "echo_agent": echo_agent,
            "echo_mcp2": echo_mcp2, "prose_paren": prose_paren,
            "after_tool": after_tool, "prose_code": prose_code, "prose_code2": prose_code2,
            "prose_wrap": prose_wrap, "long_wrap": long_wrap, "nested": nested}


def selftest():
    W = {"ultra": 2, "max": 1}

    def cfg(movable=("a", "b", "c", "d", "e", "f")):
        return {"weights": dict(W), "movable": set(movable)}

    def S(name, acct, pane=IDLE, reset=None, busy=False, lts=500):
        return {"session": name, "account": acct, "pane": pane,
                "reset_at": reset, "busy": busy,
                "limited_ts": lts if pane == LIMITED else None}

    st0 = lambda: {"limited": {}, "held": {}, "said": [], "back_at": {}}  # noqa: E731

    # config: absent, too few, bad weight, unknown as a name
    assert parse_config({"accounts": {"ultra": {"weight": 2}}})[0] is None
    assert parse_config({"accounts": {"ultra": {"weight": 2}, "max": {"weight": 0}}})[0] is None
    assert parse_config({"accounts": {"ultra": {"weight": 2}, "unknown": {"weight": 1}}})[0] is None
    c, why = parse_config({"accounts": {"ultra": {"weight": 2}, "max": {"weight": 1}}})
    assert why is None and c["movable"] == set(), (c, why)   # nothing movable by default

    # 2:1 by count; unknown excluded (G1)
    fleet = [S("a", "ultra"), S("b", "ultra"), S("c", "max"), S("x", UNKNOWN), S("y", UNKNOWN)]
    assert counts(fleet, W) == {"ultra": 2, "max": 1}
    assert pick({"ultra": 2, "max": 1}, W, set(W)) == "ultra"   # tie on deficit -> heavier
    assert pick({"ultra": 3, "max": 1}, W, set(W)) == "max"
    assert pick({"ultra": 0, "max": 0}, W, {"max"}) == "max"
    # balanced fleet: no move at all
    p = plan(fleet, cfg(), st0(), 1000)
    assert p["move"] is None and not p["holds"] and not p["notices"], p
    # an unbalanced fleet of idle sessions converges to 2:1 and then stops
    fl = [S(n, "max") for n in "abcdef"]
    st = st0()
    for _ in range(10):
        p = plan(fl, cfg(), st, 1000)
        if not p["move"]:
            break
        m = p["move"]
        next(s for s in fl if s["session"] == m["session"])["account"] = m["to"]
    assert counts(fl, W) == {"ultra": 4, "max": 2}, counts(fl, W)

    # OUT OF USAGE: a limited max session moves to ultra, one at a time
    fl = [S("a", "ultra"), S("b", "ultra"), S("c", "max", LIMITED, 5000),
          S("d", "max", LIMITED, 5000)]
    st = st0()
    p = plan(fl, cfg(), st, 1000)
    assert p["move"] == {"session": "c", "from": "max", "to": "ultra",
                         "why": "out of usage"}, p
    assert {"session": "d", "reason": "one move at a time"} in p["holds"], p
    assert "max" in st["limited"] and st["limited"]["max"]["until"] == 5000
    # a busy or unmovable limited session is held, not moved
    p = plan([S("a", "ultra"), S("c", "max", LIMITED, 5000, busy=True)], cfg(), st0(), 1000)
    assert p["move"] is None and "deferred" in p["holds"][0]["reason"], p
    p = plan([S("a", "ultra"), S("z", "max", LIMITED, 5000)], cfg(), st0(), 1000)
    assert p["move"] is None and "not movable" in p["holds"][0]["reason"], p
    # the default config moves nothing, ever
    p = plan(fl, cfg(()), st0(), 1000)
    assert p["move"] is None, p

    # BOTH EXHAUSTED: hold all, say it once, no churn
    fl = [S("a", "ultra", LIMITED, 7000), S("c", "max", LIMITED, 5000)]
    st = st0()
    p = plan(fl, cfg(), st, 1000)
    assert p["move"] is None and len(p["holds"]) == 2, p
    assert len(p["notices"]) == 1 and "every account is limited" in p["notices"][0]["text"], p
    p2 = plan(fl, cfg(), st, 1060)
    assert p2["move"] is None and not p2["notices"], p2          # said once
    # a session that already moved off a limited account keeps that account
    # limited until its time, even with no pane left on it to say so
    st = st0()
    plan([S("a", "ultra"), S("c", "max", LIMITED, 5000)], cfg(), st, 1000)
    p = plan([S("a", "ultra"), S("c", "ultra")], cfg(), st, 2000)
    assert "max" in st["limited"] and p["move"] is None, (st, p)  # no switch-back yet

    # RESET: the time passes and no pane still reads limited -> back, and the
    # ratio is restored by moving ONE idle session back
    fl = [S("a", "ultra"), S("b", "ultra"), S("c", "ultra")]
    p = plan(fl, cfg(), st, 5000)
    assert p["back"] == ["max"] and "max" not in st["limited"], (p, st)
    assert p["move"]["to"] == "max" and p["move"]["why"] == "restore the ratio", p
    # never a working lane
    fl = [S("a", "ultra", "working"), S("b", "ultra", "working"), S("c", "ultra", "working")]
    assert plan(fl, cfg(), st0(), 5000)["move"] is None
    # time passed while the same line is still on screen: DUE BACK (R1)
    st = st0()
    plan([S("c", "max", LIMITED, 5000)], cfg(), st, 1000)
    plan([S("c", "max", LIMITED, 5000)], cfg(), st, 6000)
    assert "max" not in st["limited"] and st["back_at"]["max"] == 6000, st
    # no stated time: not back by itself, said once (F2)
    st = st0()
    p = plan([S("a", "ultra"), S("c", "max", LIMITED, None)], cfg(), st, 1000)
    assert any("no reset time" in n["text"] for n in p["notices"]), p
    p = plan([S("a", "ultra"), S("c", "ultra")], cfg(), st, 99999)
    assert "max" in st["limited"] and not p["notices"], (st, p)
    # ...until a pane on it is seen limited WITH a time, which then passes
    plan([S("a", "ultra"), S("d", "max", LIMITED, 100500)], cfg(), st, 100000)
    plan([S("a", "ultra"), S("d", "max")], cfg(), st, 100600)
    assert "max" not in st["limited"], st
    # a new exhaustion episode after a reset is said again
    st = st0()
    both = [S("a", "ultra", LIMITED, 2000), S("c", "max", LIMITED, 2000)]
    assert plan(both, cfg(), st, 1000)["notices"]
    plan([S("a", "ultra"), S("c", "max")], cfg(), st, 2500)
    both = [S("a", "ultra", LIMITED, 4000, lts=2900), S("c", "max", LIMITED, 4000, lts=2900)]
    assert plan(both, cfg(), st, 3000)["notices"], st

    # EXECUTE: F3, blocked, failed, ok
    calls = []
    mv = {"session": "c", "from": "max", "to": "ultra", "why": "out of usage"}
    live = {"pid": True}

    def stop(s, pid):
        calls.append(("stop", s, pid))
        live["pid"] = False

    def relaunch_ok(s, a):
        calls.append(("relaunch", s, a, live["pid"]))
        return "ok", ""
    st = st0()
    assert execute(mv, st, 42, stop, lambda p: live["pid"], relaunch_ok) == ("moved", "ultra")
    assert calls == [("stop", "c", 42), ("relaunch", "c", "ultra", False)], calls
    # the old process will not exit: held, relaunch NEVER called
    calls[:] = []
    t = {"now": 0.0}
    r = execute(mv, st, 42, lambda s, p: None, lambda p: True,
                lambda s, a: calls.append("relaunch") or ("ok", ""),
                wait=2, step=1, sleep=lambda d: t.__setitem__("now", t["now"] + d),
                clock=lambda: t["now"])
    assert r == ("held", "old claude process did not exit") and calls == [], (r, calls)
    assert st["held"]["c"] == "old claude process did not exit"
    # a held session is not planned again until cleared
    p = plan([S("a", "ultra"), S("c", "max", LIMITED, 5000)], cfg(), st, 1000)
    assert p["move"] is None and p["holds"][0]["reason"].startswith("held:"), p
    # blocked by the classifier: held with the reason, not retried
    st = st0()
    r = execute(mv, st, None, None, None, lambda s, a: ("blocked", "auto mode classifier"),
                no_claude=True)
    assert r[0] == "held" and r[1].startswith("relaunch blocked: auto mode classifier"), r
    assert plan([S("a", "ultra"), S("c", "max", LIMITED, 5000)], cfg(), st, 1000)["move"] is None
    st = st0()
    assert execute(mv, st, None, None, None, lambda s, a: ("failed", "rc 1"),
                   no_claude=True)[0] == "held"

    # R3 (review L5-L6): a failed relaunch brings the lane back where it was
    st, seen = st0(), []

    def rel(s_, a_):
        seen.append(a_)
        return ("failed", "rc 2") if a_ == "ultra" else ("ok", "")
    gone = set()
    r = execute(mv, st, 42, lambda s_, p_: gone.add(p_), lambda p_: p_ not in gone, rel)
    assert r == ("held", "relaunch failed: rc 2; back on max: ok"), r
    assert seen == ["ultra", "max"], seen
    st, seen = st0(), []
    gone = set()
    r = execute(mv, st, 42, lambda s_, p_: gone.add(p_), lambda p_: p_ not in gone,
                lambda s_, a_: seen.append(a_) or ("failed", "rc 9"))
    assert r[0] == "held" and r[1].endswith("back on max: failed (rc 9), LANE DOWN"), r
    assert seen == ["ultra", "max"], seen
    # ...but never when the old claude was never stopped (it is still there)
    st, seen = st0(), []
    r = execute(mv, st, None, None, None, lambda s_, a_: seen.append(a_) or ("ok", ""))
    assert r == ("held", "old claude pid unknown") and seen == [], (r, seen)
    # R1: a pane still waiting on background work is never moved
    assert bg_waiting(["", "✻ Waiting for 1 dynamic workflow to finish", "❯ "])
    assert bg_waiting(["· Waiting for 3 background agents to finish"])
    assert not bg_waiting(["❯ ", "waiting for review"]) and not bg_waiting(None)
    # movable "*" less never_move
    mv_ = parse_config({"accounts": W and {"ultra": {"weight": 2}, "max": {"weight": 1}},
                        "movable": ["*"], "never_move": ["conductor"]})[0]["movable"]
    assert "anything" in mv_ and "conductor" not in mv_
    tb = {"accounts": {"ultra": {"weight": 2}, "max": {"weight": 1}}}
    assert parse_config(tb)[0]["trust_sync"] is False
    assert parse_config(dict(tb, trust_sync=True))[0]["trust_sync"] is True
    assert parse_config(dict(tb, trust_sync="yes"))[0] is None
    assert parse_config({"accounts": {"ultra": {"weight": 2}, "max": {"weight": 1}},
                         "movable": ["*"]})[0] is None            # "*" must exclude conductor
    assert parse_config({"accounts": {"ultra": {"weight": 2}, "max": {"weight": 1}},
                         "movable": ["a"], "never_move": "a"})[0] is None
    mv2 = Movable(["a", "b"], ["b"])
    assert "a" in mv2 and "b" not in mv2 and "c" not in mv2 and "c" not in Movable()
    p = plan([S("a", "ultra"), S("conductor", "max", LIMITED, 9e9)],
             dict(cfg(), movable=mv_), st0(), 1000)
    assert p["move"] is None and "not movable" in p["holds"][0]["reason"], p
    # rule 0, RESCUE: an unknown lane at the banner goes to the default login
    c0 = dict(cfg(("a", "b", "x", "y")), default="ultra")
    st = st0()
    U0 = lambda n, pane=LIMITED: {"session": n, "account": UNKNOWN, "pane": pane,  # noqa: E731
                                  "reset_at": 9e9, "busy": False, "limited_ts": 500}
    p = plan([S("a", "ultra"), U0("x")], c0, st, 1000)
    assert p["move"] == {"session": "x", "from": UNKNOWN, "to": "ultra",
                         "why": "out of usage, account unknown"}, p
    assert st["limited"] == {}, st                   # unknown never limits an account
    # not movable, bg work, an idle unknown lane: no rescue
    assert plan([U0("z")], c0, st0(), 1000)["move"] is None
    assert plan([dict(U0("x"), bg_wait=True)], c0, st0(), 1000)["move"] is None
    assert plan([U0("x", IDLE)], c0, st0(), 1000)["move"] is None
    # rescued once: held until RESCUE_EVERY passes
    st = st0()
    st["rescued"] = {"x": 900}
    p = plan([U0("x")], c0, st, 1000)
    assert p["move"] is None and "rescued already" in p["holds"][0]["reason"], p
    p = plan([U0("x")], c0, st, 900 + RESCUE_EVERY)
    assert p["move"] and p["move"]["session"] == "x" and st["rescued"] == {}, (p, st)
    # the default is limited: any account with headroom; none: held
    st = st0()
    st["limited"] = {"ultra": {"since": 1, "until": 9e9}}
    assert plan([U0("x")], c0, st, 1000)["move"]["to"] == "max"
    st["limited"]["max"] = {"since": 1, "until": 9e9}
    p = plan([U0("x")], c0, st, 1000)
    assert p["move"] is None and p["holds"][0]["reason"] == "no account available", p
    # a default showing a banner of its own is not a destination
    p = plan([S("b", "ultra", LIMITED, 9e9, lts=None), U0("x")], c0, st0(), 1000)
    assert p["move"]["to"] == "max", p
    # no default configured: the count decides
    assert plan([U0("x")], dict(c0, default=None), st0(), 1000)["move"]["to"] in ("ultra", "max")
    # limit_banner
    assert parse_reset("Nov 13, 6am", "America/Chicago", 1794340000) == 1794571200
    assert parse_reset("6am", "America/Chicago", 1794340000) - 1794340000 < 86400
    assert parse_reset("6:30pm", "America/Chicago", 1794340000) % 1800 == 0
    assert parse_reset("Nov 13, 6am", "Not/AZone", 1) is None
    assert parse_reset("soon", "America/Chicago", 1) is None
    assert parse_reset("Nov 13, 6am", None, 1) is None
    F = _frames()
    W13 = 1794571200
    assert limit_banner(F["maple"], 1794340000) == (True, W13, False)
    assert limit_banner(F["maple"], W13) == (True, W13, True)
    assert limit_banner(F["operator-c"], 1794340000) == (True, W13, False)
    assert limit_menu(F["operator-c"]) and not limit_menu(F["maple"])
    for k in ("prose_paren", "after_tool", "prose_code", "prose_code2", "prose_wrap",
              "long_wrap", "nested"):                       # real limits stay limits
        assert limit_banner(F[k], 1794340000) == (True, W13, False), k
    for k in ("katra", "quoted", "perm", "fake_menu", "echo", "echo_wrap", "echo_space",
              "echo_mcp", "echo_agent", "echo_mcp2"):
        assert limit_banner(F[k], 1794340000)[0] is False, k
        assert not limit_menu(F[k]), k
    # each structural part, removed from a real frame, is a "no"
    def without(frame, pred):
        return [l for l in frame if not pred(l)]
    ky = F["operator-c"]
    for cut in (lambda l: l.strip().startswith("Enter to confirm"),
                lambda l: l.strip().startswith("▔"),
                lambda l: l.strip() == "What do you want to do?"):
        assert not limit_menu(without(ky, cut)) and not limit_banner(without(ky, cut), 1)[0]
    swapped = [" Do you want to proceed?" if l.strip() == "What do you want to do?" else l for l in ky]
    assert not limit_menu(swapped)
    bo = F["maple"]
    i6 = bo.index("❯\xa0")
    assert not limit_banner(bo[:i6 - 1] + bo[i6:], 1)[0]           # no rule over the composer
    assert not limit_banner(bo[:i6 + 1] + bo[i6 + 2:], 1)[0]       # no rule under it
    bare = [l.replace("⎿ \xa0", "") for l in bo]
    assert not limit_banner(bare, 1)[0]                            # not a tool-result line
    # a prompt typed after the banner; no composer at all; nothing
    b2 = F["maple"][:3] + ["", "❯ go on", "● ok"] + F["maple"][4:]
    assert limit_banner(b2, 1)[0] is False
    assert limit_banner(F["maple"][:4], 1)[0] is False
    assert limit_banner(None, 1)[0] is False and limit_banner([], 1)[0] is False
    # a time-only session banner
    b3 = list(F["maple"])
    b3[1] = "  ⎿ \xa0You've hit your session limit · resets 11pm (America/Chicago)"
    ok3, at3, st3 = limit_banner(b3, 1794340000)
    assert ok3 and at3 > 1794340000 and not st3
    b3[1] = "  ⎿ \xa0You've hit your session limit"
    assert limit_banner(b3, 1) == (True, None, False)
    # fold_banners: one episode per banner, cleared once its reset passes or
    # its account came back after it was first seen (critic 1 on db4360d)
    stb = st0()
    row = lambda: {"session": "q", "account": "max", "pane": LIMITED, "banner": True,  # noqa: E731
                   "banner_at": 5000, "limited_ts": None, "reset_at": None}
    r1 = fold_banners(stb, [row()], 1000)[0]
    assert r1["limited_ts"] == 1000 and r1["reset_at"] == 5000, r1
    r2 = fold_banners(stb, [dict(row(), banner_at=9999)], 2000)[0]
    assert r2["limited_ts"] == 1000 and r2["reset_at"] == 5000, r2   # first sight holds
    r3 = fold_banners(stb, [row()], 5000)[0]
    assert r3.get("cleared") and r3["limited_ts"] is None, r3
    stb = st0()
    fold_banners(stb, [row()], 1000)
    stb["back_at"]["max"] = 1500
    assert fold_banners(stb, [row()], 1600)[0].get("cleared")
    fold_banners(stb, [], 1700)
    assert "q" in stb["banners"]                     # a missed pass forgets nothing
    fold_banners(stb, [{"session": "q", "pane": "working"}], 1800)
    assert stb["banners"] == {}                      # a new turn does
    stb = st0()
    fold_banners(stb, [row()], 1000)
    fold_banners(stb, [], 1000 + 8 * 86400 - 1)
    assert "q" in stb["banners"]
    fold_banners(stb, [], 1000 + 8 * 86400)
    assert stb["banners"] == {}                      # or 8 days unseen
    # the re-critic's flicker: limited until 5000, back, one pass without
    # the banner, then the same banner read again as "tomorrow": cleared
    stb = st0()
    fold_banners(stb, [row()], 1000)
    fold_banners(stb, [{"session": "q", "pane": "unknown"}], 5100)
    rr = fold_banners(stb, [dict(row(), banner_at=5000 + 86400)], 5200)[0]
    assert rr.get("cleared"), rr
    # whole: a quiet lane keeps a time-only banner past its reset; the account
    # comes back and is not limited again by the same banner
    stb = st0()
    cq = cfg(("q",))
    for t in (1000, 2000):
        plan(fold_banners(stb, [row(), S("a", "ultra")], t), cq, stb, t)
    assert "max" in stb["limited"]
    for t in (5001, 6000, 90000):
        rs = fold_banners(stb, [dict(row(), banner_at=t + 86400), S("a", "ultra")], t)
        plan(rs, cq, stb, t)
        assert "max" not in stb["limited"], (t, stb)
    # an episode belongs to its account: the lane moved, a new banner on the
    # new account is a new episode with its own reset (third critic, 1)
    stb = st0()
    fold_banners(stb, [row()], 1000)
    rn = fold_banners(stb, [dict(row(), account="ultra", banner_at=7000)], 2000)[0]
    assert rn["limited_ts"] == 2000 and rn["reset_at"] == 7000, rn
    # the limit menu hides the footer (third critic, 3): held unless the
    # owner set move_menu_lanes, and always held with shells under claude
    cm0 = dict(cfg(("x",)), default="ultra")
    um = {"session": "x", "account": UNKNOWN, "pane": LIMITED, "reset_at": 9e9,
          "busy": False, "limited_ts": 500, "menu": True}
    p = plan([um], cm0, st0(), 1000)
    assert p["move"] is None and "move_menu_lanes" in p["holds"][0]["reason"], p
    # the Overview view: codes, numbers and names only
    rv = [um, {"session": "bo", "account": "max", "pane": LIMITED, "reset_at": 7000,
               "menu": False, "busy": False},
          {"session": "q", "account": "ultra", "pane": IDLE, "busy": False},
          {"session": "z", "account": "max", "pane": LIMITED, "cleared": True, "busy": False}]
    stv = st0()
    pv = plan(rv, cm0, stv, 1000)
    v = view(rv, cm0, stv, {"ultra": {"seven_day": {"used": 40.4, "resets_at": 9}}}, pv, 1000)
    assert v["v"] == 1 and v["at"] == 1000, v
    L = {l["session"]: l for l in v["lanes"]}
    assert [l["session"] for l in v["lanes"]] == ["bo", "q", "x", "z"], v
    assert L["x"] == {"session": "x", "account": UNKNOWN, "limit": "limited",
                      "reset_at": int(9e9), "menu": True, "hold": "menu", "moving": False}, L
    assert L["bo"]["limit"] == "limited" and L["bo"]["reset_at"] == 7000, L
    assert not L["bo"]["menu"], L
    assert L["z"]["limit"] == "none" and L["z"]["reset_at"] is None, L     # a cleared banner
    assert L["q"] == {"session": "q", "account": "ultra", "limit": "none", "reset_at": None,
                      "menu": False, "hold": None, "moving": False}, L
    assert v["accounts"]["max"]["state"] == "limited" and v["accounts"]["max"]["reset_at"] == 7000, v
    assert v["accounts"]["ultra"] == {"state": "ok", "reset_at": None, "default": True,
                                      "five_hour": None,
                                      "seven_day": {"pct": 40, "reset_at": 9}}, v
    assert v["accounts"]["max"]["default"] is False, v
    assert _window({"used": 130, "resets_at": None}) == {"pct": 100, "reset_at": None}
    assert _window({"used": True}) is None and _window(None) is None
    assert _window({"used": float("nan"), "resets_at": 5}) is None
    nanu = [{"pane": "%1", "pid": 7, "ts": 1, "rate_limits": {
        "five_hour": {"used_percentage": 5, "resets_at": float("nan")},
        "seven_day": {"used_percentage": float("inf"), "resets_at": 9e9}}},
        {"pane": "%1", "pid": 7, "ts": 1, "rate_limits": {
            "five_hour": {"used_percentage": 5, "resets_at": float("inf")}}}]
    assert account_usage(nanu, {"%1": ("max", 7)}, 1000) == {}, account_usage(nanu, {"%1": ("max", 7)}, 1000)
    good = {"pane": "%1", "pid": 7, "ts": 1, "rate_limits": {
        "five_hour": {"used_percentage": 0, "resets_at": 5000}}}
    stm7 = {"%1": ("max", 7)}
    assert account_usage([good], stm7, 1000)["max"]["five_hour"]["used"] == 0.0
    def _w(**kw):
        return dict(good, rate_limits={"five_hour": dict(good["rate_limits"]["five_hour"], **kw)})
    for bad in (_w(used_percentage=10 ** 400), _w(used_percentage=-1), _w(used_percentage=1001),
                _w(resets_at=1e20), _w(resets_at=10 ** 400),
                dict(good, pane=["%1"]), dict(good, pane="%x"), dict(good, pid=True),
                dict(good, pid="7"), dict(good, ts=None), dict(good, ts=float("nan")),
                dict(good, ts=1e20), "junk", None):
        assert account_usage([bad], stm7, 1000) == {}, bad
    assert _fmt(1e20) == "reset time unreadable" and _fmt(float("nan")) == "reset time unreadable"
    assert _window({"used": 5, "resets_at": float("inf")}) == {"pct": 5, "reset_at": None}
    # names: labels only, never an address
    bad = [dict(rv[2], session="you@example.com"), dict(rv[2], session="Q"),
           dict(rv[2], session="ok-lane", account="me@example.com")]
    vb = view(bad, dict(cm0, weights=dict(cm0["weights"], **{"x@y": 1})), st0(), {},
              {"holds": [], "move": None}, 1000)
    assert [l["session"] for l in vb["lanes"]] == ["ok-lane"], vb
    assert vb["lanes"][0]["account"] == UNKNOWN and "x@y" not in vb["accounts"], vb
    assert "@" not in json.dumps(vb), vb
    assert set(v["accounts"]) == set(cm0["weights"]), v
    vn = view([rv[2]], cm0, st0(), {}, {"holds": [], "move": None}, 1000)
    assert vn["accounts"]["max"]["state"] == "unknown", vn               # no evidence: not ok
    stn = st0()
    stn["near"] = {"ultra": {"seven_day": 5000}}
    vn = view([rv[2]], cm0, stn, {}, {"holds": [], "move": None}, 1000)
    assert vn["accounts"]["ultra"]["state"] == "near" and vn["accounts"]["ultra"]["reset_at"] == 5000, vn
    stn["near"] = {"ultra": {"seven_day": 500}}                           # past: over
    assert view([rv[2]], cm0, stn, {}, {"holds": [], "move": None}, 1000)["accounts"]["ultra"]["state"] == "ok"
    stl = st0()
    stl["limited"] = {"ultra": {"since": 1, "until": 8000}}
    vl = view([rv[2]], cm0, stl, {}, {"holds": [], "move": None}, 1000)
    assert vl["accounts"]["ultra"] == dict(vl["accounts"]["ultra"], state="limited", reset_at=8000), vl
    vm = view([rv[2]], cm0, st0(), {}, {"holds": [], "move": {"session": "q"}}, 1000)
    assert vm["lanes"][0]["moving"] is True, vm
    assert hold_code("held: relaunch failed: rc 2: /home/you secret") == "held"
    assert hold_code("something new") == "other" and hold_code(None) == "other"
    blob = json.dumps(view(rv, cm0, stv, {}, {"holds": [{"session": "bo",
                      "reason": "held: relaunch failed: /secret/path"}], "move": None}, 1000))
    assert "secret" not in blob and '"hold": "held"' in blob, blob
    # the Conductor's ruling: a menu lane is flagged ONCE, by name, not moved
    stm = st0()
    p = plan([um], cm0, stm, 1000)
    assert p["move"] is None and [n["key"] for n in p["notices"]] == ["menu:" + um["session"]], p
    assert um["session"] in p["notices"][0]["text"] and "option 1" in p["notices"][0]["text"]
    p = plan([um], cm0, stm, 1100)
    assert not [n for n in p["notices"] if n["key"].startswith("menu:")], p     # once
    for gap in ([], [dict(um, pane="dialog", menu=False, readable=False)]):   # a flicker
        plan(gap, cm0, stm, 1150)
        p = plan([um], cm0, stm, 1160)
        assert not [n for n in p["notices"] if n["key"].startswith("menu:")], (gap, p)
    p = plan([dict(um, cleared=True)], cm0, st0(), 1000)                        # stale banner
    assert not [n for n in p["notices"] if n["key"].startswith("menu:")], p
    plan([dict(um, menu=False, pane=IDLE)], cm0, stm, 1200)                     # menu gone
    p = plan([um], cm0, stm, 1300)
    assert [n["key"] for n in p["notices"]] == ["menu:" + um["session"]], p     # new episode
    p = plan([um], dict(cm0, move_menu_lanes=True), st0(), 1000)
    assert not [n for n in p["notices"] if n["key"].startswith("menu:")], p
    p = plan([dict(um, busy=True)], dict(cm0, move_menu_lanes=True), st0(), 1000)
    assert p["move"] is None and not [n for n in p["notices"] if n["key"].startswith("menu:")], p
    # a draft typed under a banner (not the menu) holds a limited lane
    p = plan([dict(um, menu=False, draft=True)], cm0, st0(), 1000)
    assert p["move"] is None and p["holds"][0]["reason"] == "the composer is not empty", p
    p = plan([um], dict(cm0, movable=Movable(set(), set())), st0(), 1000)
    assert not [n for n in p["notices"] if n["key"].startswith("menu:")], p     # not movable
    p = plan([um], dict(cm0, movable=Movable({"*"}, {"x"})), st0(), 1000)
    assert not [n for n in p["notices"] if n["key"].startswith("menu:")], p     # never_move
    assert plan([um], dict(cm0, move_menu_lanes=True), st0(), 1000)["move"]["session"] == "x"
    p = plan([dict(um, menu_shells=True)], dict(cm0, move_menu_lanes=True), st0(), 1000)
    assert p["move"] is None and "shell processes" in p["holds"][0]["reason"], p
    p = plan([S("a", "ultra"), S("b", "ultra"), dict(S("d", "ultra"), draft=True)],
             cfg(("a", "b", "d")), st0(), 1000)
    assert p["move"]["session"] != "d", p
    p = plan([S("a", "ultra"), S("b", "ultra"), dict(S("d", "ultra"), draft=True)],
             cfg(("d",)), st0(), 1000)
    assert p["move"] is None, p                      # the only movable lane has a draft
    p = plan([dict(um, menu=False, menu_shells=True)], cm0, st0(), 1000)
    assert p["move"] is None and "shell processes" in p["holds"][0]["reason"], p
    stx = st0()
    plan([um], dict(cm0, move_menu_lanes=True), stx, 1000)
    assert "_move_menu" in stx and "_move_menu" not in json.dumps(
        {k: v for k, v in stx.items() if not k.startswith("_")})
    tb2 = {"accounts": {"ultra": {"weight": 2}, "max": {"weight": 1}}}
    assert parse_config(tb2)[0]["move_menu_lanes"] is False
    assert parse_config(dict(tb2, move_menu_lanes=True))[0]["move_menu_lanes"] is True
    assert parse_config(dict(tb2, move_menu_lanes=1))[0] is None
    kids = {1: [2], 2: [3, 4], 4: [5]}.get
    cms = {2: "claude", 3: "node", 4: "npm", 5: "bash"}.get
    assert has_shell_below(2, kids, cms) is True
    assert has_shell_below(2, {2: [3]}.get, cms) is False
    # a skipped session sits out, and the next candidate is planned past it
    sts = st0()
    sts["skipped"] = {"x": {"at": 990, "why": "conversation id unknown"}}
    p = plan([dict(um, menu=False), dict(um, session="y", menu=False)],
             dict(cm0, movable=Movable(["x", "y"])), sts, 1000)
    assert p["move"]["session"] == "y", p
    plan([], cm0, sts, 990 + SKIP_COOLDOWN)
    assert sts["skipped"] == {}
    # rule 0 prefers headroom: a near default is passed over
    c0n = dict(cfg(("x",)), default="ultra")
    stn = st0()
    useN = {"ultra": {"five_hour": {"used": 99, "resets_at": 9e9, "pane": "%1", "ts": 1}}}
    pn = plan([{"session": "x", "account": UNKNOWN, "pane": LIMITED, "reset_at": 9e9,
                "busy": False, "limited_ts": 500}], c0n, stn, 1000, useN)
    assert pn["move"]["to"] == "max", pn
    # B3: a limited pane, 2026-11-10, verbatim
    assert bg_waiting(["  ⏵⏵ bypass permissions on · 4 shells · ← 1 agent"])
    assert bg_waiting(["✻ Baked for 2h 57m 49s · done 5:55 PM · 4 shells still running"])
    assert bg_waiting(["  ⏵⏵ accept edits on · 1 shell"])
    assert bg_waiting(["  ⏵⏵ accept edits on · 1 bash"])
    # the fourth critic's live frame (brainstem:0.0, 77 columns), verbatim
    assert bg_waiting(["✻ Brewed for 54s · done 6:58 PM · 2 monitors still running"])
    assert bg_waiting(["  ⏵⏵ bypass permissions on · install gh for PR status · 2 monitors · ← 2 a…"])
    assert bg_waiting(["  ⏵⏵ bypass permissions on · ← 2 a…"])
    assert bg_waiting(["  ← 2 a…"]) and bg_waiting(["  ← 3 workflows"])
    assert bg_waiting(["✻ Baked for 1m · done 6:58 PM, a monitor is still running"])
    assert bg_waiting(["  ⏵⏵ bypass permissions on · install gh for PR status · 3 widg…"])
    assert bg_waiting(["  ⏵⏵ bypass permissions on · install gh for PR st…"])   # cut: unreadable
    assert bg_waiting(["✻ Baked for 1m · done 6:58 PM · 1 thing still running"])
    assert not bg_waiting(["  finished or dead, close it, and reply 'clear' (or say what's still running)."])
    assert not bg_waiting(["  ⏵⏵ bypass permissions on · install gh for PR status",
                           "✻ Brewed for 54s · done 6:58 PM", "  ⎿  Read 3 files"])
    assert bg_waiting(["  ⏵⏵ bypass permissions on · ← 2 agents"])
    assert bg_waiting(["· 1 background task"])
    assert not bg_waiting(["  ⏵⏵ bypass permissions on (shift+tab to cycle)",
                           "✻ Baked for 2m · done 5:55 PM", "❯ ",
                           "I ran 3 agents on it earlier."])
    fl6 = [S("a", "ultra"), S("b", "ultra"), S("c", "ultra"), S("d", "ultra")]
    assert plan(fl6, cfg(), st0(), 1000)["move"]["session"] == "a"           # control
    fl6[0]["bg_wait"] = True
    assert plan(fl6, cfg(), st0(), 1000)["move"]["session"] == "b"
    for x in fl6:
        x["bg_wait"] = True
    assert plan(fl6, cfg(), st0(), 1000)["move"] is None
    st = st0()
    st["limited"]["max"] = {"since": 900, "until": 9000}
    p = plan([S("a", "ultra"), dict(S("c", "max", LIMITED, 9000), bg_wait=True)], cfg(), st, 1000)
    assert p["move"] is None and p["holds"][0]["reason"].startswith("background"), p

    # --- lap 2 critic: each of these survived a mutation before ---------------
    # F3: a pid NOT FOUND is not "no claude": held, relaunch never called
    st, calls = st0(), []
    r = execute(mv, st, None, lambda s, p: calls.append("stop"), lambda p: False,
                lambda s, a: calls.append("relaunch") or ("ok", ""))
    assert r == ("held", "old claude pid unknown") and calls == [], (r, calls)
    # a lane that started working after the plan: skipped, untouched, not held
    st, calls = st0(), []
    r = execute(mv, st, 42, lambda s, p: calls.append("stop"), lambda p: False,
                lambda s, a: calls.append("relaunch") or ("ok", ""),
                recheck=lambda s: "pane is working")
    assert r == ("skipped", "pane is working") and calls == [] and not st["held"], r
    # a held move is said ONCE, and again after it is cleared and re-held
    st = st0()
    st["held"]["c"] = "relaunch blocked: x"
    p = plan([S("a", "ultra")], cfg(), st, 1000)
    assert [n["key"] for n in p["notices"]] == ["held:c"], p
    assert not plan([S("a", "ultra")], cfg(), st, 1001)["notices"]
    assert clear_hold(st, "c") and not st["held"]
    st["held"]["c"] = "relaunch blocked: y"
    assert plan([S("a", "ultra")], cfg(), st, 1002)["notices"]

    # strict improvement: 1:1 with 3 sessions settles, never oscillates
    W11 = {"u": 1, "m": 1}
    fl = [S(n, "u") for n in "abc"]
    st, moves = st0(), 0
    for _ in range(10):
        p = plan(fl, {"weights": W11, "movable": {"a", "b", "c"}}, st, 1000)
        if not p["move"]:
            break
        moves += 1
        next(x for x in fl if x["session"] == p["move"]["session"])["account"] = p["move"]["to"]
    assert moves == 1 and counts(fl, W11) in ({"u": 2, "m": 1}, {"u": 1, "m": 2}), (moves, fl)

    # mixed stated/unstated on one account: unstated wins (no guess)
    st = st0()
    plan([S("c", "max", LIMITED, 5000), S("d", "max", LIMITED, None)], cfg(), st, 1000)
    assert st["limited"]["max"]["until"] is None, st
    # two stated times: the LATEST is when it is surely back
    st = st0()
    plan([S("c", "max", LIMITED, 5000), S("d", "max", LIMITED, 7000)], cfg(), st, 1000)
    assert st["limited"]["max"]["until"] == 7000, st
    plan([S("c", "max", LIMITED, 9000)], cfg(), st, 1100)
    assert st["limited"]["max"]["until"] == 9000, st
    # R1 (review on ecac507), its probe: a HELD lane keeps its banner and its
    # line keeps saying reset T after T passes. The account must still come
    # back at T, say nothing false, and stay back.
    T = 10000
    held = lambda: [S("conductor", "ultra", LIMITED, T, lts=9000),  # noqa: E731
                    S("t1", "max"), S("operator-b", "max")]
    st = st0()
    plan(held(), cfg(("t1", "operator-b")), st, T - 60)
    assert st["limited"]["ultra"]["until"] == T, st
    p = plan(held(), cfg(("t1", "operator-b")), st, T + 60)
    assert p["back"] == ["ultra"] and "ultra" not in st["limited"], (p, st)
    assert not any("no reset time" in n["text"] for n in p["notices"]), p
    p = plan(held(), cfg(("t1", "operator-b")), st, T + 86400)
    assert "ultra" not in st["limited"] and not p["notices"] and not p["back"], (p, st)
    # ...her control: the pane clears after T
    st = st0()
    plan(held(), cfg(("t1", "operator-b")), st, T - 60)
    p = plan([S("conductor", "ultra"), S("t1", "max"), S("operator-b", "max")],
             cfg(("t1", "operator-b")), st, T + 60)
    assert p["back"] == ["ultra"], p
    # a NEW line after it came back is a new episode, and limits it again
    st = st0()
    plan(held(), cfg(("t1", "operator-b")), st, T - 60)
    plan(held(), cfg(("t1", "operator-b")), st, T + 60)
    plan([S("conductor", "ultra", LIMITED, T + 9000, lts=T + 100),
          S("t1", "max"), S("operator-b", "max")], cfg(("t1", "operator-b")), st, T + 120)
    assert st["limited"]["ultra"]["until"] == T + 9000, st
    # a reset_at EARLIER than its own line: S1's "already passed today"
    # (stemd restarted after a time-only reset passed, its 6h guard). It is
    # a stated time, so the account is due back at once, with no false
    # "not stated" notice, and the same line does not reopen it
    st = st0()
    p = plan([S("a", "ultra"), S("c", "max", LIMITED, 400, lts=900)], cfg(), st, 1000)
    assert p["back"] == ["max"] and "max" not in st["limited"], (p, st)
    assert not any("no reset time" in n["text"] for n in p["notices"]), p
    p = plan([S("a", "ultra"), S("c", "max", LIMITED, 400, lts=900)], cfg(), st, 1060)
    assert not p["back"] and "max" not in st["limited"], (p, st)
    # a pane the daemon reads limited before its line lands is not counted yet
    st = st0()
    plan([S("a", "ultra"), S("c", "max", LIMITED, 5000, lts=None)], cfg(), st, 1000)
    assert st["limited"] == {}, st

    # an unstated limit comes back on evidence: a turn running on the account
    st = st0()
    p = plan([S("a", "ultra"), S("z", "max", LIMITED, None)], cfg(), st, 1000)
    assert any(n["key"] == "no-reset:max" for n in p["notices"]), p
    p = plan([S("a", "ultra"), S("z", "max", "working")], cfg(), st, 2000)
    assert p["back"] == ["max"] and "max" not in st["limited"], (p, st)
    # R2 (review on 3943d10): never a move onto the session's OWN account.
    # A: x is limited on ultra and still there after ultra is due back
    T2 = 10000
    xs = lambda acct="ultra", lts=9000: [S("x", acct, LIMITED, T2, lts=lts),  # noqa: E731
                                         S("t1", "max"), S("operator-b", "max")]
    sr = st0()
    p = plan(xs(), cfg(("x",)), sr, T2 - 60)
    assert p["move"] == {"session": "x", "from": "ultra", "to": "max",
                         "why": "out of usage"}, p
    p = plan(xs(), cfg(("x",)), sr, T2 + 60)       # the move never ran
    assert p["back"] == ["ultra"], p
    assert p["move"] is None or p["move"]["to"] != p["move"]["from"], p
    assert not any(h["session"] == "x" for h in p["holds"]), p   # not stuck
    # B: banner up, no usage-limited line yet: wait for the line, no move
    sr = st0()
    p = plan(xs(lts=None), cfg(("x",)), sr, 1000)
    assert p["move"] is None and sr["limited"] == {}, (p, sr)
    # M2 (review on a415f30): a destination shows no banner, even pre-line.
    # ultra is out of balance (operator-b idle on max, 2:1 wants her on ultra) but
    # w on ultra shows a banner with no line yet: no switch-back onto ultra
    m2 = [S("w", "ultra", LIMITED, None, lts=None), S("operator-b", "max"), S("t1", "max")]
    p = plan(m2, cfg(("operator-b", "t1")), st0(), 1000)
    assert p["move"] is None, p
    # control: without the banner, operator-b goes max -> ultra
    m2[0]["pane"] = IDLE
    p = plan(m2, cfg(("operator-b", "t1")), st0(), 1000)
    assert p["move"] and p["move"]["to"] == "ultra", p
    # out of usage never targets a pre-line banner account either: three
    # accounts, x out on a1, a2 shows a pre-line banner, so x goes to a3
    p = plan([S("x", "a1", LIMITED, 9000), S("v", "a2", LIMITED, None, lts=None)],
             {"weights": {"a1": 1, "a2": 5, "a3": 1}, "movable": {"x"}}, st0(), 1000)
    assert p["move"] and p["move"]["to"] == "a3", p
    # every planned move, anywhere in this selftest's shapes, has to != from
    for fl in (xs(), xs(lts=None), [S("c", "max", LIMITED, 5000), S("a", "ultra")]):
        for now in (1000, T2 - 60, T2 + 60):
            m = plan(fl, cfg(("x", "c", "a")), st0(), now)["move"]
            assert m is None or m["to"] != m["from"], (fl, now, m)
    # S1's contract, corrected (brainstem, after review): a banner outliving
    # its time is NOT a re-limit. Stated reset T passes with the banner up ->
    # due back, and it stays back while the old line is all there is; at
    # T + 5 min S1 writes usage-cleared, and a pane still showing the stale
    # banner is then idle: a destination again. Only a NEW banner text/time
    # writes a fresh usage-limited line, and that re-limits.
    sc = st0()
    ys = lambda r, lts, cleared=False: [  # noqa: E731
        dict(S("y", "max", LIMITED, r, lts=lts), cleared=cleared),
        S("a", "ultra"), S("b", "ultra"), S("c", "ultra"), S("d", "ultra")]
    plan(ys(5000, 900), cfg(("a", "b", "c", "d")), sc, 1000)
    assert sc["limited"]["max"]["until"] == 5000, sc
    p = plan(ys(5000, 900), cfg(("a", "b", "c", "d")), sc, 5060)
    assert p["back"] == ["max"] and p["move"] is None, p   # banner still up
    p = plan(ys(5000, 900), cfg(("a", "b", "c", "d")), sc, 5200)
    assert "max" not in sc["limited"] and not p["notices"] and p["move"] is None, p
    # cleared: the stale banner no longer bars max as a destination
    p = plan(ys(None, None, cleared=True), cfg(("a", "b", "c", "d")), sc, 5310)
    assert p["move"] and p["move"]["to"] == "max", p
    # a new banner time is a fresh line: limited again, until the new time
    plan(ys(9000, 6000), cfg(("a", "b", "c", "d")), sc, 6010)
    assert sc["limited"]["max"]["until"] == 9000, sc
    # a working pane does not outweigh a FRESH line saying another pane on
    # the same account is limited right now
    st2 = st0()
    plan([S("a", "ultra"), S("z", "max", LIMITED, None)], cfg(), st2, 1000)
    p = plan([S("a", "ultra"), S("z", "max", LIMITED, None, lts=1500),
              S("w", "max", "working")], cfg(), st2, 2000)
    assert "max" in st2["limited"] and not p["back"], (p, st2)
    # ...and a new unstated episode is said again
    p = plan([S("a", "ultra"), S("z", "max", LIMITED, None, lts=2900)], cfg(), st, 3000)
    assert any(n["key"] == "no-reset:max" for n in p["notices"]), p
    # a human's override lifts it too
    assert clear_limit(st, "max") and "max" not in st["limited"]

    # three accounts: switch-back never moves INTO a limited account, and a
    # held limited session does not block rebalancing the others
    W3 = {"a1": 1, "a2": 1, "a3": 1}
    c3 = {"weights": W3, "movable": {"p", "q", "r", "s"}}
    fl = [S("p", "a1"), S("q", "a1"), S("r", "a1"), S("s", "a1"),
          S("x", "a3", LIMITED, 9000)]           # x is not movable
    p = plan(fl, c3, st0(), 1000)
    assert p["move"] and p["move"]["to"] == "a2", p
    assert {"session": "x", "reason": "not movable (not in accounts.json movable)"} \
        in p["holds"], p
    # the limited account is the one furthest below its share (its sessions
    # moved away earlier): nothing may be switched back onto it
    st = st0()
    st["limited"]["a3"] = {"since": 900, "until": 9000}
    fl = [S("p", "a1"), S("q", "a1"), S("r", "a1"), S("s", "a1"),
          S("t", "a2"), S("u", "a2")]
    c3["movable"] |= {"t", "u"}
    p = plan(fl, c3, st, 1000)
    assert p["move"] is None or p["move"]["to"] != "a3", p
    _selftest_dirs()
    _selftest_usage()
    _selftest_trust()
    return True


def _selftest_trust():
    import shutil
    import stat as S
    import tempfile
    src = {"hasCompletedOnboarding": True, "oauthAccount": {"emailAddress": "SECRET"},
           "userID": "SECRET-ID", "lastOnboardingVersion": "2.1.322",
           "remoteDialogSeen": True, "cachedGrowthBookFeatures": {"x": "SECRET"},
           "hasSeenTasksHint": {"nested": "SECRET"},
           "projects": {"/w/a": {"hasTrustDialogAccepted": True, "history": ["SECRET"]},
                        "/w/b": {"hasTrustDialogAccepted": False},
                        "/w/c": {"allowedTools": ["x"]},
                        "rel/d": {"hasTrustDialogAccepted": True},
                        "/w/e": "junk"}}
    dst = {"oauthAccount": {"emailAddress": "B-ONLY"}, "projects": {
        "/w/z": {"hasTrustDialogAccepted": True, "mine": 1}, "/w/a": {"mine": 2}}}
    new, n = sync_trust(src, dst)
    assert n == 3, (n, new)
    assert new["hasCompletedOnboarding"] is True
    assert new["lastOnboardingVersion"] == "2.1.322" and "remoteDialogSeen" not in new  # N2
    assert "hasSeenTasksHint" not in new                                # non-scalar: skipped
    assert "cachedGrowthBookFeatures" not in new and "userID" not in new
    assert new["oauthAccount"] == {"emailAddress": "B-ONLY"}           # identity untouched
    assert new["projects"]["/w/a"] == {"mine": 2, "hasTrustDialogAccepted": True}
    assert new["projects"]["/w/z"] == {"hasTrustDialogAccepted": True, "mine": 1}
    assert "/w/b" not in new["projects"] and "/w/c" not in new["projects"]
    assert "rel/d" not in new["projects"] and "/w/e" not in new["projects"]
    assert "SECRET" not in json.dumps(new), new                         # nothing else copied
    assert dst["projects"]["/w/a"] == {"mine": 2}                       # input not mutated
    assert sync_trust(src, new) == (new, 0)                              # idempotent
    # a False in the source never removes a grant the target has
    new2, n2 = sync_trust({"projects": {"/w/z": {"hasTrustDialogAccepted": False}},
                           "hasCompletedOnboarding": False}, new)
    assert n2 == 0 and new2["projects"]["/w/z"]["hasTrustDialogAccepted"] is True
    assert sync_trust("junk", dst) == (dst, 0)
    n3, c3 = sync_trust({"lastOnboardingVersion": "2.2.0"}, new)
    assert c3 == 1 and n3["lastOnboardingVersion"] == "2.2.0"
    assert "projects" not in sync_trust({"projects": {}}, {})[0]
    # files
    tmp = tempfile.mkdtemp(prefix="stem-accounts-trust-")
    _real = globals()["sync_trust_files"]

    def stf(sp_, b_, dry_run=False, in_use=lambda d: False):
        return _real(sp_, b_, dry_run=dry_run, in_use=in_use)
    try:
        sp, b = os.path.join(tmp, "src.json"), os.path.join(tmp, "b")
        os.makedirs(b)
        with open(sp, "w") as f:
            json.dump(src, f)
        assert "log in there first" in stf(sp, b)[1]
        assert not os.path.exists(os.path.join(b, ".claude.json"))      # never created
        fd = os.open(os.path.join(b, ".claude.json"), os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(dst, f)
        # Windows: _read_state's check is STRICT owner-only, and a temp dir's inherited ACL (an
        # unresolved SID's Modify) refuses both files before any case here (re-measure 11). restrict()
        # protects each parent first, inheritably, so the target's swap-in tmp is born owner-only too.
        import _stem_winacl as WACL
        WACL.fixture_owner_only(sp)
        WACL.fixture_owner_only(os.path.join(b, ".claude.json"))
        assert stf(sp, b, dry_run=True) == (3, None)
        with open(os.path.join(b, ".claude.json")) as f:
            assert json.load(f) == dst                                   # dry run wrote nothing
        assert stf(sp, b) == (3, None)
        st = os.stat(os.path.join(b, ".claude.json"))
        assert os.name == "nt" or S.S_IMODE(st.st_mode) == 0o600, oct(st.st_mode)   # POSIX bits; nt reports 0o666
        with open(os.path.join(b, ".claude.json")) as f:
            assert json.load(f) == new
        assert stf(sp, b) == (0, None)
        assert sorted(os.listdir(b)) == [".claude.json"]                 # no tmp left
        with open(sp, "w") as f:
            f.write("not json")
        assert stf(sp, b)[1] == "source not JSON"
        assert stf(os.path.join(tmp, "none"), b)[1] == "source missing"
        with open(sp, "w") as f:
            json.dump(dict(src, lastOnboardingVersion="9.9"), f)
        # a claude running from the target: nothing read, nothing written
        busy = lambda d: True  # noqa: E731
        assert stf(sp, b, in_use=busy) == (0, "a claude is running from it")
        # ... or one starting between the read and the swap: no write, no tmp
        seq = iter((False, True))
        assert stf(sp, b, in_use=lambda d: next(seq)) == \
            (0, "a claude started from it")
        assert sorted(os.listdir(b)) == [".claude.json"]
        with open(os.path.join(b, ".claude.json")) as f:
            assert json.load(f)["lastOnboardingVersion"] != "9.9"
        # a linked target or source is never followed; a hard link is refused
        idle = lambda d: False  # noqa: E731
        real = os.path.join(tmp, "real.json")
        os.rename(os.path.join(b, ".claude.json"), real)

        def _symlink_or_skip(src_, dst_):
            # Windows without Developer Mode cannot plant a symlink (WinError 1314): skip that case by name
            try:
                os.symlink(src_, dst_)
                return True
            except OSError as e:
                if os.name == "nt" and getattr(e, "winerror", None) == WINERROR_PRIVILEGE_NOT_HELD:
                    print("_stem_accounts selftest: SKIPPED a symlink case (no symlink privilege)")
                    return False
                raise
        if _symlink_or_skip(real, os.path.join(b, ".claude.json")):
            assert stf(sp, b, in_use=idle)[1] == "target unopenable (a link)"
            # ... and the same refusal when the folder is reached THROUGH a symlinked parent, as
            # every path under /tmp or /var is on macOS (/tmp -> /private/tmp): the link inside the
            # folder is refused either way, by its errno name (ELOOP is 40 on Linux, 62 on macOS)
            bl = os.path.join(tmp, "b-via-link")
            if _symlink_or_skip(b, bl):
                assert stf(sp, bl, in_use=idle)[1] == "target unopenable (a link)"
                assert os.path.islink(os.path.join(b, ".claude.json"))          # never replaced
                os.unlink(bl)
            os.unlink(os.path.join(b, ".claude.json"))
        os.link(real, os.path.join(b, ".claude.json"))
        assert stf(sp, b, in_use=idle)[1] == "target not a plain file of ours"
        os.unlink(real)
        assert stf(sp, b, in_use=idle) == (1, None)
        ls = os.path.join(tmp, "src-link.json")
        if _symlink_or_skip(sp, ls):
            assert stf(ls, b, in_use=idle)[1] == "source unopenable (a link)"
            # problems never carry content or a path from the files
            for msg in (stf(ls, b, in_use=idle)[1],):
                assert "SECRET" not in msg and tmp not in msg
        # dir_in_use: names only; a live claude pid, not a dead one or a .key
        dd = os.path.join(tmp, "dflt")
        os.makedirs(os.path.join(dd, "sessions"))
        open(os.path.join(dd, "sessions", "501.json"), "w").close()
        diu = lambda d, **k: dir_in_use(d, default=dd, **dict({"pids": []}, **k))  # noqa: E731
        assert diu(b) is False                                           # no sessions/
        # N1 observed false: a live claude with no record in the default
        # folder may be running from b, so b is in use
        assert diu(b, pids=[501]) is False
        assert diu(b, pids=[501, 502]) is True
        assert dir_in_use(dd, default=dd, pids=[502]) is False           # not for the default
        os.makedirs(os.path.join(b, "sessions"))
        for n in ("77.json", "88.json", "99.abc.key", "x.json"):
            open(os.path.join(b, "sessions", n), "w").close()
        cm = {77: None, 88: "bash", 99: "claude"}
        assert diu(b, comm=cm.get) is False
        cm[77] = "2.1.322"
        assert diu(b, comm=cm.get) is True
        cm[77], cm[88] = None, "claude"
        assert diu(b, comm=cm.get) is True
        os.chmod(os.path.join(b, "sessions"), 0)
        if getattr(os, "getuid", lambda: 0)() != 0 and os.name != "nt":   # unreadable needs POSIX modes
            assert diu(b, comm=lambda p: None) is True                   # unreadable: in use
        os.chmod(os.path.join(b, "sessions"), 0o700)
        me = live_claude_pids()
        assert all(isinstance(x, int) for x in me)
        # the move gate: first-run done and the folder (or one above) trusted
        assert trust_problem(b, "/w/a") is None
        assert trust_problem(b, "/w/a/") is None
        assert trust_problem(b, "/w/a/sub/deeper") is not None           # N3: exact folder only
        assert trust_problem(b, "/w/a/sub") is not None
        assert trust_problem(b, "/w/b") == "target account has not trusted this folder yet"
        assert trust_problem(b, "/w") is not None and trust_problem(b, "rel") is not None
        assert trust_problem(b, None) is not None
        assert trusted({"projects": {"/w/a": {"hasTrustDialogAccepted": True}}}, "/w/a") is False
        assert trusted({"hasCompletedOnboarding": True, "lastOnboardingVersion": "2.1",
                        "projects": {"/x/y": {"hasTrustDialogAccepted": True}}}, "/x/y") is True
        assert trusted({"hasCompletedOnboarding": True, "lastOnboardingVersion": "2.1",
                        "projects": {"/": {"hasTrustDialogAccepted": True}}}, "/x/y") is False
        assert trusted({"hasCompletedOnboarding": True,
                        "projects": {"/": {"hasTrustDialogAccepted": True}}}, "/x/y") is False
        assert "missing" in trust_problem(os.path.join(tmp, "nowhere"), "/w/a")
    finally:
        shutil.rmtree(tmp)


def _selftest_usage():
    def smp(pane, pid, ts, f=None, s7=None):
        rl = {}
        if f:
            rl["five_hour"] = {"used_percentage": f[0], "resets_at": f[1]}
        if s7:
            rl["seven_day"] = {"used_percentage": s7[0], "resets_at": s7[1]}
        return {"pane": pane, "pid": pid, "ts": ts, "rate_limits": rl}
    stamps = {"%1": ("max", 101), "%2": ("max", 102), "%3": ("ultra", 103)}
    got = account_usage([
        smp("%1", 101, 500, (40, 9000), (80, 90000)),
        smp("%2", 102, 600, (45, 9000)),             # newer: wins five_hour only
        smp("%3", 103, 550, (10, 9000), (20, 90000)),
        smp("%3", 999, 700, (99, 9000)),             # stale pid: not credited (G2)
        smp("%4", 104, 800, (99, 9000)),             # unstamped pane: dropped
        smp("%2", 102, 650, (60, 900)),              # window already over: dropped
        "junk", {"pane": "%1", "pid": 101, "ts": 1, "rate_limits": "x"},
    ], stamps, 1000)
    assert got["max"]["five_hour"]["used"] == 45.0 and got["max"]["five_hour"]["pane"] == "%2", got
    assert got["max"]["seven_day"]["used"] == 80.0, got
    assert got["ultra"]["five_hour"]["used"] == 10.0, got
    assert set(got) == {"max", "ultra"}, got
    assert account_usage([], stamps, 0) == {}

    # U3: near accounts
    U = lambda f=None, w=None: {k: v for k, v in (  # noqa: E731
        ("five_hour", f and {"used": f[0], "resets_at": f[1], "pane": "%1", "ts": 1}),
        ("seven_day", w and {"used": w[0], "resets_at": w[1], "pane": "%1", "ts": 1}))
        if v}
    assert near_accounts({"max": U((85, 5000)), "ultra": U((84.9, 5000), (94.9, 9e5))}) \
        == {"max": 5000}
    assert near_accounts({"max": U((10, 5000), (95, 9e5))}) == {"max": 9e5}
    assert near_accounts({"max": U((95, 5000), (99, 90000))}) == {"max": 90000}
    assert near_accounts({"max": U((50, 5000))}, {"five_hour": 40, "seven_day": 97}) \
        == {"max": 5000}
    assert near_accounts(None) == {}
    # config: near thresholds parsed, bad ones refused
    base = {"accounts": {"ultra": {"weight": 2}, "max": {"weight": 1}}}
    assert parse_config(base)[0]["near"] == NEAR_DEFAULT
    assert parse_config(base)[0]["relaunch"] == os.path.expanduser(RELAUNCH_DEFAULT)
    assert parse_config(dict(base, relaunch="/x/restore.sh"))[0]["relaunch"] == "/x/restore.sh"
    assert parse_config(dict(base, relaunch="restore.sh"))[0] is None
    assert parse_config(dict(base, relaunch=3))[0] is None
    assert parse_config(dict(base, near={"five_hour": 80}))[0]["near"]["five_hour"] == 80.0
    assert parse_config(dict(base, near={"five_hour_pct": 80, "seven_day_pct": 90}))[0]["near"] \
        == {"five_hour": 80.0, "seven_day": 90.0}
    for bad in ({"five_hour": 0}, {"five_hour": 101}, {"daily": 50}, {"five_hour": "80"},
                {"five_hour": True}, [80], {"five_hour": 80, "five_hour_pct": 70},
                {"daily_pct": 5}):
        assert parse_config(dict(base, near=bad))[0] is None, bad

    W = {"ultra": 2, "max": 1}
    cfg = {"weights": W, "movable": {"a", "b", "c", "x"}, "near": dict(NEAR_DEFAULT)}

    def S(name, acct, pane=IDLE, busy=False):
        return {"session": name, "account": acct, "pane": pane, "reset_at": None,
                "busy": busy, "limited_ts": 500 if pane == LIMITED else None}

    def st0():
        return {"limited": {}, "held": {}, "said": [], "back_at": {}}
    fl = [S("a", "ultra"), S("b", "ultra"), S("c", "max")]   # balanced 2:1
    # no usage: nothing moves (count-only plan unchanged)
    assert plan(fl, cfg, st0(), 1000)["move"] is None
    assert plan(fl, cfg, st0(), 1000, {})["move"] is None
    # max near its 5h line: its idle session moves to ultra BEFORE the limit
    st = st0()
    p = plan(fl, cfg, st, 1000, {"max": U((92, 5000))})
    assert p["move"] == {"session": "c", "from": "max", "to": "ultra",
                         "why": "near its limit"}, p
    assert [n["key"] for n in p["notices"]] == ["near:max"], p
    # said once
    assert not plan(fl, cfg, st, 1001, {"max": U((92, 5000))})["notices"]
    # no sample (its lane moved off): still near, still said once (no repeat)
    assert not plan(fl, cfg, st, 1002, {})["notices"]
    assert st["near"] == {"max": {"five_hour": 5000}}, st
    # a live sample under the line (the window turned over) ends it early
    assert not plan(fl, cfg, st, 1002, {"max": U((10, 9000))})["notices"]
    assert st["near"] == {}, st
    assert [n["key"] for n in plan(fl, cfg, st, 1003, {"max": U((92, 9000))})["notices"]] \
        == ["near:max"]
    # a busy or working session on the near account is left alone
    assert plan([S("a", "ultra"), S("b", "ultra"), S("c", "max", busy=True)], cfg,
                st0(), 1000, {"max": U((92, 5000))})["move"] is None
    assert plan([S("a", "ultra"), S("b", "ultra"), S("c", "max", pane="working")], cfg,
                st0(), 1000, {"max": U((92, 5000))})["move"] is None
    # not movable: left alone
    c2 = dict(cfg, movable={"a", "b"})
    assert plan(fl, c2, st0(), 1000, {"max": U((92, 5000))})["move"] is None
    # both near: no churn
    p = plan(fl, cfg, st0(), 1000, {"max": U((92, 5000)), "ultra": U((95, 6000))})
    assert p["move"] is None, p
    # a near account is never a switch-back destination
    fl2 = [S("a", "ultra"), S("b", "ultra"), S("x", "ultra"), S("c", "ultra")]  # 4:0
    assert plan(fl2, cfg, st0(), 1000)["move"]["to"] == "max"            # control
    assert plan(fl2, cfg, st0(), 1000, {"max": U((92, 5000))})["move"] is None
    # ...and once its window resets (the sample's window is dropped), it is again
    assert plan(fl2, cfg, st0(), 1000, {})["move"]["to"] == "max"
    # THE HYSTERESIS, as the real join produces it (critic on e06fcd5): after
    # c moves off near max, max has no pane and so no sample; it must stay
    # out of switch-back until its window resets, then come back
    st = st0()
    fl3 = [S("a", "ultra"), S("b", "ultra"), S("c", "max")]
    p = plan(fl3, cfg, st, 1000, {"max": U((92, 5000))})
    assert p["move"]["session"] == "c", p
    fl3 = [S("a", "ultra"), S("b", "ultra"), S("c", "ultra")]
    for t in (1100, 2000, 4999):
        assert plan(fl3, cfg, st, t, {"ultra": U((20, 9000))})["move"] is None, t
    p = plan(fl3, cfg, st, 5000, {"ultra": U((20, 9000))})
    assert p["move"] and p["move"]["to"] == "max" and p["move"]["why"] == "restore the ratio", p
    # a sample that lacks the near window says nothing about it
    st = st0()
    plan(fl3, cfg, st, 1000, {"max": U(None, (96, 900000))})
    plan(fl3, cfg, st, 1001, {"max": U((10, 5000))})
    assert st["near"] == {"max": {"seven_day": 900000}}, st
    # exactly at a line is near; two windows past their lines -> the later
    st = st0()
    plan(fl3, cfg, st, 1000, {"max": U((85, 5000), (95, 900000))})
    assert st["near"] == {"max": {"five_hour": 5000, "seven_day": 900000}}, st
    assert remember_near(st, {}, None, 1001) == {"max": 900000}
    # the old {acct: until} state format is dropped, not a crash
    for u in ({"max": U((92, 5000))}, {"max": U((10, 5000))}, {}):
        old_st = {"near": {"max": 5000}}
        remember_near(old_st, u, None, 1000)
        assert all(isinstance(v, dict) for v in old_st["near"].values()), old_st
    st = st0()
    plan(fl3, cfg, st, 1000, {"max": U(None, (96, 900000))})
    plan(fl3, cfg, st, 1001, {"max": U((10, 5000))})
    # ...and that window's own sample under its line clears it
    plan(fl3, cfg, st, 1002, {"max": U(None, (5, 1500000))})
    assert st["near"] == {}, st
    # simulated passes, usage only from live panes: no move back while near
    st = st0()
    acct = {"a": "ultra", "b": "ultra", "c": "max"}
    moves = []
    for t in range(1000, 4900, 120):
        fl5 = [S(n, a) for n, a in sorted(acct.items())]
        use = {a: U((92, 5000)) if a == "max" else U((20, 9000)) for a in set(acct.values())}
        p = plan(fl5, cfg, st, t, use)
        if p["move"]:
            moves.append(p["move"]["session"])
            acct[p["move"]["session"]] = p["move"]["to"]
    assert moves == ["c"], moves
    # 1b goes only to headroom: two near accounts and one with room
    c3n = {"weights": {"a1": 1, "a2": 1, "a3": 1}, "movable": {"x"}, "near": dict(NEAR_DEFAULT)}
    p = plan([S("x", "a1"), S("y", "a3"), S("z", "a3")], c3n, st0(), 1000,
             {"a1": U((90, 5000)), "a2": U((90, 5000)), "a3": U((10, 5000))})
    assert p["move"] and p["move"]["to"] == "a3", p
    # limit_until: the exhausted window, not the latest window past a line
    assert limit_until(U((100, 4000), (97.5, 900000))) == 4000
    assert limit_until(U((100, 4000), (100, 900000))) == 900000
    # both exhausted: back only when the later one resets, whichever is fuller
    assert limit_until(U((100, 4000), (99.6, 900000))) == 900000
    assert limit_until(U((60, 4000), (99, 900000))) == 900000
    assert limit_until({}) is None
    # out of usage: prefer an account with headroom over one that is near
    W3 = {"a1": 1, "a2": 1, "a3": 1}
    c3 = {"weights": W3, "movable": {"x"}, "near": dict(NEAR_DEFAULT)}
    st = st0()
    st["limited"]["a1"] = {"since": 900, "until": 9000}
    fl4 = [S("x", "a1", LIMITED), S("y", "a2"), S("z", "a3"), S("w", "a3")]
    # by count alone a2 (fewest) would be picked; a2 is near, so a3
    assert plan(fl4, c3, dict(st, said=[]), 1000)["move"]["to"] == "a2"   # control
    st = st0()
    st["limited"]["a1"] = {"since": 900, "until": 9000}
    assert plan(fl4, c3, st, 1000, {"a2": U((95, 5000))})["move"]["to"] == "a3"
    # ...and falls back to a near account rather than stay stuck
    st = st0()
    st["limited"]["a1"] = {"since": 900, "until": 9000}
    assert plan(fl4, c3, st, 1000, {"a2": U((95, 5000)), "a3": U((95, 5000))}
                )["move"]["to"] in ("a2", "a3")
    # a limited account with no reset time takes it from its usage
    st = st0()
    st["limited"]["max"] = {"since": 900, "until": None}
    plan([S("a", "ultra"), S("c", "max", LIMITED)], cfg, st, 1000,
         {"max": U((100, 5000))})
    assert st["limited"]["max"]["until"] == 5000, st
    # ...but a stated one is not overwritten
    st = st0()
    st["limited"]["max"] = {"since": 900, "until": 4000}
    plan([S("a", "ultra"), dict(S("c", "max", LIMITED), reset_at=4000)], cfg, st, 1000,
         {"max": U((100, 5000))})
    assert st["limited"]["max"]["until"] == 4000, st
    # an account not in the config is ignored
    assert plan(fl, cfg, st0(), 1000, {"other": U((99, 5000))})["move"] is None


def _selftest_dirs():
    import shutil
    import stat as S
    import tempfile
    # config_dir: optional, absolute, never the default folder, never shared
    two = lambda d1, d2=None: {"accounts": {  # noqa: E731
        "ultra": dict({"weight": 2}, **({"config_dir": d1} if d1 else {})),
        "max": dict({"weight": 1}, **({"config_dir": d2} if d2 else {}))}}
    c, why = parse_config(two(None, "~/.claude-b"))
    assert why is None and c["dirs"] == {"max": norm_dir("~/.claude-b")}, (c, why)
    assert c["default"] == "ultra"
    # two folderless accounts: no default login can be told apart (critic L4 #1)
    assert parse_config(two(None, None))[0]["default"] is None
    assert parse_config(two("/x/a", "/x/b"))[0]["default"] is None
    r = two(None, "/x/b")
    r["default"] = "max"                     # the folder account is not the default login
    assert parse_config(r)[0] is None
    r["default"] = "ultra"
    assert parse_config(r)[0] is not None
    assert parse_config(two(None, "rel/dir"))[0] is None
    assert parse_config(two(None, "~/.claude"))[0] is None
    assert parse_config(two(None, "~/.claude/"))[0] is None
    assert parse_config(two("/x/b", "/x/b"))[0] is None
    assert parse_config(two(None, 7))[0] is None
    # POSIX ONLY: the launch command is a POSIX shell line (`env -u`, VAR=value words, absolute
    # POSIX folders) and no Windows form is built; on nt these fixtures' paths are not absolute
    # (the real-Windows re-measure 8).
    if os.name != "nt":
        # RC3: the account comes from the folder the command sets, not the token
        D = {"max": "/home/you/.claude-b"}
        assert launch_account("claude --model opus", D, "ultra") == "ultra"
        assert launch_account("env -u CLAUDE_CODE_OAUTH_TOKEN -u CLAUDE_CONFIG_DIR claude",
                              D, "ultra") == "ultra"
        assert launch_account("env -u CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CONFIG_DIR=/home/you/.claude-b"
                              " claude", D, "ultra") == "max"
        assert launch_account("CLAUDE_CONFIG_DIR=/home/you/.claude-b/ claude", D, "ultra") == "max"
        assert launch_account("CLAUDE_CONFIG_DIR=/elsewhere claude", D, "ultra") is None
        assert launch_account("CLAUDE_CONFIG_DIR=/home/$U/.claude-b claude",
                              {"max": "/home/you/.claude-b"}, "ultra") is None
        assert launch_account('CLAUDE_CONFIG_DIR="~/.claude-b" claude', {"max": norm_dir("~/.claude-b")},
                              "ultra") is None
        assert launch_account("CLAUDE_CONFIG_DIR='$HOME/.claude-b' claude",
                              {"max": norm_dir("~/.claude-b")}, "ultra") is None
        assert launch_account('CLAUDE_CODE_OAUTH_TOKEN="$(tr -d x < f)" claude --resume',
                              D, "ultra") is None
        # the token beside a folder still wins over the login (RC1): unknown
        assert launch_account("CLAUDE_CONFIG_DIR=/home/you/.claude-b CLAUDE_CODE_OAUTH_TOKEN=t claude",
                              D, "ultra") is None
        assert launch_account("sh -c 'CLAUDE_CONFIG_DIR=/home/you/.claude-b claude'", D, "ultra") is None
        assert launch_account("env -x claude", D, "ultra") is None
        assert launch_account("claude 'unterminated", D, "ultra") is None
        # critic L4 #2: each of these runs somewhere other than a named folder
        B = "/home/you/.claude-b"
        for bad in ("CLAUDE_CONFIG_DIR=%s env -u CLAUDE_CONFIG_DIR CLAUDE_CODE_OAUTH_TOKEN=x claude" % B,
                    "CLAUDE_CONFIG_DIR=%s env CLAUDE_CODE_OAUTH_TOKEN=x claude" % B,
                    "export CLAUDE_CONFIG_DIR=/x; env -u CLAUDE_CODE_OAUTH_TOKEN claude",
                    "export CLAUDE_CODE_OAUTH_TOKEN=x; env -u CLAUDE_CODE_OAUTH_TOKEN true; claude",
                    "CLAUDE_CONFIG_DIR=%s claude; claude" % B,
                    "CLAUDE_CONFIG_DIR=%s claude && claude" % B,
                    "env CLAUDE_CONFIG_DIR=%s -u X claude" % B,
                    "CLAUDE_CODE_OAUTH_TOKEN=$(cat f) claude",
                    "export CLAUDE_CONFIG_DIR=/x",
                    "codex", "env", ""):
            assert launch_account(bad, D, "ultra") is None, bad
        # ...and the forms env really applies
        assert launch_account("CLAUDE_CONFIG_DIR=%s env -u CLAUDE_CONFIG_DIR claude" % B,
                              D, "ultra") == "ultra"
        assert launch_account("CLAUDE_CONFIG_DIR=%s env --unset=CLAUDE_CONFIG_DIR claude" % B,
                              D, "ultra") == "ultra"
        assert launch_account("CLAUDE_CODE_OAUTH_TOKEN=x env --unset=CLAUDE_CODE_OAUTH_TOKEN "
                              "CLAUDE_CONFIG_DIR=%s claude" % B, D, "ultra") == "max"
        assert launch_account("CLAUDE_CODE_OAUTH_TOKEN=x env -i claude", D, "ultra") == "ultra"
        assert launch_account("env -- CLAUDE_CONFIG_DIR=%s /usr/local/bin/claude --resume" % B,
                              D, "ultra") == "max"
        # RC1: every prefix unsets the token; round trip through launch_account
        for n in ("ultra", "max"):
            pre = launch_prefix(D, n)
            assert pre.startswith("env -u CLAUDE_CODE_OAUTH_TOKEN"), pre
            assert launch_account(pre + " claude --model opus", D, "ultra") == n, (n, pre)
        assert "CLAUDE_CONFIG_DIR=" not in launch_prefix(D, "ultra")
        assert launch_prefix({"max": "/a b"}, "max").endswith("CLAUDE_CONFIG_DIR='/a b'")

    # RC2 / C4 on a scratch tree: prepare links C1 only, check gates the launch
    tmp = tempfile.mkdtemp(prefix="stem-accounts-dirs-")
    try:
        root, b = os.path.join(tmp, "root"), os.path.join(tmp, "b")
        os.makedirs(os.path.join(root, "projects"))
        os.makedirs(os.path.join(root, "plugins"))
        for f in ("settings.json", CREDS, ".claude.json", "history.jsonl"):
            open(os.path.join(root, f), "w").close()
        if symlink_problem() is not None:
            # Windows without Developer Mode (WinError 1314): every case below makes real links. The
            # refusal itself is proven: by name, before anything is created.
            acts, why = prepare_dir(b, root)
            assert why and "nothing was created" in why and not os.path.lexists(b), (why, acts)
            print("_stem_accounts selftest: SKIPPED the folder-account link cases: %s" % why)
            return
        acts, why = prepare_dir(b, root, dry_run=True)
        assert why is None and not os.path.exists(b) and acts[0].startswith("mkdir"), acts
        acts, why = prepare_dir(b, root)
        assert why is None, why
        assert S.S_IMODE(os.lstat(b).st_mode) == 0o700
        assert sorted(os.listdir(b)) == ["plugins", "projects", "settings.json"], os.listdir(b)
        for n in os.listdir(b):
            assert os.readlink(os.path.join(b, n)) == os.path.join(root, n)
        assert not os.path.lexists(os.path.join(b, CREDS))      # never created or copied
        assert prepare_dir(b, root) == ([], None)               # idempotent
        # NO SYMLINK RIGHT (Windows without Developer Mode: WinError 1314): refused by name, before
        # anything is created; and a link that fails part-way keeps none of this call's links
        global _SYMLINK
        _was_sl = _SYMLINK

        def _no_priv(*a, **k):
            e = OSError(22, "A required privilege is not held by the client")
            e.winerror = WINERROR_PRIVILEGE_NOT_HELD
            raise e
        try:
            _SYMLINK = _no_priv
            b2 = os.path.join(tmp, "b2")
            acts, why = prepare_dir(b2, root)
            assert why and "Developer Mode" in why and "nothing was created" in why, why
            assert not os.path.lexists(b2), "nothing created without the symlink right"
            assert prepare_dir(b2, root, dry_run=True)[1] is None, "a dry run still plans"
            _calls = []

            def _third_fails(src, dst, target_is_directory=False):
                _calls.append(dst)
                if len(_calls) == 4:                    # the probe, then two links, then a failure
                    _no_priv()
                os.symlink(src, dst, target_is_directory=target_is_directory)
            _SYMLINK = _third_fails
            acts, why = prepare_dir(b2, root)
            assert why and "no link was kept" in why, why
            assert os.listdir(b2) == [], ("all or nothing", os.listdir(b2))
            os.rmdir(b2)
        finally:
            _SYMLINK = _was_sl
        assert "no login yet" in check_dir(b, root)
        # the operator's /login writes the file; simulated here with an empty one
        fd = os.open(os.path.join(b, CREDS), os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        assert check_dir(b, root) is None
        os.chmod(os.path.join(b, CREDS), 0o644)
        assert "0600" in check_dir(b, root)
        os.chmod(os.path.join(b, CREDS), 0o600)
        # a hard link to another folder's login is a shared login (critic L4 #3)
        os.link(os.path.join(b, CREDS), os.path.join(tmp, "elsewhere"))
        assert "hard links" in check_dir(b, root)
        os.unlink(os.path.join(tmp, "elsewhere"))
        assert check_dir(b, root) is None
        # a C1 link to the wrong place is no link at all
        os.unlink(os.path.join(b, "plugins"))
        os.symlink(tmp, os.path.join(b, "plugins"))
        assert "plugins is not a link" in check_dir(b, root)
        os.unlink(os.path.join(b, "plugins"))
        os.symlink(os.path.join(root, "plugins"), os.path.join(b, "plugins"))
        assert check_dir(b, root) is None
        assert "cannot create" in prepare_dir(os.path.join(tmp, "no", "parent"), root)[1]
        if os.name != "nt":                            # mode bits: POSIX (Windows reads the ACL)
            os.chmod(b, 0o750)
            assert "not 700" in check_dir(b, root)
            assert prepare_dir(b, root)[0] == ["chmod 700 %s" % b]
        assert check_dir(b, root) is None
        if hasattr(os, "getuid"):                      # an explicit foreign uid: POSIX only
            assert "not owned" in check_dir(b, root, uid=os.getuid() + 1)
        # _read_state's Windows check is STRICT owner-only and FAILS CLOSED: ours reads; Users,
        # another account or an orphaned SID holding ANY right refuses, as do another owner and
        # an unreadable ACL
        _sf = os.path.join(b, "state-probe.json")
        with open(_sf, "w", encoding="utf-8", newline="") as _f:
            _f.write('{"ok": 1}')

        class _R(object):
            def __init__(self, rc, out=""):
                self.returncode, self.stdout = rc, out
        _me = "S-1-5-21-1-2-3-1001"

        def _acl(owner, *aces):
            out = "ME %s\nOWNER %s\n" % (_me, owner) + "".join("ACE %s %d\n" % a for a in aces)
            return lambda *a, **k: _R(0, out)
        _was_name, _was_run = os.name, _ACL_RUNNER
        try:
            os.name = "nt"
            for _run, _want in ((_acl(_me, (_me, 2032127)), {"ok": 1}),
                                (_acl(_me, (_me, 2032127), ("S-1-5-18", 2032127), ("S-1-5-32-544", 2032127)), {"ok": 1}),
                                (_acl(_me, ("S-1-5-32-545", 0x2)), None),
                                (_acl(_me, ("S-1-5-32-545", 1179817)), None),           # even a read
                                (_acl(_me, ("S-1-5-21-1-2-3-1003", 1179817)), None),
                                (_acl(_me, ("S-1-5-21-9-9-9-4242", 0x2)), None),
                                (_acl("S-1-5-21-9-9-9-500", (_me, 2032127)), None),
                                (lambda *a, **k: _R(1), None),
                                (lambda *a, **k: _R(0, "ACE S-1-1-0 1\n"), None)):
                globals()["_ACL_RUNNER"] = _run
                _obj, _why = _read_state(_sf)
                assert _obj == _want, (_obj, _why)
        finally:
            os.name = _was_name
            globals()["_ACL_RUNNER"] = _was_run
            os.remove(_sf)
        # a C1 entry the root gains later is missing in b: the launch is refused
        os.makedirs(os.path.join(root, "skills"))
        assert "skills is not a link" in check_dir(b, root)
        prepare_dir(b, root)
        assert check_dir(b, root) is None
        # a C2 entry linked across is refused (RC4's sibling: no shared login)
        os.symlink(os.path.join(root, ".claude.json"), os.path.join(b, ".claude.json"))
        assert "must not be shared" in check_dir(b, root)
        os.unlink(os.path.join(b, ".claude.json"))
        # something in the way is left alone, never overwritten
        os.unlink(os.path.join(b, "settings.json"))
        open(os.path.join(b, "settings.json"), "w").close()
        acts, why = prepare_dir(b, root)
        assert why and "left alone" in why and os.path.isfile(os.path.join(b, "settings.json")) \
            and not os.path.islink(os.path.join(b, "settings.json")), (acts, why)
        assert "not a link" in check_dir(b, root)
        assert prepare_dir(root, root)[1]
        f = os.path.join(tmp, "file")
        open(f, "w").close()
        assert "not a real directory" in prepare_dir(f, root)[1]
        assert "not a real directory" in check_dir(f, root)
        os.symlink(b, os.path.join(tmp, "blink"))
        assert "not a real directory" in check_dir(os.path.join(tmp, "blink"), root)
        assert "does not exist" in check_dir(os.path.join(tmp, "nope"), root)
    finally:
        shutil.rmtree(tmp)
