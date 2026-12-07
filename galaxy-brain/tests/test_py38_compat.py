"""Python 3.8 compatibility guard — the only test that can fail for the target machine.

WHY THIS EXISTS. host-a runs python 3.8.10 (measured 2026-08-17, PROPOSALS §0). This Mac
runs 3.14.7. So `python3 -m unittest discover` passing here proves the code runs on the
DEVELOPMENT machine and says nothing whatever about the machine the fabric is being built
for. Every other test in this repo shares that blind spot; this one is the eye. CONTRACT §0.1
lists the banned constructs and calls this file not optional.

WHY `ast` AND NOT GREP. `claim.py` legitimately contains `os.O_CREAT | os.O_EXCL`, and
`labels.py` will legitimately contain set unions. A regex for `|` flags both, a builder gets a
red test for correct code, and the test gets deleted — which is strictly worse than not having
it. So every check below is a syntax-tree check with a stated false-positive story, and the
one check that cannot be made precise (bare `d1 | d2` between two variables) is documented as
a deliberate gap in `test_guard_catches_what_it_claims` rather than approximated.

A second reason to parse rather than grep: this file itself contains the strings "zoneinfo",
"removeprefix" and so on as data. A grep-based guard would flag its own guard list.

WHAT IT DOES NOT CATCH is listed in `KNOWN_GAPS` and asserted-by-example at the bottom, so a
future reader learns the boundary from the test instead of from a 3am failure on host-a.

THIS TEST WRITES NOTHING. It reads source files and parses strings in memory. There is no
tmpdir because there is no output — and per CONTRACT §0.2 there is certainly no `~/.cockpit`.

Robust to concurrent building by design: it globs at run time, so modules that appear after
this file was written are checked, and a module that does not exist yet is simply not there to
check. Nothing here hardcodes a module list.
"""
from __future__ import annotations

import ast
import os
import sys
import unittest

# --- what is banned, and the version that introduced it ----------------------

#: Builtins that became subscriptable in 3.9 (PEP 585). `list[str]` at runtime is a
#: TypeError on 3.8.
BUILTIN_GENERICS = ("list", "dict", "set", "frozenset", "tuple", "type")

#: Whole modules that do not exist on 3.8.
BANNED_MODULES = {
    "zoneinfo": "3.9",
    "graphlib": "3.9",
}

#: (module, attribute) pairs that do not exist on 3.8, whether reached by
#: `import math; math.lcm(...)` or `from math import lcm`.
BANNED_MEMBERS = {
    ("math", "lcm"): "3.9",
    ("math", "nextafter"): "3.9",
    ("functools", "cache"): "3.9",
    ("ast", "unparse"): "3.9",
    ("random", "randbytes"): "3.9",
    ("itertools", "pairwise"): "3.10",
}

#: Methods that exist on no 3.8 object. Matched on the attribute name alone: a
#: user-defined `obj.removeprefix()` would be flagged too, and should be — a method with
#: that name on a 3.8 target is a reader trap even when it is homegrown.
BANNED_METHODS = {
    "removeprefix": "3.9",
    "removesuffix": "3.9",
    "bit_count": "3.10",
}

#: AST node classes that only a >=3.9 parser can produce. The local interpreter parses
#: them happily; 3.8 refuses the file outright. Matched by class NAME so this test still
#: imports on 3.8, where several of these classes do not exist.
BANNED_NODE_NAMES = {
    "Match": "3.10 (match statement)",
    "TryStar": "3.11 (except*)",
    "TypeAlias": "3.12 (type X = ...)",
    "TypeVar": "3.12 (PEP 695 type parameter)",
    "ParamSpec": "3.12 (PEP 695 type parameter)",
    "TypeVarTuple": "3.12 (PEP 695 type parameter)",
}

#: Fields whose subtree is an ANNOTATION. Under `from __future__ import annotations` an
#: annotation is never evaluated, so `def f(x) -> list[str]` genuinely runs on 3.8 — the
#: string is stored and nothing subscripts anything. That is why the future import is
#: mandatory rather than cosmetic, and why these positions are judged differently from
#: every other position in the file.
ANNOTATION_FIELDS = {
    "FunctionDef": ("returns",),
    "AsyncFunctionDef": ("returns",),
    "AnnAssign": ("annotation",),
    "arg": ("annotation",),
}

#: Directories scanned. Relative to the repo root, which is resolved from __file__ so the
#: test does not care what the working directory is.
SCAN_DIRS = ("galaxybrain", "tests", "bin")

#: Only these must carry the future import. A test file has no annotations to keep lazy and
#: is never imported by the runner.
FUTURE_IMPORT_DIRS = ("galaxybrain",)

