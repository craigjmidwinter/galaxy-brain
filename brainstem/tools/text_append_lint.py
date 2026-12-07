#!/usr/bin/env python3
"""Every text-mode APPEND in brainstem/bin names its newline.

The bus, the board and every other .jsonl here are read by BYTE OFFSET: a cursor, an SSE `id:`, a
`--since` mark. Python's text mode writes "\\n" as "\\r\\n" on Windows unless the open() passes
`newline=`, so each line there grows by a byte and every offset after it drifts (the real Windows
run R18 at gb c194b6e: stemd's selftest expected offset 2461 and got 2462). An append is how all
of those files grow, so an append that does not say `newline=""` (or write bytes, "ab") is the bug.

The check is an AST walk, not a grep: `open(...)`, `io.open(...)` and `os.fdopen(...)` calls whose
mode is a string literal (or an `x if c else y` of literals) containing "a" and not "b", with no
`newline=` keyword. Files in bin/ that are not Python (shell, symlinks) are skipped.

usage: text_append_lint.py [BIN_DIR]     exit 1 and one line per offence
       text_append_lint.py --selftest
"""
import ast
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BIN = os.path.join(os.path.dirname(HERE), "bin")


def _is_open(func):
    if isinstance(func, ast.Name):
        return func.id == "open"
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return (func.value.id, func.attr) in (("io", "open"), ("os", "fdopen"))
    return False


def _modes(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _modes(node.body) + _modes(node.orelse)
    return []


def offences(source, name="<src>"):
    """[(line, text)] for every text-mode append with no newline= in `source`."""
    try:
        tree = ast.parse(source, name)
    except SyntaxError:
        return None
    out = []
    lines = source.splitlines()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _is_open(node.func)):
            continue
        mode = node.args[1] if len(node.args) > 1 else next(
            (k.value for k in node.keywords if k.arg == "mode"), None)
        if mode is None:
            continue
        if not any("a" in m and "b" not in m for m in _modes(mode)):
            continue
        if any(k.arg == "newline" for k in node.keywords) or len(node.args) > 5:
            continue
        out.append((node.lineno, lines[node.lineno - 1].strip()))
    return sorted(out)


def check(bin_dir):
    bad = []
    for fn in sorted(os.listdir(bin_dir)):
        path = os.path.join(bin_dir, fn)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        if not (fn.endswith(".py") or raw.startswith(b"#!") and b"python" in raw.split(b"\n", 1)[0]):
            continue
        found = offences(raw.decode("utf-8", "replace"), path)
        for line, text in found or ():
            bad.append("%s:%d: text-mode append without newline=: %s" % (fn, line, text))
    return bad


def _selftest():
    cases = {
        'open(p, "a")': 1,
        'open(p, "a", encoding="utf-8")': 1,
        'open(os.path.join(d, "x"), mode="a+")': 1,
        'open(p, "a" if append else "w")': 1,
        'io.open(p, "at")': 1,
        'os.fdopen(fd, "a")': 1,
        'open(p, "a", encoding="utf-8", newline="")': 0,
        'open(p, "ab")': 0,
        'open(p, "w")': 0,
        'open(p)': 0,
        'open(p, mode)': 0,
        'x.open(p, "a")': 0,
    }
    for src, want in cases.items():
        got = len(offences(src))
        assert got == want, (src, got, want)
    assert offences("def (:") is None
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "tool"), "w", encoding="utf-8", newline="") as f:
            f.write('#!/usr/bin/env python3\nopen("bus", "a").write("x\\n")\n')
        with open(os.path.join(d, "shell"), "w", encoding="utf-8", newline="") as f:
            f.write('#!/bin/sh\necho open(p, "a")\n')
        os.symlink("tool", os.path.join(d, "alias"))
        bad = check(d)
        assert len(bad) == 1 and bad[0].startswith("tool:2:"), bad
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    print("text_append_lint: selftest ok (%d cases)" % len(cases))
    return 0


def main(argv):
    if argv[1:2] == ["--selftest"]:
        return _selftest()
    bin_dir = argv[1] if len(argv) > 1 else DEFAULT_BIN
    bad = check(bin_dir)
    for line in bad:
        print(line)
    if bad:
        print("text_append_lint: %d text-mode append(s) without newline= (they write CRLF on Windows "
              "and byte offsets drift); pass newline=\"\" or write bytes" % len(bad))
        return 1
    print("text_append_lint: every text-mode append in %s names its newline" % os.path.basename(bin_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
