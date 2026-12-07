#!/usr/bin/env python3
"""Every brainstem/bin entry point makes stdout and stderr UTF-8 when it LOADS.

On Windows a pipe defaults to cp1252, so an em dash leaves a tool as byte 0x97 and a parent reading UTF-8 dies on
it (the real Windows run of rows 24/21). `_stem` fixes it for every tool that imports it (`_stem.utf8_stdio()`
runs at import); a tool that does not import `_stem` at load time must carry the same lines itself:

    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass

This check (an AST walk, not a grep) fails an entry point (a regular file in bin/ with a python shebang, name not
starting with `_`) that has neither, at MODULE level: an `import _stem` / `from _stem import ...` inside a function
or `if __name__` block does not run at load, and neither does a reconfigure inside a function. `--selftest` also
runs the real thing: each tool's own lines, extracted from its source, run in a child whose pipes default to cp1252
(PYTHONIOENCODING=cp1252, the Windows default made portable), and `import _stem` likewise; the arriving bytes must
be UTF-8 with no 0x97, and the control child with neither must show 0x97.

usage: utf8_stdio_lint.py [BIN_DIR]     exit 1 and one line per offence
       utf8_stdio_lint.py --selftest
"""
import ast
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BIN = os.path.join(os.path.dirname(HERE), "bin")


def _imports_stem(node):
    if isinstance(node, ast.Import):
        return any(a.name == "_stem" for a in node.names)
    return isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "_stem"


def _std(node):
    return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "sys"
            and node.attr in ("stdout", "stderr"))


def _utf8_loop(node):
    """A module-level `for s in (sys.stdout, sys.stderr): ... s.reconfigure(encoding="utf-8" ...)`."""
    if not (isinstance(node, ast.For) and isinstance(node.iter, (ast.Tuple, ast.List))):
        return False
    if sorted(e.attr for e in node.iter.elts if _std(e)) != ["stderr", "stdout"]:
        return False
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "reconfigure"):
            for k in n.keywords:
                if k.arg == "encoding" and isinstance(k.value, ast.Constant) and \
                        str(k.value.value).lower().replace("_", "-") == "utf-8":
                    return True
    return False


def covered(source, name="<src>"):
    """(how, node) where how is "_stem" | "loop" | None for what makes `source` UTF-8 at load; None if no parse."""
    try:
        tree = ast.parse(source, name)
    except SyntaxError:
        return None, None
    for node in tree.body:
        if _imports_stem(node):
            return "_stem", node
        if _utf8_loop(node):
            return "loop", node
    return False, None


def entry_points(bin_dir):
    for fn in sorted(os.listdir(bin_dir)):
        path = os.path.join(bin_dir, fn)
        if fn.startswith("_") or os.path.islink(path) or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        if raw.startswith(b"#!") and b"python" in raw.split(b"\n", 1)[0]:
            yield fn, raw.decode("utf-8", "replace")


def check(bin_dir):
    bad = []
    for fn, src in entry_points(bin_dir):
        how, _node = covered(src, fn)
        if how is None:
            bad.append("%s: does not parse" % fn)
        elif not how:
            bad.append("%s: neither a module-level `import _stem` nor the UTF-8 stdout/stderr loop" % fn)
    return bad


def _child_bytes(code, bin_dir):
    """What a child writes to a pipe whose default encoding is cp1252: (stdout bytes, stderr bytes)."""
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    env.pop("PYTHONUTF8", None)
    p = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                       cwd=bin_dir)
    return p.stdout, p.stderr


WRITE = "import sys\nsys.stdout.write('o \\u2014\\n'); sys.stdout.flush(); sys.stderr.write('e \\u2014\\n')\n"


def _utf8_ok(out, err):
    return b"\xe2\x80\x94" in out and b"\xe2\x80\x94" in err and b"\x97" not in out + err


def _selftest(bin_dir):
    loop = ('import sys\nfor _stream in (sys.stdout, sys.stderr):\n    try:\n        _stream.reconfigure('
            'encoding="utf-8", errors="replace")\n    except (AttributeError, ValueError, OSError):\n        pass\n')
    cases = {
        "import sys\nimport _stem as C\n": "_stem",
        "import sys\nfrom _stem import tmux\n": "_stem",
        loop: "loop",
        "import sys\nfor s in [sys.stderr, sys.stdout]:\n    s.reconfigure(encoding='UTF-8')\n": "loop",
        "def main():\n    import _stem\n": False,
        "if __name__ == '__main__':\n    import _stem\n": False,
        "import sys\ndef f():\n" + "\n".join("    " + l for l in loop.splitlines()[1:]) + "\n": False,
        "import sys\nfor s in (sys.stdout, sys.stderr):\n    s.reconfigure(encoding='cp1252')\n": False,
        "import sys\nfor s in (sys.stdout,):\n    s.reconfigure(encoding='utf-8')\n": False,
        "import json\n": False,
    }
    for src, want in cases.items():
        got = covered(src)[0]
        assert got == want, (src, got, want)
    assert covered("def (:")[0] is None
    d = tempfile.mkdtemp()
    try:
        for name, body in (("bad", "#!/usr/bin/env python3\nimport json\n"), ("good", "#!/usr/bin/env python3\nimport _stem\n"),
                           ("shell", "#!/bin/sh\necho hi\n")):
            with open(os.path.join(d, name), "w", encoding="utf-8", newline="") as f:
                f.write(body)
        bad = check(d)
        assert len(bad) == 1 and bad[0].startswith("bad:"), bad
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    out, err = _child_bytes(WRITE, bin_dir)
    assert b"\x97" in out + err, "the control child must show the cp1252 byte 0x97: %r %r" % (out, err)
    ran = 0
    out, err = _child_bytes("import sys; sys.path.insert(0, %r)\nimport _stem\n%s" % (bin_dir, WRITE), bin_dir)
    assert _utf8_ok(out, err), ("import _stem", out, err)
    for fn, src in entry_points(bin_dir):
        how, node = covered(src, fn)
        if how != "loop":
            continue
        snippet = "import sys\n" + ast.get_source_segment(src, node) + "\n" + WRITE
        out, err = _child_bytes(snippet, bin_dir)
        assert _utf8_ok(out, err), (fn, out, err)
        ran += 1
    print("utf8_stdio_lint: selftest ok (a cp1252 pipe shows 0x97 without the lines; import _stem and %d tools' own "
          "loops arrive as UTF-8)" % ran)
    return 0


def main(argv):
    if argv[1:2] == ["--selftest"]:
        return _selftest(DEFAULT_BIN)
    bin_dir = argv[1] if len(argv) > 1 else DEFAULT_BIN
    bad = check(bin_dir)
    for line in bad:
        print(line)
    if bad:
        print("utf8_stdio_lint: %d entry point(s) leave a Windows pipe at cp1252; import _stem at module level or "
              "carry the reconfigure loop" % len(bad))
        return 1
    print("utf8_stdio_lint: every entry point in %s is UTF-8 on stdout and stderr at load" % os.path.basename(bin_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
