"""_stem_skill — agent-authored skills: stage, admit, materialise, detect.

The specification is docs/SKILLS-AND-MEMORY.md ("Skills: narrower wins in
Brainstem's resolve and index — not in either harness", "The
admission lifecycle", "Materialisation"). `stem-skill` is the CLI over this;
`stem-sweep` calls `sweep_check()` so the detector runs on the sweep's timer.

    authored ──stage──▶ staged ──admit──▶ admitted ──materialise──▶ materialised
                         (no harness       (a line on the bus)       (a copy in a
                          reads this)                                  harness dir)
                                              └──retire──▶ retired (copies removed)

AUTHORING IS NOT ADMISSION. Staging lives under the state home, which no
harness reads. Admission is an attributed line on the bus naming the exact
bytes by hash. Only admitted bytes are ever copied into a directory a harness
loads, and only by `materialise`.

THE ADMITTED SET IS A FOLD OVER THE BUS, the same construction as the ask
inbox: admitting appends, retiring appends, and what is admitted is what is
left. It cannot go stale by construction and cannot be edited into a different
history.

WHAT THIS DOES NOT STOP, said as plainly as it can be: any process running as
this user can write straight into ~/.claude/skills, ~/.codex/skills or a repo's
.claude/skills and skip all of the above. No code here can intercept a
harness's own loader. That is why `detect()` exists — a DETECTOR, not a fence:
it reports a harness skill nobody admitted, and a materialised copy whose bytes
changed. And who appended a `skill-admitted` line is charter: the actor is
KATRA_AUTHOR, an environment variable.

NO CAPABILITY BOUND ON WHAT A SKILL MAY DO IS CLAIMED. An admitted skill can
instruct an agent to do anything that agent can already do.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402
import _stem_scope as S  # noqa: E402

SOURCE = C.SKILL_SOURCE
STAGED, ADMITTED, RETIRED, MATERIALISED = (
    "skill-staged", "skill-admitted", "skill-retired", "skill-materialised")
UNADMITTED, DRIFTED, COLLISION = (
    "skill-unadmitted", "skill-drifted", "skill-collision")
# Bookkeeping the actor already knows it did. Everything else from this source
# is shown — an unclassified kind fails toward the human, which is the right
# direction for anything that says a skill is loading that nobody admitted.
NOISE_STATES = C.SKILL_BOOKKEEPING
assert NOISE_STATES == (STAGED, MATERIALISED)
STATES = (STAGED, ADMITTED, RETIRED, MATERIALISED, UNADMITTED, DRIFTED, COLLISION)

SKILL_FILE = "SKILL.md"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
CODEX, CLAUDE = "codex", "claude"


class Refused(Exception):
    """A refusal with a reason a human can act on."""


# ----- paths --------------------------------------------------------------------

def home():
    return os.path.join(C.state_home(), "skills")


def _slug(key):
    """A scope key as one path segment: readable, and collision-proof because
    the tail is a hash of the exact key."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", key)[:60].strip("_") or "_"
    return "%s-%s" % (safe, hashlib.sha256(key.encode()).hexdigest()[:8])


def staging_dir(scope, key, name):
    return os.path.join(home(), "staging", scope, _slug(key), name)


def store_dir(digest, name):
    """Admitted bytes, content-addressed and never edited: what materialise
    copies from. Staging can change after admission; this cannot."""
    return os.path.join(home(), "store", digest.split(":", 1)[-1][:32], name)


def ledger_path():
    return os.path.join(home(), "materialised.json")


def detected_path():
    return os.path.join(home(), "detected.json")


def index_paths():
    return os.path.join(home(), "INDEX.md"), os.path.join(home(), "INDEX.json")


# WHERE EACH HARNESS READS, from its PUBLISHED docs and measured on fabric
# 2026-09-27 — not from strings in a binary:
#   Claude Code  ~/.claude/skills (personal), <repo>/.claude/skills (project)
#                — code.claude.com/docs/en/skills
#   Codex        ~/.agents/skills (USER), <repo>/.agents/skills (REPO)
#                — learn.chatgpt.com/docs/build-skills
# codex-cli 0.154.0 ALSO loads ~/.codex/skills and <repo>/.codex/skills
# (`codex debug prompt-input` with probe skills, no model call), but the
# published docs do not name them, so Brainstem writes to the published
# locations and only WATCHES the others.


