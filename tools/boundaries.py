#!/usr/bin/env python3
"""tools/boundaries.py — the import-boundary gate for the galaxy-brain monorepo.

    python3 tools/boundaries.py check ROOT [--map docs/BOUNDARIES.md] [--json]
    python3 tools/boundaries.py --selftest

ROOT holds the three layers as galaxy-brain/, brainstem/ and minds-eye/. This
is monorepo task M2: a maintainer's first condition for the operator's monorepo ruling is
that an enforced boundary lands in the same change and is proven to fire,
because in one repository a cross-layer reach stops being a dependency
someone notices and becomes a relative import.

WHAT COUNTS AS AN EDGE — parsed, never grepped:
  * every `import X` / `from X import Y` (stdlib `ast`), resolved to a dotted
    name and attributed to the layer whose package it names;
  * every string that INVOKES another layer's CLI: a non-docstring literal
    whose first token is one of that layer's `bin/` commands (or `.cmd`).
    Three names are also ordinary words (`cockpit`, `perch`, `stem`; see
    boundaries.json). Those count only when handed to subprocess, os.exec*,
    os.system, os.popen or shutil.which, because 27 of brainstem's "perch"
    literals are session names in test fixtures.

DEFAULT DENY. An edge is allowed only by an entry in tools/boundaries.json,
and every entry quotes the map verbatim. The map is docs/BOUNDARIES.md at the
monorepo root: what each layer owns and refuses, owned by this repository and
pinned by sha256 in boundaries.json. `--map` checks every quote, and the pin,
against it; editing the map means re-reading the citations and re-pinning in
the same commit. Without `--map`, `check ROOT` uses ROOT/docs/BOUNDARIES.md
when it exists; with no map at all the edges are still enforced, and the
output says the citations went unchecked.

The same file ships as brainstem/tools/boundaries.py. Its boundaries.json
sets map.repo_root_from_tools to "../..", so inside the monorepo its selftest
verifies the same docs/BOUNDARIES.md; in a standalone brainstem checkout there
is no map, and the selftest proves the citation logic on a fixture map and
says, in its last line, that the real-map check runs in the monorepo.

EXIT: 0 clean · 1 forbidden edge · 2 unparseable file or bad config ·
3 a citation is not in the map (or the map's hash moved).

WHAT IT CANNOT SEE, stated: an allowed CLI's subcommand. `fab` is allowed as
a read surface, and the gate cannot tell `fab jobs` from a write, if one
existed. Nor can it see a dynamic import (`importlib.import_module(var)`), an
HTTP call, or a path built at runtime. It is a floor, not a proof of
isolation.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
CONFIG = os.path.join(HERE, "boundaries.json")
SELF = os.path.realpath(__file__)
with open(SELF, "rb") as _fh:
    SELF_SHA = hashlib.sha256(_fh.read()).hexdigest()
SKIP_DIRS = {".git", "__pycache__", ".claude", "node_modules", ".venv"}
EXEC_CALLS = {("subprocess", f) for f in ("run", "call", "check_call", "check_output", "Popen")} | {
    ("os", f) for f in ("system", "popen", "execv", "execvp", "execvpe", "execl", "execlp",
                        "spawnv", "spawnvp", "spawnl", "spawnlp")} | {("shutil", "which")}


def load(path=CONFIG):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def py_files(root):
    """Every .py file, plus every extensionless python script in a bin/ —
    this fleet's commands are mostly those."""
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in SKIP_DIRS)
        for f in sorted(fn):
            p = os.path.join(dp, f)
            if os.path.islink(p):
                continue
            if f.endswith(".py"):
                yield p
            elif os.path.basename(dp) == "bin" and "." not in f:
                try:
                    with open(p, "rb") as fh:
                        head = fh.readline()
                except OSError:
                    continue
                if head.startswith(b"#!") and b"python" in head:
                    yield p