KNOWN_GAPS = """\
Deliberately NOT caught, stated so nobody trusts this test further than it goes:
  1. `d1 | d2` where both operands are plain names. Indistinguishable from `flags | mask`
     without type inference. Caught only when an operand is statically dict-shaped
     (a dict literal, a dict comprehension, a `dict(...)` call, or a name this module
     assigns one of those to and never reassigns).
  2. Subscripted builtin generics in annotations of a module that HAS the future import.
     Those are lazy strings and really do run on 3.8. They would break
     `typing.get_type_hints()`, which nothing in this codebase calls.
  3. Third-party imports. "stdlib only" is not checked here: there is no stdlib module
     list on 3.8 (`sys.stdlib_module_names` is 3.10+) and an allowlist would red-flag the
     next legitimate `ipaddress` or `hmac` import. The absence of a requirements file and
     of any pip step in `install/` is the real guard.
  4. Runtime-only 3.9+ behaviour with 3.8-valid syntax: `dict` insertion-order reliance,
     `str.encode` changes, new keyword arguments on stdlib functions.
  5. Anything reached dynamically: `importlib.import_module("zoneinfo")`,
     `getattr(math, "lcm")`.
"""


# --- source discovery --------------------------------------------------------


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_python_executable(path):
    """True for an extension-less script whose shebang names python.

    `bin/gbd` and `bin/gb` carry no `.py`, so an extension-only sweep skipped exactly
    the two files that MUST run on the target's 3.8.10 — they are the entry points, and a
    3.9-ism there fails the install rather than a test. Read only the first line: a shebang is
    the file's own declaration of what interprets it.
    """
    try:
        with open(path, "rb") as handle:
            first = handle.readline(256)
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def python_files(dirs=SCAN_DIRS):
    """Every Python source file under `dirs`, sorted, `__pycache__` excluded.

    Globbed at call time on purpose: other builders are writing modules right now, and a
    guard that reads a list frozen when it was written would silently stop guarding.

    "Python source" means a `.py` file OR an extension-less executable with a python shebang
    (see `is_python_executable`) — the `bin/` entry points are the target's floor-version risk,
    not an exception to it.
    """
    root = repo_root()
    found = []
    for name in dirs:
        base = os.path.join(root, name)
        if not os.path.isdir(base):
            continue  # a directory that does not exist yet is not a failure
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for filename in filenames:
                full = os.path.join(dirpath, filename)
                if filename.endswith(".py") or is_python_executable(full):
                    found.append(full)
    return sorted(found)