def _codex_home():
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def user_dirs():
    """{harness: the user skill directory Brainstem writes node scope into}.
    Both are per-uid and host-wide, which is why only node scope goes here."""
    h = os.path.expanduser("~")
    return {CLAUDE: os.path.join(h, ".claude", "skills"),
            CODEX: os.path.join(h, ".agents", "skills")}


def repo_dirs(root):
    """{harness: the repo skill directory Brainstem writes project scope into}."""
    return {CLAUDE: os.path.join(root, ".claude", "skills"),
            CODEX: os.path.join(root, ".agents", "skills")}


def repo_skill_dir(root):
    return repo_dirs(root)[CLAUDE]


# The harnesses' own trees. Never flagged, never written into, and a Brainstem
# skill may not take one of their names: Claude Code will not load a
# claude.ai-synced skill when a local one shares its name, so a Brainstem `pdf`
# would silently displace the one the operator synced.
def managed_trees():
    return [os.path.join(user_dirs()[CLAUDE], "synced"),
            os.path.join(_codex_home(), "skills", ".system")]


# What each harness does with one name in two directories — its own rule, from
# its published docs. Brainstem's narrower-wins holds in Brainstem's surfaces;
# neither harness implements it, and the collision report says which way each
# one actually goes rather than letting the reader assume.
HARNESS_RULE = {
    CLAUDE: "Claude Code runs the PERSONAL copy (~/.claude/skills) over the "
            "project copy — code.claude.com/docs/en/skills",
    CODEX: "Codex does not merge or choose: both appear in its skill selector "
           "— learn.chatgpt.com/docs/build-skills",
}


def collision_rule(harness, paths):
    """What THIS harness does with one name in these directories, from its
    published docs — and UNVERIFIED where they are silent, never assumed."""
    user = user_dirs()[harness]
    in_user = any(os.path.dirname(p) == user for p in paths)
    repo_level = [p for p in paths if os.path.dirname(p) != user]
    rules = []
    if harness == CODEX:
        return HARNESS_RULE[CODEX]
    if in_user and repo_level:
        rules.append(HARNESS_RULE[CLAUDE])
    if len(repo_level) > 1:
        rules.append("between the repository's .claude/skills and a nested "
                     "<layer>/.claude/skills, Claude Code's published text states "
                     "NO order (it ranks enterprise, personal, project) — "
                     "UNVERIFIED which runs")
    return "; ".join(rules) or HARNESS_RULE[CLAUDE]


def rekey(old, new, cwd=None, now=None):
    """Re-admit every skill admitted under key OLD under key NEW — the
    monorepo's orphans (M1). Same bytes (the admitted store copy, same hash),
    new key, the old admission retired: both halves on the bus. Owner-run and
    never automatic; NEW must be in your view."""
    who = _actor()
    viewkeys = {(s_, k) for s_, k, _r in S.view(cwd) if k}
    moved = []
    for (scope, key, nm), rec in sorted(fold().items()):
        if key != old:
            continue
        if (scope, new) not in viewkeys:
            raise Refused("%s key %s is not in your view here" % (scope, new))
        src = store_dir(rec["hash"], nm)
        if content_hash(src) != rec["hash"]:
            raise Refused("admitted bytes for %s are missing or altered in the store" % nm)
        if fold().get((scope, new, nm), {}).get("hash") == rec["hash"]:
            continue                                  # already carried
        _copy_tree(src, staging_dir(scope, new, nm))
        nrec = {"scope": scope, "scope_key": new, "name": nm, "hash": rec["hash"],
                "rekeyed_from": old}
        nrec.update(S.writer())
        nrec["actor"] = who
        if not C.append_event(event(ADMITTED, nrec, "%s re-admitted under %s (rekeyed from %s) by %s"
                                    % (nm, new, old, who), now)):
            raise Refused("the bus could not be written — nothing was re-keyed")
        orec = dict(rec, actor=who, rekeyed_to=new)
        orec.pop("admitted_at", None)
        C.append_event(event(RETIRED, orec, "%s retired from %s: rekeyed to %s" % (nm, old, new), now))
        moved.append({"name": nm, "scope": scope, "hash": rec["hash"]})
    return moved


