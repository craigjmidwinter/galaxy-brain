#!/usr/bin/env python3
"""Every flag brainstem's docs/CLI.md documents for `stem-send` appears as an argument in a case of stem-send's own `--selftest`.

A flag with no case is a flag nobody has run under test: `--send-gap` was documented and had none until this check found it. The documented
flags come from the `## stem-send` section of CLI.md (generated from `--help`, so a new flag shows up there by itself), and a flag counts as
covered when it appears, quoted, in a non-comment line of `_selftest` (as an argv element, not only in prose). `--help` is argparse's own and
`--selftest` is the entry point itself, so neither is asked to have a case.
usage: stem_send_flags_covered_test.py            exit 0 / 1
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BRAINSTEM = os.path.dirname(HERE)
EXEMPT = {"--help", "--selftest"}


def documented_flags():
    text = open(os.path.join(BRAINSTEM, "docs", "CLI.md"), encoding="utf-8").read()
    start = text.index("## `stem-send`")
    end = text.find("\n## `", start + 5)
    section = text[start:end if end > 0 else len(text)]
    return sorted(set(re.findall(r"(?m)^\s*(?:-\w, )?(--[a-z][a-z-]*)", section)) | set(re.findall(r"\[(--[a-z][a-z-]*)", section)))


def selftest_code():
    src = open(os.path.join(BRAINSTEM, "bin", "stem-send"), encoding="utf-8").read()
    return src[src.index("def _selftest"):]


def code_lines(text):
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def uncovered(flags, code):
    code = code_lines(code)
    return [f for f in flags if f not in EXEMPT and not re.search(r"""["']%s["']""" % re.escape(f), code)]


flags, code = documented_flags(), selftest_code()
fails = []
if len(flags) < 6:
    fails.append("read only %d documented flags (%s): the parser no longer finds CLI.md's section" % (len(flags), flags))
missing = uncovered(flags, code)
for f in flags:
    covered = f not in missing
    print("%s  %s%s" % ("PASS" if covered else "FAIL", f, "  (exempt)" if f in EXEMPT else ""))
if missing:
    fails.append("documented but no selftest case: %s" % missing)
# the checker itself: a flag only in a comment, or only as prose, does not count; a quoted argv element does
assert uncovered(["--x"], '# run with "--x"\nprint("use --x here")') == ["--x"]
assert uncovered(["--x"], 'main(["--x", "a"])') == []
print("stem_send_flags_covered_test: %s" % ("FAIL: " + "; ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
