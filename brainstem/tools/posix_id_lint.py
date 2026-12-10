#!/usr/bin/env python3
"""No bare POSIX identity calls in brainstem/bin: os.getuid(), os.geteuid() and `pwd` raise on Windows.

Finding 9 (the real Windows run R18 at gb 7db7117 stopped on a bare os.getuid() in stemd's selftest,
and stem-notify, stem-artifact, _stem_accounts and stem-pin had the same in production). Windows has
no uid and no `pwd`, so each of those is an AttributeError or ImportError the moment it is reached.
An owner check must go through _stem_winacl (trust_problem / private_problem: the owner and ACL by SID
on Windows), the uid through _stem_winacl.uid(), a home directory through _stem_winacl.real_home().

The check is an AST walk. A call to os.getuid / os.geteuid, or an `import pwd`, is allowed only when it
is GUARDED:
  - an enclosing if / while / ternary / boolean expression / assert tests hasattr(os, "getuid" or
    "geteuid"), os.name, sys.platform or AF_UNIX;
  - an enclosing try catches ImportError, AttributeError or Exception;
  - an earlier statement of the same function is `if <one of those>: return / raise / sys.exit`.
Files allowed whole are in ALLOWED, each with its reason.

usage: posix_id_lint.py [BIN_DIR]      exit 1 and one line per bare call
       posix_id_lint.py --selftest
"""
import ast
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BIN = os.path.join(os.path.dirname(HERE), "bin")

#: Whole files that may call them, and why.
ALLOWED = {
    "_stem_winacl.py": "the one helper that reads the uid and the password database, guarded inside",
    "_stem_ops.py": "the ops broker: a POSIX service model (root, stemops, SSH door); Windows ruling pending",
    "stem-ops": "the ops broker's client, as above",
    "stem-opsd": "the ops broker's daemon, as above",
}
GUARD_WORDS = ('hasattr(os, "getuid")', "hasattr(os, 'getuid')", 'hasattr(os, "geteuid")',
               "hasattr(os, 'geteuid')", "os.name", "sys.platform", "AF_UNIX")
CATCHES = ("ImportError", "ModuleNotFoundError", "AttributeError", "Exception", "BaseException")


def _guard(expr):
    text = ast.unparse(expr)
    return any(w in text for w in GUARD_WORDS)


def _bare(node):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "os" \
            and node.func.attr in ("getuid", "geteuid"):
        return "os.%s()" % node.func.attr
    if isinstance(node, ast.Import) and any(a.name == "pwd" for a in node.names):
        return "import pwd"
    if isinstance(node, ast.ImportFrom) and node.module == "pwd":
        return "from pwd import"
    return None


def _exits(body):
    last = body[-1] if body else None
    if isinstance(last, (ast.Return, ast.Raise)):
        return True
    return isinstance(last, ast.Expr) and isinstance(last.value, ast.Call) and \
        "exit" in ast.unparse(last.value.func)


def offences(source, name="<src>"):
    try:
        tree = ast.parse(source, name)
    except SyntaxError:
        return None
    parent = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    out = []
    for node in ast.walk(tree):
        what = _bare(node)
        if not what:
            continue
        ok, cur = False, node
        while cur in parent and not ok:
            up = parent[cur]
            if isinstance(up, (ast.If, ast.While, ast.IfExp, ast.Assert)) and _guard(up.test):
                ok = True
            elif isinstance(up, ast.BoolOp) and any(_guard(v) for v in up.values if v is not cur):
                ok = True
            elif isinstance(up, ast.Try) and cur in up.body and any(
                    h.type is None or any(c in ast.unparse(h.type) for c in CATCHES)
                    for h in up.handlers):
                ok = True
            elif isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for stmt in up.body:
                    if stmt.lineno >= node.lineno:
                        break
                    if isinstance(stmt, ast.If) and _guard(stmt.test) and _exits(stmt.body):
                        ok = True
                        break
            cur = up
        if not ok:
            out.append((node.lineno, what))
    return sorted(out)


def check(bin_dir):
    bad = []
    for fn in sorted(os.listdir(bin_dir)):
        path = os.path.join(bin_dir, fn)
        if fn in ALLOWED or os.path.islink(path) or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        if not (fn.endswith(".py") or raw.startswith(b"#!") and b"python" in raw.split(b"\n", 1)[0]):
            continue
        for line, what in offences(raw.decode("utf-8", "replace"), path) or ():
            bad.append("%s:%d: bare %s (it raises on Windows; use _stem_winacl)" % (fn, line, what))
    return bad


def _selftest():
    cases = {
        "import os\nos.getuid()\n": 1,
        "import pwd\n": 1,
        "from pwd import getpwuid\n": 1,
        "import os\nif hasattr(os, 'getuid'):\n    os.getuid()\n": 0,
        "import os\nx = os.getuid() if hasattr(os, 'getuid') else None\n": 0,
        "import os\nx = hasattr(os, 'geteuid') and os.geteuid() == 0\n": 0,
        "try:\n    import pwd\nexcept ImportError:\n    pwd = None\n": 0,
        "import os\ntry:\n    os.getuid()\nexcept AttributeError:\n    pass\n": 0,
        "import os\ndef f():\n    if os.name == 'nt':\n        return 1\n    return os.getuid()\n": 0,
        "import os\ndef f():\n    if os.name == 'nt':\n        pass\n    return os.getuid()\n": 1,
        "import os\ntry:\n    os.getuid()\nexcept ValueError:\n    pass\n": 1,
        "import os\ngetattr(os, 'getuid', lambda: 0)()\n": 0,
    }
    for src, want in cases.items():
        got = len(offences(src))
        assert got == want, (src, got, want)
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "tool"), "w", encoding="utf-8", newline="") as f:
            f.write("#!/usr/bin/env python3\nimport os\nos.geteuid()\n")
        with open(os.path.join(d, "_stem_ops.py"), "w", encoding="utf-8", newline="") as f:
            f.write("import pwd\n")
        bad = check(d)
        assert len(bad) == 1 and bad[0].startswith("tool:3:"), bad
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    print("posix_id_lint: selftest ok (%d cases)" % len(cases))
    return 0


def main(argv):
    if not hasattr(ast, "unparse"):
        # ast.unparse is 3.9+. This is a maintainers' lint over bin/, not a runtime path: on the 3.8 floor it says so and
        # passes, and the 3.12 and 3.14 cells run it in full.
        print("posix_id_lint: skipped on Python %d.%d (needs ast.unparse, 3.9+); the 3.12 and 3.14 cells run it"
              % sys.version_info[:2])
        return 0
    if argv[1:2] == ["--selftest"]:
        return _selftest()
    bin_dir = argv[1] if len(argv) > 1 else DEFAULT_BIN
    bad = check(bin_dir)
    for line in bad:
        print(line)
    if bad:
        print("posix_id_lint: %d bare POSIX identity call(s)" % len(bad))
        return 1
    print("posix_id_lint: no bare os.getuid / os.geteuid / pwd in %s (outside %d allowed files)"
          % (os.path.basename(bin_dir), len(ALLOWED)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