def harness_managed_names():
    names = set()
    for base in managed_trees():
        for dirpath, dirnames, filenames in os.walk(base):
            if SKILL_FILE in filenames:
                names.add(os.path.basename(dirpath))
                dirnames[:] = []
    return names


# ----- the bytes ----------------------------------------------------------------

def content_hash(path):
    """sha256 over every regular file, byte-sorted by relative path, feeding
    `relpath\\0size\\0bytes`. Any byte changed anywhere is a new hash, and so a
    new admission. A symlink is refused: its hash would cover a pointer, not
    the bytes that run."""
    files = []
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for d in list(dirnames):
            if os.path.islink(os.path.join(dirpath, d)):
                raise Refused("%s contains a symlink (%s)" % (path, d))
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            if os.path.islink(full):
                raise Refused("%s contains a symlink (%s)" % (path, fn))
            if os.path.isfile(full):
                files.append(os.path.relpath(full, path).replace(os.sep, "/"))
    h = hashlib.sha256()
    for rel in sorted(files, key=lambda r: r.encode("utf-8")):
        with open(os.path.join(path, rel), "rb") as f:
            data = f.read()
        h.update(rel.encode("utf-8") + b"\0" + str(len(data)).encode() + b"\0" + data)
    return "sha256:" + h.hexdigest()


