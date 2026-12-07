"""_stem_scope — the four scopes skills and memory live in, and how each is keyed.

The specification is docs/SKILLS-AND-MEMORY.md, "The four scopes". This module
is the only place a scope key is computed, so `stem-memory` and `stem-skill`
cannot disagree about which project a directory belongs to.

    project   the normalised `origin` remote, or `unkeyed:<realpath>`
    agent     `_stem.actor()` — KATRA_AUTHOR, never a derived session name
    node      the short hostname
    fabric    the literal `fabric` — specified, and GATED (see FABRIC_GATE)

PROJECT KEYS ON THE REMOTE, NEVER THE DIRECTORY NAME. On this fleet the
directory is wrong often enough to have cost four sweeps: `devlog/` is the
katra repo, three folders are dead-name symlinks, and two checkouts of one
remote live under different names. Two checkouts of one remote are one
project; a repo with no `origin` gets a key that can never merge with a keyed
one, because the prefix is part of the key.

A SCOPE THAT CANNOT BE KEYED IS NOT DROPPED FROM THE VIEW. It stays in, with
the reason, so a search can say "I could not look there" instead of reporting
nothing found — the same rule as the observability contract's `unavailable`
versus measured zero.
"""
import os
import re
import socket
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

PROJECT, AGENT, NODE, FABRIC = "project", "agent", "node", "fabric"
# Narrowest first. This is the SKILL precedence order and nothing else: memory
# never orders by scope, because the top result is the one that gets believed.
SCOPES = (PROJECT, AGENT, NODE, FABRIC)
LOCAL_SCOPES = (PROJECT, AGENT, NODE)

# Fabric scope is specified and deliberately not built. It waits on a host-b
# key-rotation receipt and the Galaxy Brain owner's seam receipt — the roadmap's
# gate, cited rather than restated.
FABRIC_GATE = ("gated: fabric scope waits on the runner key-rotation receipt and "
               "the Galaxy Brain seam receipt (katra roadmap-ranking-2026-09-27)")

UNKEYED = "unkeyed:"


def normalise_remote(url):
    """`origin`'s URL as a scope key: scheme, user@ and `.git` dropped, the scp
    form's `:` made a `/`, host lower-cased — and on github.com the whole key
    lower-cased, because GitHub owner and repo names are case-insensitive.
    Returns "" for something that is not a remote."""
    u = (url or "").strip()
    if not u:
        return ""
    m = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(.*)$", u)
    if m:
        rest = m.group(1)
    else:
        # scp form: [user@]host:path — but not a Windows drive or a local path
        m = re.match(r"^(?:[^@/]+@)?([^:/]+):(?!//)(.+)$", u)
        if not m or len(m.group(1)) == 1:
            return ""
        rest = m.group(1) + "/" + m.group(2)
    rest = re.sub(r"^[^@/]+@", "", rest)          # user@
    rest = rest.rstrip("/")
    if rest.endswith(".git"):
        rest = rest[:-4]
    rest = rest.rstrip("/")
    host, _, path = rest.partition("/")
    host = host.lower()
    if ":" in host:
        # ssh://host:22/path — a port is not part of which repo it is
        host = host.split(":", 1)[0]
    if not host or not path:
        return ""
    key = host + "/" + path
    return key.lower() if host == "github.com" else key


def _git(args, cwd):
    try:
        p = subprocess.run(["git", "-C", cwd] + args, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=10,
                           **C._hidden_win_kwargs())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def root_key(cwd=None):
    """(key, reason) for the REPOSITORY: the normalised origin remote, or
    `unkeyed:<realpath>`. "" with a reason when there is no repository."""
    cwd = cwd or os.getcwd()
    root = _git(["rev-parse", "--show-toplevel"], cwd)
    if not root:
        return "", "cwd is not inside a git repository"
    url = _git(["remote", "get-url", "origin"], root)
    key = normalise_remote(url) if url else ""
    if key:
        return key, ""
    # origin only: choosing among other remotes would be a guess
    return UNKEYED + os.path.realpath(root), ""