def layer_clis(root, cfg):
    """{command: layer} from each layer's bin/ — derived, not listed."""
    out = {}
    for name, spec in cfg["layers"].items():
        b = os.path.join(root, spec["path"], "bin")
        try:
            entries = os.listdir(b)
        except OSError:
            continue
        for e in entries:
            if e.startswith((".", "_")) or e.endswith(".py") or e == "__pycache__":
                continue
            out[e] = name
            out[e + ".cmd"] = name
    return out


def package_layer(dotted, cfg):
    top = dotted.split(".", 1)[0]
    for name, spec in cfg["layers"].items():
        for pkg in spec["packages"]:
            if top == pkg or top.startswith(pkg + "_"):
                return name
    return None


def _sha_of(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return ""


def _docstring_ids(tree):
    ids = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and n.body and isinstance(n.body[0], ast.Expr) \
                and isinstance(n.body[0].value, ast.Constant) \
                and isinstance(n.body[0].value.value, str):
            ids.add(id(n.body[0].value))
    return ids


def _exec_arg_ids(tree):
    """Constants handed to an exec-like call: the first arg, or the first
    element of a list/tuple first arg."""
    ids = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or not n.args:
            continue
        f = n.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                and (f.value.id, f.attr) in EXEC_CALLS:
            a = n.args[0]
            if isinstance(a, (ast.List, ast.Tuple)) and a.elts:
                a = a.elts[0]
            if isinstance(a, ast.Constant):
                ids.add(id(a))
    return ids


def edges(root, cfg):
    """(edges, errors). An edge is {from, to, kind, name, file, line}."""
    clis = layer_clis(root, cfg)
    ambiguous = set(cfg.get("ambiguous_cli_names", {}))
    gate_copies = set(cfg.get("gate_copies", {}))
    found, errors = [], []
    for layer, spec in cfg["layers"].items():
        lroot = os.path.join(root, spec["path"])
        if not os.path.isdir(lroot):
            errors.append("layer %s: %s is not a directory" % (layer, lroot))
            continue
        for p in py_files(lroot):
            rel = os.path.relpath(p, root)
            if os.path.realpath(p) == SELF or (
                    rel.replace(os.sep, "/") in gate_copies and _sha_of(p) == SELF_SHA):
                # The ONE file excused, by identity: this gate's selftest
                # fixtures spell forbidden edges on purpose. A copy elsewhere
                # is scanned, unless boundaries.json names its path under
                # "gate_copies" (the monorepo carries brainstem's copy) AND it
                # is byte-identical to this file. An edited or unnamed copy is
                # not the gate, and its fixtures fire.
                continue
            try:
                with open(p, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read(), filename=rel)
            except (SyntaxError, ValueError, UnicodeDecodeError) as e:
                # A file the gate cannot parse is a file it cannot vouch for.
                errors.append("%s: unparseable (%s)" % (rel, e.__class__.__name__))
                continue
            docs, execs = _docstring_ids(tree), _exec_arg_ids(tree)
            for n in ast.walk(tree):
                names = []
                if isinstance(n, ast.Import):
                    names = [a.name for a in n.names]
                elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                    names = ["%s.%s" % (n.module, a.name) for a in n.names]
                for dotted in names:
                    to = package_layer(dotted, cfg)
                    if to and to != layer:
                        found.append({"from": layer, "to": to, "kind": "import",
                                      "name": dotted, "file": rel, "line": n.lineno})
                if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                        and id(n) not in docs:
                    tok = n.value.strip().split(" ", 1)[0] if n.value.strip() else ""
                    to = clis.get(tok)
                    if not to or to == layer:
                        continue
                    if tok.replace(".cmd", "") in ambiguous and id(n) not in execs:
                        continue
                    found.append({"from": layer, "to": to, "kind": "cli",
                                  "name": tok.replace(".cmd", ""), "file": rel,
                                  "line": n.lineno})
    return found, errors


def allowed(edge, cfg):
    for a in cfg["allow"]:
        if (a["from"], a["to"], a["kind"]) != (edge["from"], edge["to"], edge["kind"]):
            continue
        if edge["kind"] == "import":
            # Allowing `galaxybrain.bus` allows `from galaxybrain import bus`
            # and `import galaxybrain.bus`, never `galaxybrain.runner`.
            if edge["name"] == a["name"] or edge["name"].startswith(a["name"] + "."):
                return a
        elif edge["name"] == a["name"]:
            return a
    return None


def _norm(text):
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def check_map(cfg, map_path):
    """[problems] — every cited phrase must be in the map, and the pinned
    hash must still match (a moved map is re-verified, not trusted)."""
    with open(map_path, "rb") as f:
        raw = f.read()
    text = _norm(raw.decode("utf-8", "replace"))
    probs = []
    got = hashlib.sha256(raw).hexdigest()
    if got != cfg["map"]["sha256"]:
        probs.append("map sha256 is %s, pinned %s — the map moved; re-read the "
                     "citations and re-pin" % (got[:16], cfg["map"]["sha256"][:16]))
    for group in cfg.get("refusals", []) + cfg["allow"]:
        for c in group.get("cites", []):
            if _norm(c) not in text:
                probs.append("cited phrase not in the map: %r" % c)
    return probs


def repo_map(cfg):
    """(root, map path) for the monorepo this copy of the gate sits in, or
    (None, None) when it is not inside one (a standalone brainstem checkout).
    map.repo_root_from_tools is relative to this file's directory."""
    root = os.path.normpath(os.path.join(HERE, cfg["map"].get("repo_root_from_tools", "..")))
    if all(os.path.isdir(os.path.join(root, spec["path"])) for spec in cfg["layers"].values()):
        return root, os.path.join(root, cfg["map"]["name"])
    return None, None


def run(root, cfg, map_path=None):
    found, errors = edges(root, cfg)
    bad = [e for e in found if not allowed(e, cfg)]
    ok = [dict(e, allowed_by=allowed(e, cfg)["name"]) for e in found if allowed(e, cfg)]
    cites = check_map(cfg, map_path) if map_path else None
    code = 2 if errors else 1 if bad else 3 if cites else 0
    return {"forbidden": bad, "allowed": ok, "errors": errors, "citations": cites,
            "exit": code}


def render(r):
    lines = []
    for e in r["errors"]:
        lines.append("ERROR %s" % e)
    for e in r["forbidden"]:
        lines.append("FORBIDDEN %s -> %s %s %s  (%s:%d)" % (
            e["from"], e["to"], e["kind"], e["name"], e["file"], e["line"]))
    seen = sorted({(e["from"], e["to"], e["kind"], e["name"]) for e in r["allowed"]})
    lines.append("%d allowed edge kind(s): %s" % (
        len(seen), "; ".join("%s->%s %s %s" % s for s in seen) or "none"))
    if r["citations"] is None:
        lines.append("citations UNCHECKED — pass --map docs/BOUNDARIES.md to verify them")
    elif r["citations"]:
        lines.extend("CITATION %s" % p for p in r["citations"])
    else:
        lines.append("citations verified against the map (sha256 pinned)")
    lines.append({0: "boundaries: clean", 1: "boundaries: FORBIDDEN EDGE",
                  2: "boundaries: CANNOT VOUCH (unparseable or misconfigured)",
                  3: "boundaries: CITATIONS DO NOT MATCH THE MAP"}[r["exit"]])
    return "\n".join(lines)


def main(argv):
    ap = argparse.ArgumentParser(prog="boundaries", description="the import-boundary gate")
    ap.add_argument("verb", nargs="?", help="check")
    ap.add_argument("root", nargs="?", help="the monorepo root")
    ap.add_argument("--map", default=None,
                    help="the map to verify citations against "
                         "(default: ROOT/docs/BOUNDARIES.md when it exists)")
    ap.add_argument("--config", default=CONFIG)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_intermixed_args(argv)
    if a.selftest:
        return _selftest()
    if a.verb != "check" or not a.root:
        ap.print_help()
        return 2
    cfg = load(a.config)
    map_path = a.map
    if map_path is None:
        candidate = os.path.join(a.root, cfg["map"]["name"])
        map_path = candidate if os.path.isfile(candidate) else None
    r = run(a.root, cfg, map_path)
    print(json.dumps(r, indent=2) if a.json else render(r))
    return r["exit"]


# ----- selftest ------------------------------------------------------------------

def _selftest():
    import shutil
    import tempfile
    ok = True
    standalone = False

    def check(label, cond):
        nonlocal ok
        print("%s %s" % ("ok  " if cond else "FAIL", label))
        ok = ok and bool(cond)

    cfg = load()
    tmp = tempfile.mkdtemp(prefix="boundaries-selftest-")

    def put(rel, text, mode=0o644):
        p = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, mode)
        return p

    try:
        # A miniature monorepo carrying exactly the edges the allowlist allows.
        for cmd in ("gb", "fab", "gbd"):
            put("galaxy-brain/bin/" + cmd, "#!/usr/bin/env python3\n", 0o755)
        put("galaxy-brain/galaxybrain/__init__.py",
            "COCKPIT = 'cockpit'  # the state-home name, not a command\n")
        for cmd in ("stem-send", "stemd", "stem-board-tui", "cockpit-board-tui", "cockpit"):
            put("brainstem/bin/" + cmd, "#!/usr/bin/env python3\n", 0o755)
        put("brainstem/bin/_stem.py", "X = 1\n")
        put("brainstem/bin/stem-codex-hook",
            "#!/usr/bin/env python3\nfrom galaxybrain import bus\n"
            "ROWS = [('perch', 1, '@9')]  # a session name in a fixture\n"
            "subprocess.run(['fab', 'jobs', '--json'])\n", 0o755)
        for cmd in ("eye", "perch"):
            put("minds-eye/bin/" + cmd, "#!/usr/bin/env python3\n", 0o755)
        put("minds-eye/mindseye/skein.py",
            "from galaxybrain import ensure_dir, state_home, labels\n"
            "from galaxybrain.tui import observe\n"
            "from galaxybrain.tui.screen import MIN_COLS\n"
            "BOARD_COMMAND = 'cockpit-board-tui'\n"
            "NAV = shutil.which('fab') or 'gb'\n")
        base = run(tmp, cfg)
        check("the allowed shape is clean (exit 0)", base["exit"] == 0)
        check("...and every allowed edge was actually SEEN, not silently skipped",
              {(e["from"], e["name"]) for e in base["allowed"]} >= {
                  ("brainstem", "galaxybrain.bus"), ("brainstem", "fab"),
                  ("minds-eye", "galaxybrain.tui.screen.MIN_COLS"),
                  ("minds-eye", "cockpit-board-tui"), ("minds-eye", "fab")})
        check("ambiguous names used as data are not edges ('cockpit' state home, "
              "'perch' session tuple)", base["forbidden"] == [])

        # PROVEN TO FIRE, PER EDGE: inject, assert non-zero, restore, assert green.
        injections = [
            ("galaxy-brain imports brainstem", "galaxy-brain/galaxybrain/x.py", "import _stem\n"),
            ("galaxy-brain imports minds-eye", "galaxy-brain/galaxybrain/x.py",
             "from mindseye import skein\n"),
            ("galaxy-brain invokes a stem command (argv list)", "galaxy-brain/galaxybrain/x.py",
             "subprocess.run(['stem-send', 'x', 'hi'])\n"),
            ("galaxy-brain invokes stemd (shell string)", "galaxy-brain/galaxybrain/x.py",
             "os.system('stemd --restart')\n"),
            ("galaxy-brain invokes the ambiguous 'cockpit' through subprocess",
             "galaxy-brain/galaxybrain/x.py", "subprocess.run(['cockpit'])\n"),
            ("brainstem imports galaxybrain beyond the bus", "brainstem/bin/_stem_x.py",
             "from galaxybrain import runner\n"),
            ("brainstem imports a galaxybrain.bus-lookalike submodule path",
             "brainstem/bin/_stem_x.py", "import galaxybrain.busybox\n"),
            ("brainstem imports minds-eye", "brainstem/bin/_stem_x.py", "import mindseye\n"),
            ("brainstem invokes a minds-eye command", "brainstem/bin/_stem_x.py",
             "subprocess.run(['eye', 'open'])\n"),
            ("minds-eye adds a SIXTH galaxybrain import", "minds-eye/mindseye/y.py",
             "from galaxybrain import runner\n"),
            ("minds-eye imports brainstem", "minds-eye/mindseye/y.py", "import _stem\n"),
            ("minds-eye invokes a brainstem WRITE command", "minds-eye/mindseye/y.py",
             "subprocess.run(['stem-send', 'x', 'hi'])\n"),
        ]
        for label, rel, text in injections:
            p = put(rel, text)
            r = run(tmp, cfg)
            fired = r["exit"] == 1 and any(e["file"] == rel for e in r["forbidden"])
            os.remove(p)
            restored = run(tmp, cfg)["exit"] == 0
            check("fires: %s — non-zero, then green once restored" % label, fired and restored)

        with open(SELF, encoding="utf-8") as fh:
            p = put("brainstem/bin/_stem_copy_of_gate.py", fh.read())
        check("the self-exclusion is by identity: a COPY of the gate inside a layer is "
              "scanned (and its fixtures fire)", run(tmp, cfg)["exit"] == 1)
        os.remove(p)

        p = put("galaxy-brain/galaxybrain/broken.py", "def (:\n")
        check("an unparseable file is exit 2 — the gate cannot vouch for it",
              run(tmp, cfg)["exit"] == 2)
        os.remove(p)

        # THE MAP: every citation must be in it, and its hash pinned. The logic
        # is proven on fixture maps first, so it is tested in every checkout.
        fake = put("BOUNDARIES.md", "nothing the allowlist cites\n")
        r = run(tmp, cfg, fake)
        check("citations absent from a map: exit 3, each phrase named",
              r["exit"] == 3 and any("cited phrase" in c for c in r["citations"]))
        phrases = [c for g in cfg.get("refusals", []) + cfg["allow"] for c in g.get("cites", [])]
        body = "".join("A sentence that says %s,\nwrapped.\n" % c for c in phrases)
        fixture = put("fixture-map.md", body)
        with open(fixture, "rb") as fh:
            pinned = hashlib.sha256(fh.read()).hexdigest()
        fcfg = dict(cfg, map=dict(cfg["map"], sha256=pinned))
        r = run(tmp, fcfg, fixture)
        check("a fixture map carrying every cited phrase, its hash pinned: verified, exit 0",
              phrases and r["citations"] == [] and r["exit"] == 0)
        put("fixture-map.md", body + "one more line\n")
        r = run(tmp, fcfg, fixture)
        check("the same map with its bytes moved: exit 3 on the pin, every phrase still present",
              r["exit"] == 3 and len(r["citations"]) == 1 and "sha256" in r["citations"][0])

        # THE REAL MAP: docs/BOUNDARIES.md at the monorepo root.
        mono, real = repo_map(cfg)
        if mono is None:
            standalone = True
            print("note real map not checked: no monorepo around this checkout; "
                  "the real-map check runs in the monorepo")
        else:
            check("the map docs/BOUNDARIES.md is present at the monorepo root",
                  os.path.isfile(real))
            if os.path.isfile(real):
                r = run(tmp, cfg, real)
                check("against the real map: every citation found and the hash matches",
                      r["citations"] == [] and r["exit"] == 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("boundaries: %s" % ("FAILED" if not ok else "ok (fixture maps only; standalone checkout, "
                              "the real-map check runs in the monorepo)" if standalone else "ok"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