def frontmatter(text):
    """{key: value} from a SKILL.md's leading `---` block. A block scalar
    (`description: >` / `|`) takes its indented lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out, key = {}, None
    for ln in lines[1:]:
        if ln.strip() == "---":
            break
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", ln)
        if m and not ln.startswith((" ", "\t")):
            key, val = m.group(1), m.group(2).strip()
            out[key] = "" if val in (">", "|", ">-", "|-") else val.strip("'\"")
        elif key and ln.startswith((" ", "\t")):
            out[key] = (out[key] + " " + ln.strip()).strip()
    return out


def validate(path):
    """(name, description) for a skill directory, or Refused."""
    if not os.path.isdir(path):
        raise Refused("%s is not a directory" % path)
    if os.path.islink(path):
        raise Refused("%s is a symlink" % path)
    sk = os.path.join(path, SKILL_FILE)
    if not os.path.isfile(sk):
        raise Refused("%s has no %s" % (path, SKILL_FILE))
    with open(sk, encoding="utf-8", errors="replace") as f:
        fm = frontmatter(f.read())
    name, desc = fm.get("name", ""), fm.get("description", "")
    if not name or not desc:
        # Both harnesses require both (Codex: its bundled skill-creator,
        # "Required name and description"; every Claude skill observed).
        raise Refused("%s frontmatter needs both `name` and `description`" % SKILL_FILE)
    if not NAME_RE.match(name):
        raise Refused("skill name %r must be lower-case letters, digits and "
                      "hyphens, at most 64" % name)
    if os.path.basename(os.path.normpath(path)) != name:
        raise Refused("`name: %s` is not the directory name %r"
                      % (name, os.path.basename(os.path.normpath(path))))
    content_hash(path)                      # refuses symlinks inside
    return name, desc


def _copy_tree(src, dst):
    """Copy to a sibling temp dir, then rename into place: a reader never sees
    half a skill."""
    parent = os.path.dirname(dst)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".stem-skill-", dir=parent)
    try:
        shutil.copytree(src, os.path.join(tmp, "x"), symlinks=True)
        if os.path.exists(dst):
            shutil.rmtree(dst)
        os.rename(os.path.join(tmp, "x"), dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ----- the bus --------------------------------------------------------------------

def event(state, rec, msg, now=None):
    """One bus line, the ten base keys plus a `skill` payload — the shape the
    ask events use, so nothing downstream needs a special case to read it."""
    return {"ts": int(now or time.time()), "session": rec.get("actor", ""),
            "window": "", "state": state, "msg": msg[:400], "cwd": "",
            "ntype": "", "source": SOURCE, "last_msg": "", "skill": rec}


def bus_lines():
    try:
        with open(C.events_path(), encoding="utf-8", errors="replace") as f:
            return [ln for ln in f if '"skill-' in ln]
    except OSError:
        return []


def fold(lines=None):
    """{(scope, key, name): admission record} — what is admitted now."""
    out = {}
    for ln in (bus_lines() if lines is None else lines):
        ev = C.parse_event(ln)
        if not ev or ev.get("source") != SOURCE:
            continue
        rec = ev.get("skill") or {}
        k = (rec.get("scope"), rec.get("scope_key"), rec.get("name"))
        if ev.get("state") == ADMITTED:
            out[k] = dict(rec, admitted_at=ev.get("ts"))
        elif ev.get("state") == RETIRED and k in out \
                and rec.get("hash") in (None, "", out[k].get("hash")):
            del out[k]
    return out


# ----- the ledger ---------------------------------------------------------------

def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def ledger():
    """{target path: {scope, scope_key, name, hash, harness}} — every copy
    Brainstem wrote, kept OUTSIDE the skill directory so the ledger never
    alters the bytes it describes."""
    return _load(ledger_path(), {})


# ----- the lifecycle --------------------------------------------------------------

def _require_key(scope, cwd, root=False):
    if scope == S.FABRIC:
        raise Refused("fabric scope — " + S.FABRIC_GATE)
    if scope not in S.LOCAL_SCOPES:
        raise Refused("unknown scope %r (project, agent or node)" % scope)
    key, reason = S.key_for(scope, cwd, root=root)
    if not key:
        raise Refused("cannot use %s scope here: %s" % (scope, reason))
    return key


def _actor():
    who = C.actor()
    if not who:
        # ABSENT, NEVER DEFAULTED. An admission nobody can be named for is a
        # record worth nothing on exactly the line where it matters.
        raise Refused("no agent identity (%s unset) — an admission must name "
                      "who made it" % C.AUTHOR_ENV)
    return who


def stage(path, scope, cwd=None, now=None, emit=True, root=False):
    """Copy an authored skill into staging. Nothing loads it from there."""
    name, desc = validate(path)
    key = _require_key(scope, cwd, root)
    dst = staging_dir(scope, key, name)
    _copy_tree(path, dst)
    digest = content_hash(dst)
    rec = {"scope": scope, "scope_key": key, "name": name, "hash": digest}
    rec.update(S.writer())
    if emit:
        C.append_event(event(STAGED, rec, "%s staged in %s %s" % (name, scope, key), now))
    return dict(rec, description=desc, path=dst)


def admit(name, scope, cwd=None, now=None, expect=None, root=False):
    """Admit the staged bytes, pinned by hash. Replacing an admission is a
    retirement of the old one first, so the bus says both halves.

    THE REPLACEMENT IS WHY THE MONOREPO DID NOT TAKE A SHARED PROJECT KEY
    (Codex, in the f1937c ruling): admissions are keyed (scope, key, name), so
    at one shared key a second layer admitting the same name would retire the
    first layer's skill without an error. Per-layer keys keep them apart."""
    who = _actor()
    key = _require_key(scope, cwd, root)
    src = staging_dir(scope, key, name)
    if not os.path.isdir(src):
        raise Refused("nothing staged as %s in %s %s — `stem-skill stage` first"
                      % (name, scope, key))
    validate(src)
    digest = content_hash(src)
    if expect and expect != digest:
        raise Refused("staged bytes hash to %s, not the %s you named — they "
                      "changed since you read them" % (digest, expect))
    if name in harness_managed_names():
        raise Refused("%r is the name of a harness-managed skill; a Brainstem "
                      "skill with that name would silently displace it — rename it"
                      % name)
    current = fold().get((scope, key, name))
    if current and current.get("hash") == digest:
        return dict(current, unchanged=True)
    _copy_tree(src, store_dir(digest, name))
    if content_hash(store_dir(digest, name)) != digest:
        raise Refused("the admitted copy does not hash to what was staged")
    rec = {"scope": scope, "scope_key": key, "name": name, "hash": digest}
    rec.update(S.writer())
    rec["actor"] = who
    if current:
        C.append_event(event(RETIRED, dict(current, replaced_by=digest),
                             "%s %s retired: replaced" % (scope, name), now))
    if not C.append_event(event(ADMITTED, rec, "%s admitted in %s %s (%s) by %s"
                                % (name, scope, key, digest[:19], who), now)):
        raise Refused("the bus could not be written — nothing was admitted")
    return rec


