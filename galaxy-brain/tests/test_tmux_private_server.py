"""No galaxy-brain test RUNS tmux without naming a private server (-L or -S).

A test that runs a bare `tmux` acts on the DEFAULT server: on a developer's machine, and on the real
Windows machine where the default psmux server holds live sessions, that is someone's real workspace, and
`kill-server` or `send-keys` there cannot be undone (the real Windows suite job, 2026-11-29: its
before/after check could only DETECT a test touching the default server; this test PREVENTS one). Fleet
rule: tests that start tmux use `tmux -L <unique>` and never kill-server on the default socket.

What is checked, by AST over tests/*.py: every subprocess launch (subprocess.run/call/check_call/
check_output/Popen, os.system, os.popen) whose argv, resolved directly, through a variable assigned in the
same function, or through `list + list`, starts with tmux (a "tmux"/"psmux" literal, shutil.which("tmux"),
or a name containing "tmux") must carry a "-L"/"-S" element; a string command (os.system, shell=True)
must carry " -L "/" -S ". Expected-argv literals that are only compared, never run, are not launches and
are not checked. A deliberate exception says why on its line: `# bare-tmux-ok: <reason>`.

And the BOTH-SPELLINGS rule for the two variables that choose the server and the binary: a function that
sets or clears FABRIC_TMUX_SOCKET / FABRIC_TMUX (on os.environ or an env dict) must do the same to
GB_TMUX_SOCKET / GB_TMUX, because GB_* wins wherever both are read (sessions.py). Setting only the legacy
name let an exported GB_TMUX_SOCKET send the code under test to one server while the test's own tmux
calls inspected another (AGENTS.md, "Never touch real state": both spellings).
"""
from __future__ import annotations

import ast
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCH = {"run", "call", "check_call", "check_output", "Popen"}
SHELLS = {"system", "popen"}
TMUX_NAMES = {"tmux", "tmux.exe", "psmux", "psmux.exe"}
OPT_OUT = "bare-tmux-ok:"
_STR_TMUX = re.compile(r"""^\s*["']?\S*(?:ps)?mux(?:\.exe)?["']?\s""")
_STR_PRIVATE = re.compile(r"\s-[LS]\s*\S")