# DECLARED SUBPROJECTS — the monorepo ruling (a maintainer, `[ask:20260927-f1937c]`,
# option A). A repository may commit `.stem/projects`, one path per line,
# relative to its root. A cwd inside a declared path belongs to that LAYER and
# keys `remote#path`; its view also holds the bare `remote`, the stack-wide
# root, narrowest first. A repository without the file keys exactly as it did
# before, so no existing key moves.
#
# The path is DECLARED BY THE REPOSITORY and committed, so it survives any
# checkout: renaming the directory a clone lives in changes nothing. That is
# the ALIASES failure project scope was built to refuse, kept refused one level
# down.
PROJECTS_FILE = os.path.join(".stem", "projects")
LAYER_SEP = "#"


def declared_layers(root):
    """(layers, problems) from `<root>/.stem/projects`. A line that is not a
    plain relative path inside the repository is REFUSED and reported, never
    guessed at: absolute, `..`, or the separator itself."""
    layers, problems = [], []
    try:
        with open(os.path.join(root, PROJECTS_FILE), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return [], []
    for n, raw in enumerate(lines, 1):
        ln = raw.split("#", 1)[0].strip() if not raw.strip().startswith("#") else ""
        ln = ln.strip().strip("/")
        if ln.startswith("./"):
            ln = ln[2:]
        if not ln:
            continue
        parts = ln.split("/")
        if os.path.isabs(raw.strip()) or ".." in parts or "" in parts or "\\" in ln:
            problems.append("line %d: %r is not a plain relative path" % (n, raw))
            continue
        if ln not in layers:
            layers.append(ln)
    return layers, problems


def layer_of(cwd=None):
    """The declared layer a cwd is inside (the DEEPEST declared path that
    contains it), or ""."""
    cwd = cwd or os.getcwd()
    root = _git(["rev-parse", "--show-toplevel"], cwd)
    if not root:
        return ""
    rel = os.path.relpath(os.path.realpath(cwd), os.path.realpath(root)).replace(os.sep, "/")
    if rel == "." or rel.startswith(".."):
        return ""
    best = ""
    for layer in declared_layers(root)[0]:
        if (rel == layer or rel.startswith(layer + "/")) and len(layer) > len(best):
            best = layer
    return best


def is_layer_key(key):
    return LAYER_SEP in (key or "")


def split_key(key):
    """(root key, layer or "")."""
    root, _, layer = (key or "").partition(LAYER_SEP)
    return root, layer


def project_keys(cwd=None):
    """The project entries in a view, NARROWEST FIRST: [(key, reason)].
    Inside a declared layer: [remote#layer, remote]. Otherwise: [remote]."""
    rk, reason = root_key(cwd)
    if not rk:
        return [("", reason)]
    layer = layer_of(cwd)
    return ([(rk + LAYER_SEP + layer, ""), (rk, "")] if layer else [(rk, "")])


def project_key(cwd=None):
    """(key, reason) of the NARROWEST project here — the layer when the cwd
    is inside a declared one, else the repository. Where `write --scope
    project` lands by default."""
    return project_keys(cwd)[0]


def repo_root(cwd=None):
    return _git(["rev-parse", "--show-toplevel"], cwd or os.getcwd()) or ""


def agent_key():
    """(key, reason). Never a derived name — see _stem.actor()."""
    who = C.actor()
    if who:
        return who, ""
    return "", "no agent identity (%s unset)" % C.AUTHOR_ENV


def node_key():
    return (socket.gethostname() or "").split(".", 1)[0] or "unknown-host"


def harness():
    """Which agent harness this process runs under, or "" when nothing says.

    Recorded on writes as provenance only — no scope keys on it, so rehosting a
    session between Claude Code and Codex keeps every scope it had."""
    if os.environ.get("CLAUDECODE"):
        return "claude"
    for k in os.environ:
        if k.startswith("CODEX_"):
            return "codex"
    return ""


def writer():
    """Who is writing, captured now and stored verbatim — never re-resolved."""
    return {"actor": C.actor(),
            "role": (os.environ.get(C.AUTHOR_ROLE_ENV) or "").strip(),
            "harness": harness(),
            "host": node_key()}


def view(cwd=None):
    """The caller's view: [(scope, key, reason)], narrowest first.

    Every scope is present. `key` is "" with a reason when it cannot be keyed
    or is gated, so a reader can report it rather than lose it. Inside a
    declared layer there are TWO project entries, `remote#layer` then
    `remote` — the ruling's binding condition 1, without which root-scope
    knowledge would be invisible from every layer and option A would in
    effect be option B."""
    ak, ar = agent_key()
    return ([(PROJECT, k, r) for k, r in project_keys(cwd)]
            + [(AGENT, ak, ar), (NODE, node_key(), ""), (FABRIC, "", FABRIC_GATE)])


def rank(scope, key):
    """SKILL precedence, stated once (binding condition 2): layer project 0 >
    root project 1 > agent 2 > node 3 > fabric 4. Memory never uses this —
    memory is a union and scope is not an ordering key."""
    if scope == PROJECT:
        return 0 if is_layer_key(key) else 1
    return {AGENT: 2, NODE: 3, FABRIC: 4}.get(scope, 9)


def key_for(scope, cwd=None, root=False):
    """(key, reason) for writing into one scope from here — the NARROWEST
    entry of that scope, or with root=True the repository-wide project key
    (the stack-wide scope a layer can also see)."""
    if scope == PROJECT and root:
        return root_key(cwd)
    for s, k, r in view(cwd):
        if s == scope:
            return k, r
    return "", "unknown scope %r" % scope


def _selftest():
    ok = True

    def check(label, cond):
        nonlocal ok
        print("%s %s" % ("ok  " if cond else "FAIL", label))
        ok = ok and bool(cond)

    for url, want in [
        ("https://github.com/example/brainstem.git",
         "github.com/example/brainstem"),
        ("git@github.com:example/brainstem.git",
         "github.com/example/brainstem"),
        ("ssh://git@GitHub.com/example/ResumeWiz",
         "github.com/example/resumewiz"),
        ("ssh://git@git.example.org:2222/Team/Repo.git/",
         "git.example.org/Team/Repo"),
        ("https://user:tok@gitlab.com/A/B", "gitlab.com/A/B"),
        ("", ""),
        ("C:/work/repo", ""),
        ("/srv/git/repo.git", ""),
    ]:
        check("normalise %r -> %r" % (url, want), normalise_remote(url) == want)

    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="stem-scope-selftest-")
    try:
        check("not a repo: no key, and a reason",
              project_key(tmp) == ("", "cwd is not inside a git repository"))
        a = os.path.join(tmp, "a")
        b = os.path.join(tmp, "dead-name")
        for d in (a, b):
            os.makedirs(d)
            subprocess.run(["git", "init", "-q", d], check=True)
        k, _ = project_key(a)
        check("no origin: unkeyed, by realpath", k == UNKEYED + os.path.realpath(a))
        for d in (a, b):
            subprocess.run(["git", "-C", d, "remote", "add", "origin",
                            "git@github.com:You/Same.git"], check=True)
        check("two checkouts of one remote under different names are ONE project",
              project_key(a)[0] == project_key(b)[0] == "github.com/you/same")
        sub = os.path.join(a, "deep", "er")
        os.makedirs(sub)
        check("a subdirectory keys to its repo", project_key(sub)[0] == "github.com/you/same")

        # ---- M1: declared subprojects (monorepo ruling A, f1937c) ------------
        mono = os.path.join(tmp, "checkout-any-name")
        os.makedirs(mono)
        subprocess.run(["git", "init", "-q", mono], check=True)
        subprocess.run(["git", "-C", mono, "remote", "add", "origin",
                        "git@github.com:craigjmidwinter/galaxy-brain.git"], check=True)
        R = "github.com/craigjmidwinter/galaxy-brain"
        for d in ("brainstem/bin", "minds-eye", "galaxy-brain/galaxybrain", "tools"):
            os.makedirs(os.path.join(mono, d))
        check("M1.1 no .stem/projects: a subdirectory keys the remote alone — unchanged",
              project_key(os.path.join(mono, "brainstem", "bin"))[0] == R
              and [k for _s, k, _r in view(os.path.join(mono, "brainstem"))][:1] == [R])
        os.makedirs(os.path.join(mono, ".stem"))
        with open(os.path.join(mono, PROJECTS_FILE), "w", encoding="utf-8") as f:
            f.write("# layers of the stack\nbrainstem\n./minds-eye/\ngalaxy-brain\n"
                    "../escape\n/abs\n")
        check("M1.1 a cwd inside a declared path keys remote#layer",
              project_key(os.path.join(mono, "brainstem", "bin"))[0] == R + "#brainstem"
              and project_key(os.path.join(mono, "minds-eye"))[0] == R + "#minds-eye")
        check("M1.1 an undeclared directory still keys the remote alone",
              project_key(os.path.join(mono, "tools"))[0] == R)
        check("M1.1 the repo root keys the remote alone", project_key(mono)[0] == R)
        lay, probs = declared_layers(mono)
        check("M1.1 `..` and absolute declarations are refused and reported, never guessed",
              lay == ["brainstem", "minds-eye", "galaxy-brain"] and len(probs) == 2)
        moved = os.path.join(tmp, "renamed-checkout")
        os.rename(mono, moved)
        check("M1.1 renaming the checkout directory changes no key (the path is declared)",
              project_key(os.path.join(moved, "brainstem"))[0] == R + "#brainstem")
        v = view(os.path.join(moved, "brainstem", "bin"))
        pk = [k for sc, k, _r in v if sc == PROJECT]
        check("M1.2 BINDING: a layer's view holds BOTH remote#layer AND remote, narrowest first",
              pk == [R + "#brainstem", R])
        check("M1.2 ...and the root view holds only the remote",
              [k for sc, k, _r in view(moved) if sc == PROJECT] == [R])
        check("M1.3 precedence stated once: layer 0 > root 1 > agent 2 > node 3 > fabric 4",
              [rank(PROJECT, R + "#x"), rank(PROJECT, R), rank(AGENT, "a"),
               rank(NODE, "n"), rank(FABRIC, "")] == [0, 1, 2, 3, 4])
        check("M1 key_for(root=True) is the stack-wide key from inside a layer",
              key_for(PROJECT, os.path.join(moved, "brainstem"), root=True)[0] == R)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    saved = os.environ.pop(C.AUTHOR_ENV, None)
    saved_pane = os.environ.pop("TMUX_PANE", None)
    try:
        check("no KATRA_AUTHOR: agent is unkeyed with the reason",
              agent_key() == ("", "no agent identity (KATRA_AUTHOR unset)"))
        os.environ[C.AUTHOR_ENV] = "agent-a"
        check("KATRA_AUTHOR keys the agent", agent_key() == ("agent-a", ""))
        v = view(tmp)
        check("the view always has all four scopes, narrowest first",
              [s for s, _k, _r in v] == list(SCOPES))
        check("fabric is gated, with the reason", v[3][1] == "" and "gated" in v[3][2])
    finally:
        os.environ.pop(C.AUTHOR_ENV, None)
        if saved is not None:
            os.environ[C.AUTHOR_ENV] = saved
        if saved_pane is not None:
            os.environ["TMUX_PANE"] = saved_pane
    check("node key is a short hostname", node_key() and "." not in node_key())
    print("_stem_scope: %s" % ("ok" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_selftest())