def retire(name, scope, cwd=None, now=None, root=False):
    who = _actor()
    key = _require_key(scope, cwd, root)
    current = fold().get((scope, key, name))
    if not current:
        raise Refused("%s is not admitted in %s %s" % (name, scope, key))
    rec = dict(current, actor=who)
    rec.pop("admitted_at", None)
    C.append_event(event(RETIRED, rec, "%s retired from %s %s by %s"
                         % (name, scope, key, who), now))
    return rec


def targets(rec, cwd=None):
    """[(harness, directory)] an admitted skill is materialised into, and why
    not when it is not. Returns (targets, reason)."""
    scope = rec["scope"]
    if scope == S.NODE:
        if rec["scope_key"] != S.node_key():
            return [], "node skill for %s, this is %s" % (rec["scope_key"], S.node_key())
        return [(h, os.path.join(d, rec["name"])) for h, d in sorted(user_dirs().items())], ""
    if scope == S.PROJECT:
        rroot, layer = S.split_key(rec["scope_key"])
        if S.root_key(cwd)[0] != rroot:
            return [], "project skill for %s — materialised only from that repo" % rec["scope_key"]
        root = S.repo_root(cwd)
        # A LAYER's project skills go in that layer's own directories — Claude
        # Code's documented "nested" location and Codex's $CWD/.agents/skills —
        # the ROOT's in the repository root's.
        base = os.path.join(root, layer) if layer else root
        return [(h, os.path.join(d, rec["name"])) for h, d in sorted(repo_dirs(base).items())], ""
    if scope == S.AGENT:
        return [], ("agent scope is never materialised: no per-agent directory is "
                    "known to either harness. Use `stem-skill show`")
    return [], S.FABRIC_GATE


def in_view(cwd=None):
    """Admitted skills visible from here: {(scope, key, name): rec}."""
    view = {(s, k) for s, k, _r in S.view(cwd) if k}
    return {k: v for k, v in fold().items() if (k[0], k[1]) in view}