def read_source(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def relative(path):
    root = repo_root()
    if path.startswith(root + os.sep):
        path = path[len(root) + 1:]
    return path.replace(os.sep, "/")


# --- the checks --------------------------------------------------------------


class Finding(object):
    """One violation, with enough context to fix it without re-reading the file."""

    def __init__(self, path, lineno, version, what, source_line):
        self.path = path
        self.lineno = lineno
        self.version = version
        self.what = what
        self.source_line = source_line

    def __str__(self):
        text = self.source_line.strip()
        if len(text) > 90:
            text = text[:87] + "..."
        return "%s:%d: %s (needs python %s)\n      %s" % (
            relative(self.path), self.lineno, self.what, self.version, text)


def node_name(node):
    return type(node).__name__


def is_dict_shaped(node, known_dict_names):
    """True when this expression is statically a dict.

    Conservative by construction — the whole point is that `os.O_CREAT | os.O_EXCL` must
    not land here. Only literal dicts, dict comprehensions, `dict(...)` calls, and names
    this module unambiguously binds to one of those.
    """
    if isinstance(node, ast.Dict) or isinstance(node, ast.DictComp):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "dict":
            return True
    if isinstance(node, ast.Name) and node.id in known_dict_names:
        return True
    return False


def collect_dict_names(tree):
    """Names bound to a dict and never to anything else, module-wide.

    Scope-blind on purpose: a name reassigned to a non-dict anywhere in the file is
    dropped entirely, which trades recall for the guarantee that a flagged `|` really is
    operating on a dict.
    """
    candidates = set()
    poisoned = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if is_dict_shaped(node.value, set()):
                        candidates.add(target.id)
                    else:
                        poisoned.add(target.id)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                if node.value is not None and is_dict_shaped(node.value, set()):
                    candidates.add(node.target.id)
                else:
                    poisoned.add(node.target.id)
        elif isinstance(node, ast.For):
            if isinstance(node.target, ast.Name):
                poisoned.add(node.target.id)
    return candidates - poisoned


def has_future_annotations(tree):
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            for alias in node.names:
                if alias.name == "annotations":
                    return True
    return False


def scan_source(source, path="<string>"):
    """Every 3.9+ construct in `source`, as a list of Finding.

    Raises SyntaxError to the caller — an unparseable file is a different problem with a
    different test (`test_all_sources_parse`), and conflating the two hides both.
    """
    tree = ast.parse(source)
    lines = source.splitlines()
    lazy_annotations = has_future_annotations(tree)
    known_dicts = collect_dict_names(tree)
    findings = []

    def line_of(node):
        index = getattr(node, "lineno", 0) - 1
        if 0 <= index < len(lines):
            return lines[index]
        return ""

    def add(node, version, what):
        findings.append(Finding(path, getattr(node, "lineno", 0), version, what,
                                line_of(node)))

    def check(node, in_annotation):
        name = node_name(node)

        if name in BANNED_NODE_NAMES:
            add(node, BANNED_NODE_NAMES[name].split(" ")[0],
                "%s syntax" % BANNED_NODE_NAMES[name])

        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            builtin = node.value.id
            if builtin in BUILTIN_GENERICS and not (in_annotation and lazy_annotations):
                where = "an annotation of a module missing the future import" \
                    if in_annotation else "a runtime position"
                add(node, "3.9", "%s[...] subscripted builtin generic in %s — "
                                 "use typing.%s" % (builtin, where, builtin.capitalize()))

        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            if in_annotation:
                if not lazy_annotations:
                    add(node, "3.10", "X | Y type union in an annotation of a module "
                                      "missing `from __future__ import annotations` — "
                                      "use typing.Optional/Union")
            elif is_dict_shaped(node.left, known_dicts) \
                    or is_dict_shaped(node.right, known_dicts):
                add(node, "3.9", "dict | dict merge — build a copy and .update()")

        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.BitOr):
            if is_dict_shaped(node.target, known_dicts) \
                    or is_dict_shaped(node.value, known_dicts):
                add(node, "3.9", "dict |= dict merge — use .update()")

        elif isinstance(node, ast.Attribute):
            if node.attr in BANNED_METHODS:
                add(node, BANNED_METHODS[node.attr], ".%s()" % node.attr)
            elif isinstance(node.value, ast.Name):
                key = (node.value.id, node.attr)
                if key in BANNED_MEMBERS:
                    add(node, BANNED_MEMBERS[key], "%s.%s" % key)

        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in BANNED_MODULES:
                    add(node, BANNED_MODULES[top], "import %s" % alias.name)

        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in BANNED_MODULES:
                add(node, BANNED_MODULES[top], "from %s import ..." % node.module)
            for alias in node.names:
                key = (top, alias.name)
                if key in BANNED_MEMBERS:
                    add(node, BANNED_MEMBERS[key],
                        "from %s import %s" % (top, alias.name))

        annotation_fields = ANNOTATION_FIELDS.get(name, ())
        for field, value in ast.iter_fields(node):
            child_in_annotation = in_annotation or field in annotation_fields
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        check(item, child_in_annotation)
            elif isinstance(value, ast.AST):
                check(value, child_in_annotation)

    check(tree, False)
    return findings


# --- the tests ---------------------------------------------------------------


class ThreeEightCompatibility(unittest.TestCase):
    """Every source file in the repo, against the 3.8.10 target."""

    def parsed_sources(self):
        """[(path, source)] for everything that parses. Unparseable files are skipped
        here and reported by test_all_sources_parse instead."""
        out = []
        for path in python_files():
            try:
                source = read_source(path)
                ast.parse(source)
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            out.append((path, source))
        return out

    def test_scan_found_files(self):
        """The guard is worthless if it silently scanned nothing.

        Only asserts >0 when `galaxybrain/` actually exists, so a checkout without it (or a
        builder's worktree mid-flight) does not fail — but a broken repo-root resolution,
        which is the real risk here, does.
        """
        if not os.path.isdir(os.path.join(repo_root(), "galaxybrain")):
            self.skipTest("galaxybrain/ absent — nothing to guard")
        files = python_files()
        self.assertTrue(files, "no .py files found under %s — repo root resolved to %s"
                        % (list(SCAN_DIRS), repo_root()))
        self.assertIn("tests/test_py38_compat.py", [relative(p) for p in files],
                      "the guard did not find itself; discovery is broken")

    def test_all_sources_parse(self):
        """Separate from the compat checks so a half-saved file cannot mask a real finding."""
        broken = []
        for path in python_files():
            try:
                ast.parse(read_source(path))
            except SyntaxError as exc:
                broken.append("%s:%s: %s" % (relative(path), exc.lineno, exc.msg))
            except (OSError, UnicodeDecodeError) as exc:
                broken.append("%s: unreadable: %s" % (relative(path), exc))
        self.assertEqual([], broken,
                         "source files do not parse:\n  " + "\n  ".join(broken))

    def test_no_python39_plus_constructs(self):
        """The main event. Reports file, line, construct, and the offending source line."""
        findings = []
        for path, source in self.parsed_sources():
            findings.extend(scan_source(source, path))
        if findings:
            report = "\n".join("  " + str(f) for f in findings)
            self.fail("%d construct(s) that python 3.8.10 (host-a) cannot run:\n%s\n\n%s"
                      % (len(findings), report, KNOWN_GAPS))

    def test_every_galaxybrain_module_has_future_annotations(self):
        """CONTRACT §0.1: annotations stay lazy so 3.9+ syntax cannot creep in via a hint.

        Absent modules are absent, not failures — other builders are still writing them.
        """
        missing = []
        for path, source in self.parsed_sources():
            rel = relative(path)
            if not rel.startswith(FUTURE_IMPORT_DIRS[0] + os.sep):
                continue
            if not has_future_annotations(ast.parse(source)):
                missing.append(rel)
        self.assertEqual([], missing,
                         "missing `from __future__ import annotations`:\n  "
                         + "\n  ".join(missing))