def _is_tmux_head(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return os.path.basename(node.value).lower() in TMUX_NAMES
    if isinstance(node, ast.Call):
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
        return (name == "which" and node.args and isinstance(node.args[0], ast.Constant)
                and str(node.args[0].value).lower() in TMUX_NAMES)
    ident = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    return bool(ident) and "tmux" in ident.lower() and "fake" not in ident.lower()


def _elements(node, assigned):
    """The argv as a list of AST elements, or None when it cannot be resolved statically."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return list(node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _elements(node.left, assigned)
        right = _elements(node.right, assigned) or []
        return None if left is None else left + right
    if isinstance(node, ast.Name) and node.id in assigned:
        return _elements(assigned[node.id], assigned)
    return None


def _private(elts):
    for e in elts:
        if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value[:2] in ("-L", "-S"):
            return True
    return False


def findings(source, filename="<src>"):
    """[(filename, line, why)] for every launch of tmux with no private server named."""
    tree = ast.parse(source, filename)
    lines = source.splitlines()
    out = []
    scopes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    scopes.append(tree)
    seen = set()
    for scope in scopes:
        assigned = {}
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                assigned[n.targets[0].id] = n.value
        for n in ast.walk(scope):
            if not isinstance(n, ast.Call) or id(n) in seen:
                continue
            fn = n.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name not in LAUNCH and name not in SHELLS:
                continue
            seen.add(id(n))
            line = lines[n.lineno - 1] if n.lineno - 1 < len(lines) else ""
            if OPT_OUT in line:
                continue
            argv = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "args"), None)
            if argv is None:
                continue
            if isinstance(argv, ast.Name) and argv.id in assigned:
                argv = assigned[argv.id]
            if isinstance(argv, ast.Constant) and isinstance(argv.value, str):
                if _STR_TMUX.match(argv.value) and not _STR_PRIVATE.search(argv.value):
                    out.append((filename, n.lineno, "a tmux command string with no -L/-S"))
                continue
            elts = _elements(argv, assigned)
            if elts and _is_tmux_head(elts[0]) and not _private(elts):
                out.append((filename, n.lineno, "tmux run with no -L/-S (the default server)"))
    return out


def _env_writes(scope):
    """{name: lines} for os.environ[...] = / env[...] = / .pop("...") writes of the tmux variables."""
    out = {}
    for n in ast.walk(scope):
        key = None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Subscript):
            sl = n.targets[0].slice
            if type(sl).__name__ == "Index":         # Python 3.8 wraps the key in ast.Index
                sl = sl.value
            if isinstance(sl, ast.Constant):
                key = sl.value
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "pop"
              and n.args and isinstance(n.args[0], ast.Constant)):
            key = n.args[0].value
        if key in ("FABRIC_TMUX", "FABRIC_TMUX_SOCKET", "GB_TMUX", "GB_TMUX_SOCKET"):
            out.setdefault(key, []).append(n.lineno)
    return out


def twin_findings(source, filename="<src>"):
    """[(filename, line, why)] for a FABRIC_TMUX(_SOCKET) write with no GB_ twin in the same function."""
    tree = ast.parse(source, filename)
    out = []
    for scope in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        own = [c for c in ast.iter_child_nodes(scope)]
        writes = {}
        for c in own:
            for k, v in _env_writes(c).items():
                writes.setdefault(k, []).extend(v)
        for legacy in ("FABRIC_TMUX", "FABRIC_TMUX_SOCKET"):
            twin = "GB_" + legacy[len("FABRIC_"):]
            if legacy in writes and twin not in writes:
                out.append((filename, writes[legacy][0], "%s set or cleared without %s" % (legacy, twin)))
    return out


class NoTestRunsTmuxOnTheDefaultServerTest(unittest.TestCase):

    def test_the_tree(self):
        bad = []
        for name in sorted(os.listdir(HERE)):
            if name.endswith(".py") and name != os.path.basename(__file__):
                with open(os.path.join(HERE, name), encoding="utf-8") as f:
                    src = f.read()
                bad += findings(src, name) + twin_findings(src, name)
        self.assertEqual([], bad, "tests that run tmux on the DEFAULT server:\n  "
                         + "\n  ".join("%s:%d %s" % b for b in bad))

    def test_planted_bare_launches_are_caught(self):
        planted = '''
import os, shutil, subprocess
TMUX = shutil.which("tmux")
def a():
    subprocess.run(["tmux", "kill-server"])
def b(self):
    subprocess.check_output([shutil.which("tmux"), "list-sessions"])
def c(*args):
    argv = [TMUX] + list(args)
    subprocess.run(argv)
def d():
    os.system("tmux send-keys -t x hi Enter")
def e():
    subprocess.Popen(args=["psmux.exe", "new-session", "-d"])
def f():
    subprocess.run("tmux kill-server", shell=True)
'''
        got = findings(planted, "planted.py")
        self.assertEqual([5, 7, 10, 12, 14, 16], [line for _f, line, _w in got], got)

    def test_a_legacy_tmux_variable_alone_is_caught(self):
        planted = '''
import os
def setUp(self):
    os.environ.pop("FABRIC_TMUX_SOCKET", None)
def b(self):
    os.environ["FABRIC_TMUX_SOCKET"] = self.label
def c(self, env):
    env["FABRIC_TMUX"] = "/nowhere"
def fine(self):
    os.environ["GB_TMUX_SOCKET"] = self.label
    os.environ["FABRIC_TMUX_SOCKET"] = self.label
'''
        got = twin_findings(planted, "planted.py")
        self.assertEqual([4, 6, 8], [line for _f, line, _w in got], got)

    def test_private_launches_and_assertions_pass(self):
        fine = '''
import shutil, subprocess
def a(self, *args):
    argv = [shutil.which("tmux"), "-L", self.label] + list(args)
    subprocess.run(argv)
def b():
    subprocess.run(["tmux", "-S", "/tmp/sock", "ls"])
def c():
    subprocess.run(["tmux", "-Lunique", "ls"])
def d(self):
    self.assertEqual(["tmux", "new-session", "-d"], build())      # compared, never run
def e():
    subprocess.run(["tmux", "kill-server"])   # bare-tmux-ok: a fake tmux on PATH in this test
def f():
    subprocess.run(["git", "status"])
def g():
    subprocess.run(["tmux", "-f", "/dev/null", "-L", "x", "ls"])
'''
        self.assertEqual([], findings(fine, "fine.py"))


if __name__ == "__main__":
    unittest.main()