def materialise(cwd=None, name=None, dry=False, now=None):
    """Make the harness directories match the admitted set in view.

    Writes only admitted bytes, re-hashed at the moment of copying. Never
    overwrites an entry it did not write, never overwrites one of its own that
    somebody has since edited — both are reported instead — and removes its
    own copies of skills that are no longer admitted."""
    led = ledger()
    admitted = in_view(cwd)
    managed = harness_managed_names()
    done, skipped = [], []
    wanted = {}
    for (scope, key, nm), rec in sorted(admitted.items()):
        if name and nm != name:
            continue
        tg, why = targets(rec, cwd)
        if why:
            skipped.append({"name": nm, "scope": scope, "reason": why})
        for harness, dst in tg:
            wanted[dst] = (harness, rec)

    # Two admitted skills, one directory: the narrower scope wins here too.
    for dst, (harness, rec) in sorted(wanted.items()):
        nm = rec["name"]
        if nm in managed:
            skipped.append({"name": nm, "scope": rec["scope"], "target": dst,
                            "reason": "name of a harness-managed skill"})
            continue
        src = store_dir(rec["hash"], nm)
        if not os.path.isdir(src) or content_hash(src) != rec["hash"]:
            skipped.append({"name": nm, "scope": rec["scope"], "target": dst,
                            "reason": "admitted bytes missing or altered in the store"})
            continue
        mine = led.get(dst)
        if os.path.lexists(dst):
            try:
                have = content_hash(dst) if not os.path.islink(dst) else "symlink"
            except Refused:
                have = "symlink"
            if have == rec["hash"]:
                if not mine or mine.get("hash") != rec["hash"]:
                    led[dst] = _entry(harness, rec)
                continue
            if not mine:
                skipped.append({"name": nm, "scope": rec["scope"], "target": dst,
                                "reason": "an entry Brainstem did not write is already there"})
                continue
            if have != mine.get("hash"):
                skipped.append({"name": nm, "scope": rec["scope"], "target": dst,
                                "reason": "Brainstem's copy was edited since it was written "
                                          "(drifted) — left as it is"})
                continue
        if not dry:
            _copy_tree(src, dst)
            led[dst] = _entry(harness, rec)
            C.append_event(event(MATERIALISED, dict(rec, target=dst, harness=harness),
                                 "%s materialised into %s" % (nm, dst), now))
        done.append({"name": nm, "scope": rec["scope"], "target": dst,
                     "harness": harness, "hash": rec["hash"]})

    # Our own copies of skills no longer admitted (or no longer wanted here).
    removed = []
    for dst, ent in sorted(led.items()):
        if dst in wanted or (name and ent.get("name") != name):
            continue
        if not _ours_to_remove(ent, cwd):
            continue
        if not os.path.lexists(dst):
            if not dry:
                del led[dst]
            continue
        try:
            have = content_hash(dst)
        except Refused:
            have = "symlink"
        if have != ent.get("hash"):
            skipped.append({"name": ent.get("name"), "target": dst,
                            "reason": "retired, but the copy was edited — left as it is"})
            continue
        if not dry:
            shutil.rmtree(dst)
            del led[dst]
        removed.append({"name": ent.get("name"), "target": dst})
    # ONE NAME, TWO DIRECTORIES THE SAME HARNESS READS — a node copy in the
    # user dir and a project copy in the repo. Both are materialised, because
    # each scope's admission is honoured; which one the harness loads is its
    # own rule, UNVERIFIED until the parity receipt measures it. So it is said.
    collisions = []
    by = {}
    for dst, (harness, rec) in wanted.items():
        by.setdefault((harness, rec["name"]), []).append(dst)
    for (harness, nm), dsts in sorted(by.items()):
        if len(dsts) > 1:
            c = {"harness": harness, "name": nm, "paths": sorted(dsts)}
            collisions.append(c)
            c["harness_rule"] = collision_rule(harness, dsts)
            if not dry and any(d["name"] == nm and d["harness"] == harness for d in done):
                C.append_event(event(COLLISION, c, "%s skill %s is materialised in %d "
                                     "directories. %s"
                                     % (harness, nm, len(dsts), HARNESS_RULE[harness]), now))
    if not dry:
        _save(ledger_path(), led)
    return {"materialised": done, "removed": removed, "skipped": skipped,
            "collisions": collisions}


def _entry(harness, rec):
    return {"harness": harness, "scope": rec["scope"], "scope_key": rec["scope_key"],
            "name": rec["name"], "hash": rec["hash"]}


def _ours_to_remove(ent, cwd):
    """Only reconcile a ledger entry this invocation can see the scope of: a
    run from one repo must not strip another repo's project copies."""
    if ent.get("scope") == S.NODE:
        return ent.get("scope_key") == S.node_key()
    if ent.get("scope") == S.PROJECT:
        return S.root_key(cwd)[0] == S.split_key(ent.get("scope_key"))[0]
    return False


