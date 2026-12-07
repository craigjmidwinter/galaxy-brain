#!/usr/bin/env python3
"""Which `raise` lines in a module does its own test suite never execute?

    python3 tests/unreached_raises.py [module.py] [tests.module]
    # defaults: galaxybrain/yamlsubset.py tests.test_yamlsubset

A refusal no test reaches is either UNTESTED or UNREACHABLE, and the two look identical from
the outside. That distinction is not academic here: `galaxybrain/yamlsubset.py` shipped THREE
refusals that could never fire, each written against a position the construct does not occupy
— a tab check that measured leading spaces, a block-scalar check that tested whether a LINE
started with `|` when block scalars are written `key: |`, and a multi-document check that let
a second document merge instead. All three failed SILENTLY, which is the one thing that parser
exists to prevent.

Reading found those three. This asks the interpreter instead, which is how you find the fourth
one you were not clever enough to spot. Run it, then for every line it names either write the
test that reaches it or discover you cannot — and if you cannot, you have found a bug.

Deliberately crude: `sys.settrace`, stdlib only, no coverage dependency, one module at a time.
It is an investigation tool, not a gate — `unittest` does not collect it (no `test_` prefix)
and CI does not run it.
"""
import ast
import io
import sys
import unittest

sys.path.insert(0, ".")

TARGET = sys.argv[1] if len(sys.argv) > 1 else "galaxybrain/yamlsubset.py"
TESTS = sys.argv[2] if len(sys.argv) > 2 else "tests.test_yamlsubset"

src = io.open(TARGET, encoding="utf-8").read()

# REAL `raise` STATEMENTS, via the parser. A regex over lines cannot tell code from prose:
# `runner.py` has a docstring whose text wraps onto a line beginning "raise inside a
# reporting path (...)", and the first version of this tool reported it as an unreached
# refusal. A tool that invents findings is worse than one that misses them, because every
# result after the first phantom has to be re-checked by hand.
raise_lines = set()
for node in ast.walk(ast.parse(src, TARGET)):
    if isinstance(node, ast.Raise):
        raise_lines.add(node.lineno)

executed = set()
target_abs = TARGET.replace("/", "\\") if sys.platform == "win32" else TARGET


def tracer(frame, event, arg):
    if event == "line" and frame.f_code.co_filename.endswith(target_abs):
        executed.add(frame.f_lineno)
    return tracer


# COMMA-SEPARATED test modules. A source module is often covered by more than one test
# file — `dispatch.py` by both test_dispatch and test_session_dispatch — and measuring one
# at a time reports the other one's coverage as "unreached". That is a phantom of the same
# kind as the docstring regex, so the tool takes them all:
#   python3 tests/unreached_raises.py galaxybrain/dispatch.py tests.test_dispatch,tests.test_session_dispatch
suite = unittest.defaultTestLoader.loadTestsFromNames(
    [name.strip() for name in TESTS.split(",") if name.strip()])
sys.settrace(tracer)
try:
    unittest.TextTestRunner(verbosity=0, stream=io.StringIO()).run(suite)
finally:
    sys.settrace(None)

never = sorted(raise_lines - executed)
lines = src.splitlines()
print("%s: %d raise statements, %d never executed by %s"
      % (TARGET, len(raise_lines), len(never), TESTS))
for n in never:
    print("  line %-4d %s" % (n, lines[n - 1].strip()[:88]))