class GuardSelfTest(unittest.TestCase):
    """Proves the guard still detects things.

    Without this, the checks above can rot into unconditionally passing — the classic
    failure of a test whose green state is also its broken state. Every case is an
    in-memory string; nothing is written anywhere.
    """

    def findings_for(self, source):
        return [f.what for f in scan_source(source, "<selftest>")]

    def assert_catches(self, source, needle):
        found = self.findings_for(source)
        self.assertTrue(any(needle in f for f in found),
                        "guard missed %r in:\n%s\nfound: %s" % (needle, source, found))

    def test_catches_subscripted_builtins_at_runtime(self):
        for builtin in BUILTIN_GENERICS:
            self.assert_catches(
                "from __future__ import annotations\nAlias = %s[str]\n" % builtin,
                "%s[...]" % builtin)

    def test_catches_subscripted_builtin_in_annotation_without_future_import(self):
        self.assert_catches("def f(x: list[str]) -> None:\n    pass\n", "list[...]")
        self.assert_catches("def f() -> dict[str, int]:\n    pass\n", "dict[...]")

    def test_catches_subscripted_builtin_in_a_call_argument(self):
        self.assert_catches(
            "from __future__ import annotations\n"
            "from typing import cast\n"
            "y = cast(list[str], [])\n", "list[...]")

    def test_catches_type_union_without_future_import(self):
        self.assert_catches("def f(x: int | None) -> None:\n    pass\n", "type union")
        self.assert_catches("def f() -> int | str:\n    pass\n", "type union")

    def test_catches_dict_merges(self):
        self.assert_catches("from __future__ import annotations\n"
                            "merged = {'a': 1} | other\n", "dict | dict")
        self.assert_catches("from __future__ import annotations\n"
                            "merged = other | {'a': 1}\n", "dict | dict")
        self.assert_catches("from __future__ import annotations\n"
                            "merged = dict(a=1) | other\n", "dict | dict")
        self.assert_catches("from __future__ import annotations\n"
                            "base = {'a': 1}\nbase |= other\n", "dict |=")
        # via a name this module binds to a dict literal and never reassigns
        self.assert_catches("from __future__ import annotations\n"
                            "labels = {'os': 'linux'}\n"
                            "merged = labels | extra\n", "dict | dict")

    def test_catches_removeprefix_and_removesuffix(self):
        self.assert_catches("from __future__ import annotations\n"
                            "name = raw.removeprefix('job/')\n", ".removeprefix()")
        self.assert_catches("from __future__ import annotations\n"
                            "name = raw.removesuffix('.claim')\n", ".removesuffix()")

    def test_catches_banned_modules_and_members(self):
        self.assert_catches("import zoneinfo\n", "import zoneinfo")
        self.assert_catches("from zoneinfo import ZoneInfo\n", "from zoneinfo import")
        self.assert_catches("import graphlib\n", "import graphlib")
        self.assert_catches("from graphlib import TopologicalSorter\n",
                            "from graphlib import")
        self.assert_catches("import math\nn = math.lcm(3, 4)\n", "math.lcm")
        self.assert_catches("from math import lcm\n", "from math import lcm")
        self.assert_catches("import functools\n@functools.cache\ndef f():\n    pass\n",
                            "functools.cache")

    def test_catches_post_38_syntax(self):
        src = "def f(x):\n    match x:\n        case 1:\n            return 1\n"
        if sys.version_info < (3, 10):
            # `match` is unparseable before 3.10, so the guard's own `ast.parse` raises
            # SyntaxError (its documented behaviour) — which is detection in the strongest
            # possible form: the interpreter this guard runs under cannot even read the syntax.
            # On 3.10+ the AST walker reaches the ast.Match node and names it instead.
            with self.assertRaises(SyntaxError):
                self.findings_for(src)
        else:
            self.assert_catches(src, "match statement")

    def test_reports_file_and_line(self):
        source = ("from __future__ import annotations\n"
                  "\n"
                  "\n"
                  "Alias = dict[str, int]\n")
        findings = scan_source(source, "/repo/galaxybrain/spec.py")
        self.assertEqual(1, len(findings))
        self.assertEqual(4, findings[0].lineno)
        rendered = str(findings[0])
        self.assertIn("spec.py:4", rendered)
        self.assertIn("Alias = dict[str, int]", rendered)

    # --- the negative half: no false positives on correct 3.8 code -----------

    def test_clean_38_source_produces_no_findings(self):
        """The check that keeps this test alive.

        Everything here is real code this repo either contains or will contain. A guard
        that flags any of it would be deleted within the week, and rightly.
        """
        clean = (
            "from __future__ import annotations\n"
            "\n"
            "import os\n"
            "import hmac\n"
            "import ipaddress\n"
            "from typing import Dict, List, Optional, Tuple\n"
            "\n"
            "FLAGS = os.O_CREAT | os.O_EXCL | os.O_WRONLY\n"
            "\n"
            "\n"
            "def claim(job_id: str, record: Dict[str, object]) -> bool:\n"
            "    fd = os.open(job_id, FLAGS, 0o600)\n"
            "    os.close(fd)\n"
            "    return True\n"
            "\n"
            "\n"
            "def matches(selectors: Dict[str, str], labels: Dict[str, str]) -> bool:\n"
            "    return all(labels.get(k) == v for k, v in selectors.items())\n"
            "\n"
            "\n"
            "def eligible(a: set, b: set) -> set:\n"
            "    return (a | b) - (a & b)\n"
            "\n"
            "\n"
            "def env_for(needs: List[str], base: Optional[Dict[str, str]] = None"
            ") -> Dict[str, str]:\n"
            "    out = dict(base or {})\n"
            "    out.update({k: v for k, v in os.environ.items() if k in needs})\n"
            "    return out\n"
            "\n"
            "\n"
            "def read_cursor(path: str) -> Tuple[int, dict]:\n"
            "    mask = 0xFF | 0x100\n"
            "    return mask, {}\n"
            "\n"
            "\n"
            "def strip_prefix(name: str) -> str:\n"
            "    return name[len('job/'):] if name.startswith('job/') else name\n"
        )
        self.assertEqual([], self.findings_for(clean),
                         "false positives on valid 3.8 source")

    def test_subscripted_builtin_in_lazy_annotation_is_not_flagged(self):
        """Gap 2 of KNOWN_GAPS, asserted rather than merely claimed.

        With the future import the annotation is a string; nothing subscripts anything at
        import time and it really does run on 3.8.
        """
        source = ("from __future__ import annotations\n"
                  "def f(x: list[str]) -> dict[str, int]:\n"
                  "    return {}\n")
        self.assertEqual([], self.findings_for(source))

    def test_bare_name_dict_merge_is_a_known_gap(self):
        """Gap 1, asserted so the boundary is discovered here and not on host-a."""
        source = ("from __future__ import annotations\n"
                  "def merge(a, b):\n"
                  "    return a | b\n")
        self.assertEqual([], self.findings_for(source))

    def test_string_literals_are_not_flagged(self):
        """The reason this guard parses instead of grepping — including its own source."""
        source = ("from __future__ import annotations\n"
                  "BANNED = ('zoneinfo', 'graphlib', 'removeprefix', 'list[str]')\n"
                  "NOTE = 'do not use math.lcm or dict | dict here'\n")
        self.assertEqual([], self.findings_for(source))

    def test_guard_scans_this_repository_without_raising(self):
        """An end-to-end smoke run: whatever the tree currently holds, the scan completes."""
        for path in python_files():
            try:
                source = read_source(path)
            except (OSError, UnicodeDecodeError):
                continue
            try:
                scan_source(source, path)
            except SyntaxError:
                continue  # covered by test_all_sources_parse
            except Exception as exc:  # noqa: BLE001 - a crashing guard is a failing guard
                self.fail("scan crashed on %s: %r" % (relative(path), exc))


if __name__ == "__main__":
    unittest.main()