def resolve(name, cwd=None):
    """Narrower wins HERE — layer project > root project > agent > node >
    fabric (`_stem_scope.rank`), admitted only. Neither harness implements
    this (see HARNESS_RULE). Returns (winner or None, [overridden])."""
    cands = [rec for (scope, _k, nm), rec in in_view(cwd).items() if nm == name]
    cands.sort(key=lambda r: S.rank(r["scope"], r["scope_key"]))
    if not cands:
        return None, []
    return cands[0], cands[1:]


def show(name, cwd=None):
    win, _over = resolve(name, cwd)
    if not win:
        return None
    with open(os.path.join(store_dir(win["hash"], name), SKILL_FILE),
              encoding="utf-8", errors="replace") as f:
        return f.read()


# ----- the index and its freshness gate -------------------------------------------

def index_data(admitted=None, led=None):
    admitted = fold() if admitted is None else admitted
    led = ledger() if led is None else led
    by_name = {}
    for (scope, key, nm), rec in admitted.items():
        by_name.setdefault(nm, []).append(rec)
    rows = []
    for nm in sorted(by_name):
        recs = sorted(by_name[nm], key=lambda r: (S.rank(r["scope"], r["scope_key"]), r["scope_key"]))
        for rec in recs:
            desc = ""
            try:
                with open(os.path.join(store_dir(rec["hash"], nm), SKILL_FILE),
                          encoding="utf-8", errors="replace") as f:
                    desc = frontmatter(f.read()).get("description", "")
            except OSError:
                desc = "(admitted bytes missing from the store)"
            rk = S.rank(rec["scope"], rec["scope_key"])
            narrower = [r for r in recs if S.rank(r["scope"], r["scope_key"]) < rk]
            wider = [r for r in recs if S.rank(r["scope"], r["scope_key"]) > rk]
            rows.append({
                "name": nm, "scope": rec["scope"], "scope_key": rec["scope_key"],
                "hash": rec["hash"], "admitted_by": rec.get("actor", ""),
                "admitted_at": rec.get("admitted_at"), "description": desc,
                "materialised": sorted(p for p, e in led.items()
                                       if e.get("name") == nm and e.get("hash") == rec["hash"]
                                       and e.get("scope") == rec["scope"]),
                # Both sides of every override, so narrower-wins stays readable.
                "overrides": ["%s/%s" % (r["scope"], nm) for r in wider],
                "overridden_in": ["%s %s" % (r["scope"], r["scope_key"]) for r in narrower],
            })
    return {"schema_version": 1, "skills": rows}


def index_markdown(data):
    out = ["# Skills index", "",
           "Generated by `stem-skill index` from the bus and the materialisation",
           "ledger. Do not edit: `stem-skill index --check` fails on any difference.", ""]
    if not data["skills"]:
        out.append("No skills are admitted.")
    for r in data["skills"]:
        out.append("## `%s` — %s `%s`" % (r["name"], r["scope"], r["scope_key"]))
        out.append("")
        out.append(r["description"] or "(no description)")
        out.append("")
        out.append("- hash `%s`, admitted by %s at %s" % (
            r["hash"][:19], r["admitted_by"] or "unattributed",
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["admitted_at"]))
            if r["admitted_at"] else "unknown"))
        for p in r["materialised"]:
            out.append("- materialised: `%s`" % p)
        if not r["materialised"]:
            out.append("- not materialised")
        for o in r["overrides"]:
            out.append("- overrides: %s" % o)
        for o in r["overridden_in"]:
            out.append("- overridden in: %s" % o)
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def write_index():
    data = index_data()
    md, js = index_paths()
    os.makedirs(home(), exist_ok=True)
    with open(md, "w", encoding="utf-8") as f:
        f.write(index_markdown(data))
    _save(js, data)
    return md, js


def check_index(cwd=None):
    """Drift, as a list of one-line findings: empty means current."""
    data = index_data()
    md, js = index_paths()
    problems = []
    try:
        with open(md, encoding="utf-8") as f:
            if f.read() != index_markdown(data):
                problems.append("INDEX.md differs from what the fold generates now")
    except OSError:
        problems.append("INDEX.md is missing — run `stem-skill index`")
    if _load(js, None) != json.loads(json.dumps(data)):
        problems.append("INDEX.json differs from what the fold generates now")
    for f in detect(cwd):
        problems.append("%s: %s" % (f["kind"], f["path"]))
    return problems


