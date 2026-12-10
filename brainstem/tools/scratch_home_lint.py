#!/usr/bin/env python3
"""Every place in brainstem/bin that sets HOME also sets USERPROFILE (or calls _stem.scratch_home).

On Windows expanduser("~") reads USERPROFILE, not HOME. A selftest or a child that points HOME at a scratch
directory and nothing else leaves ~ at the REAL profile there. stem-skill's selftest wrote skills into the
operator's own ~/.agents/skills on the real Windows machine that way (717a8d7), and stem-accounts and seven
more tools had the same pattern. _stem.scratch_home(path) returns both keys; this lint holds bin/ to it.

The check is an AST walk, one scope (a function, or the module) at a time. A scope that sets HOME by any of
  os.environ["HOME"] = ...            a HOME= keyword (dict(...), env.update(...), ...)
  a {"HOME": ...} dict literal
must also set USERPROFILE (by any of the same forms) or call scratch_home(...). Reading HOME is fine.

usage: scratch_home_lint.py [DIR ...]     exit 1 and one line per scope that sets HOME alone
       (default: brainstem/bin; run-tests.sh also passes brainstem/tools and the repo's tools/)
       scratch_home_lint.py --selftest
"""
import ast
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BIN = os.path.join(os.path.dirname(HERE), "bin")


def _sets(node, key):
    """True when `node` (one AST node) sets environment key `key`."""
    if isinstance(node, (ast.Assign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for t in targets:
            # Python 3.8 wraps a subscript's key in ast.Index (gone from 3.9): unwrap it, so the 3.8 floor reads the same.
            sl = t.slice.value if isinstance(t, ast.Subscript) and type(t.slice).__name__ == "Index" else getattr(t, "slice", None)
            if isinstance(t, ast.Subscript) and isinstance(sl, ast.Constant) and sl.value == key:
                return True
    if isinstance(node, ast.Call) and any(k.arg == key for k in node.keywords):
        return True
    if isinstance(node, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == key for k in node.keys):
        return True
    return False


def _calls_helper(node):
    return isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Attribute) and node.func.attr == "scratch_home")
        or (isinstance(node.func, ast.Name) and node.func.id == "scratch_home"))


def _own_nodes(scope):
    """The nodes of `scope` that are not inside a nested function or class (those are their own scope)."""
    out, stack = [], list(ast.iter_child_nodes(scope))
    while stack:
        n = stack.pop()
        out.append(n)
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(n))
    return out


def offences(source, name="<src>"):
    try:
        tree = ast.parse(source, name)
    except SyntaxError:
        return None
    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    out = []
    for scope in scopes:
        nodes = _own_nodes(scope)
        home = [n for n in nodes if _sets(n, "HOME")]
        if not home:
            continue
        if any(_sets(n, "USERPROFILE") or _calls_helper(n) for n in nodes):
            continue
        out.append((min(getattr(n, "lineno", 0) for n in home), getattr(scope, "name", "<module>")))
    return sorted(out)


def check(bin_dir):
    bad = []
    if not os.path.isdir(bin_dir):
        return bad
    for fn in sorted(os.listdir(bin_dir)):
        path = os.path.join(bin_dir, fn)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        if not (fn.endswith(".py") or raw.startswith(b"#!") and b"python" in raw.split(b"\n", 1)[0]):
            continue
        for line, scope in offences(raw.decode("utf-8", "replace"), path) or ():
            bad.append("%s:%d: %s sets HOME without USERPROFILE (use _stem.scratch_home, or set both)"
                       % (os.path.relpath(path), line, scope))
    return bad


def _selftest():
    cases = {
        "import os\nos.environ['HOME'] = '/s'\n": 1,
        "def f(e):\n    e.update(HOME='/s')\n": 1,
        "def f():\n    return dict(PATH='x', HOME='/s')\n": 1,
        "def f():\n    return {'HOME': '/s', 'PATH': 'x'}\n": 1,
        "import os\nos.environ['HOME'] = '/s'\nos.environ['USERPROFILE'] = '/s'\n": 0,
        "def f(e):\n    e.update(HOME='/s', USERPROFILE='/s')\n": 0,
        "def f(e):\n    e.update(C.scratch_home('/s'))\n": 0,
        "def f():\n    return {'HOME': '/s', 'USERPROFILE': '/s'}\n": 0,
        "import os\nx = os.environ.get('HOME')\n": 0,
        # the inner function is its own scope: USERPROFILE outside it does not cover it
        "def f():\n    import os\n    os.environ['USERPROFILE'] = '/s'\n    def g(e):\n        e.update(HOME='/s')\n": 1,
    }
    for src, want in cases.items():
        got = len(offences(src))
        assert got == want, (src, got, want)
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "tool"), "w", encoding="utf-8", newline="") as f:
            f.write("#!/usr/bin/env python3\ndef t(e):\n    e.update(HOME='/s')\n")
        bad = check(d)
        assert len(bad) == 1 and bad[0].split(":")[0].endswith("tool") and ":3:" in bad[0], bad
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    print("scratch_home_lint: selftest ok (%d cases)" % len(cases))
    return 0


def main(argv):
    if argv[1:2] == ["--selftest"]:
        return _selftest()
    dirs = argv[1:] or [DEFAULT_BIN]
    bad = []
    for d in dirs:
        bad += check(d)
    for line in bad:
        print(line)
    if bad:
        print("scratch_home_lint: %d scope(s) set HOME without USERPROFILE" % len(bad))
        return 1
    print("scratch_home_lint: every HOME set in %s sets USERPROFILE too"
          % ", ".join(os.path.relpath(d) for d in dirs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