# ----- the detector -----------------------------------------------------------------

def _scan_roots(cwd=None):
    """[(harness, directory)] to inspect: every user dir either harness loads
    (the published ones and codex-cli's ~/.codex/skills), every repo dir
    Brainstem has materialised into, and the current repo's — both harnesses'
    repo dirs, plus codex's measured-but-unpublished <repo>/.codex/skills."""
    roots = [(h, d) for h, d in sorted(user_dirs().items())]
    roots.append((CODEX, os.path.join(_codex_home(), "skills")))
    bases = set()
    for p, e in ledger().items():
        if e.get("scope") == S.PROJECT:
            # <base>/<.claude|.agents>/skills/<name>, base = repo or layer
            bases.add(os.path.dirname(os.path.dirname(os.path.dirname(p))))
    root = S.repo_root(cwd)
    if root:
        bases.add(root)
        # every DECLARED layer's directories, whether or not anything was
        # written there — a rogue skill in a layer dir is the escape hatch too
        for layer in S.declared_layers(root)[0]:
            bases.add(os.path.join(root, layer))
    for b in sorted(bases):
        roots.extend(sorted(repo_dirs(b).items()))
        roots.append((CODEX, os.path.join(b, ".codex", "skills")))
    seen, out = set(), []
    for h, d in roots:
        if d not in seen:
            seen.add(d)
            out.append((h, d))
    return out


def detect(cwd=None):
    """Every harness skill entry that is not an unmodified Brainstem copy.

    UNADMITTED — an entry the ledger does not know. The escape hatch, used.
    DRIFTED — Brainstem's copy whose bytes no longer hash to its admission."""
    led = ledger()
    findings = []
    managed = set(managed_trees())
    for harness, root in _scan_roots(cwd):
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for e in entries:
            if e.startswith("."):
                continue                    # .system, our own temp dirs
            p = os.path.join(root, e)
            if p in managed:
                continue
            if not os.path.isdir(p) and not os.path.islink(p):
                continue
            try:
                have = content_hash(p) if not os.path.islink(p) else "symlink"
            except Refused:
                have = "symlink"
            ent = led.get(p)
            if ent is None:
                findings.append({"kind": UNADMITTED, "path": p, "harness": harness,
                                 "hash": have})
            elif have != ent.get("hash"):
                findings.append({"kind": DRIFTED, "path": p, "harness": harness,
                                 "hash": have, "admitted": ent.get("hash")})
    return findings


def loadable(cwd=None):
    """{harness: {skill names}} a harness would load from here: every entry
    with a SKILL.md in the directories its published docs (and, for Codex,
    the measured extra ones) say it reads. Staging is not among them — that
    is the property "authoring is not admission" rests on, and this is how a
    test observes it without starting a harness."""
    out = {CLAUDE: set(), CODEX: set()}
    for harness, root in _scan_roots(cwd):
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for e in entries:
            if not e.startswith(".") and os.path.isfile(os.path.join(root, e, SKILL_FILE)):
                out[harness].add(e)
    return out


def sweep_check(now=None, dry=False, cwd=None):
    """The detector on the sweep's timer: each finding reaches the bus ONCE.
    A finding that clears and comes back is new and fires again."""
    findings = detect(cwd)
    seen = _load(detected_path(), {})
    current = {}
    fresh = []
    for f in findings:
        k = "%s|%s|%s" % (f["kind"], f["path"], f["hash"])
        current[k] = seen.get(k) or int(now or time.time())
        if k not in seen:
            fresh.append(f)
            if not dry:
                what = ("nobody admitted it" if f["kind"] == UNADMITTED
                        else "its bytes changed since it was materialised")
                C.append_event(event(f["kind"], f, "%s skill %s — %s"
                                     % (f["harness"], f["path"], what), now))
    if not dry:
        _save(detected_path(), current)
    return fresh
