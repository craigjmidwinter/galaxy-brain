#!/usr/bin/env python3
"""doc_cites_check: every `path:line` citation in the current docs names a file that exists and lines inside it.

    python3 tools/doc_cites_check.py [ROOT]     exit 0 when every citation holds, 1 when one does not
    python3 tools/doc_cites_check.py --selftest

WHY. A doc that says "transport.py:831" is a claim about a line. Files grow, the line moves, and nothing
fails: SECURITY-MODEL.md carried 43 stale citations at once before a reader looked. This check cannot say a
citation still points at the right words (a human reads that), but it stops the cheap rot: a file that was
renamed or deleted, and a range past the end of a file that shrank.

WHAT IS A CITATION. In every tracked `*.md` under a `docs/` directory (the root's, and each layer's), a path
followed by `:N` or `:N-M`, or a list of them (`:68,118-119`). A follow-on in the same line, written
"`, `:287-289`", belongs to the nearest path before it. Fenced code blocks are skipped (a `file:12: error`
line in an example is output, not a citation), and so is dated history (katra, receipts, history,
READINESS reports), by the same rule linkcheck uses, and `docs/notes/`, the dated working notes (plans,
proposals, a pass report that cites the tree before its rename): they record the lines as they were on their
day, and editing them to the present would stop them being evidence.

WHICH FILE. A path is tried against the doc's own directory, then the doc's layer root (a table in
brainstem/docs cites `bin/stem-hook:66` and means brainstem/bin/stem-hook), then the repository root, and a bare
file name is accepted when exactly one tracked file has it. A path with a known file extension that resolves
nowhere is a failure. A path with no extension that resolves nowhere is ignored (it may be `host/path:80`).

WHICH LINES. 1 <= N <= M <= the file's number of lines. That is all: it does not read the cited words.

Stdlib only, Python 3.8.
"""
import os
import re
import subprocess
import sys
import tempfile

import linkcheck

LAYERS = ("galaxy-brain", "brainstem", "minds-eye")
EXT = ("py", "md", "sh", "ps1", "json", "yml", "yaml", "toml", "txt", "cmd", "js", "html", "css", "service",
       "timer", "plist", "example", "template", "cfg", "ini", "bat")
_REFS = r"\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*"
_PATH = r"(?<![\w/.@+:-])((?:[\w.@+-]+/)*[\w.@+-]+)"
_CITE = re.compile(_PATH + r":(" + _REFS + r")(?![\w-])")
_FOLLOW = re.compile(r"`,\s*`:(" + _REFS + r")(?![\w-])")
_FENCE = re.compile(r"^\s*(```|~~~)")


def is_doc(rel):
    rel = rel.replace("\\", "/")
    parts = rel.split("/")
    return (rel.endswith(".md") and "docs" in parts[:-1] and not linkcheck.is_history(rel)
            and not ("docs" in parts[:-2] and parts[parts.index("docs") + 1] == "notes"))


def split_refs(spec):
    """[(first, last)] of '68,118-119'."""
    out = []
    for piece in spec.split(","):
        a, _, b = piece.partition("-")
        out.append((int(a), int(b or a)))
    return out


class Files:
    def __init__(self, root, names):
        self.root, self.names = root, set(names)
        self.by_base = {}
        for n in names:
            self.by_base.setdefault(n.rsplit("/", 1)[-1], []).append(n)
        self._len = {}

    def resolve(self, doc, path):
        layer = doc.split("/")[0] if doc.split("/")[0] in LAYERS else ""
        for base in (os.path.dirname(doc), layer, ""):
            cand = os.path.normpath(os.path.join(base, path)).replace("\\", "/")
            if cand in self.names:
                return cand
        if "/" not in path and len(self.by_base.get(path, [])) == 1:
            return self.by_base[path][0]
        return None

    def lines(self, rel):
        if rel not in self._len:
            try:
                with open(os.path.join(self.root, rel), "rb") as f:
                    self._len[rel] = len(f.read().decode("utf-8", "replace").splitlines())
            except OSError:
                self._len[rel] = None
        return self._len[rel]


def tracked(root):
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-z"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, check=True).stdout
        return sorted(p for p in out.decode("utf-8", "replace").split("\0") if p)
    except (OSError, subprocess.CalledProcessError):
        found = []
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x != ".git"]
            found += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in files]
        return sorted(found)


def check(root):
    """Problems as 'DOC:LINE: cite (why)', in file and line order."""
    names = tracked(root)
    files = Files(root, names)
    problems, seen = [], 0
    for doc in (n for n in names if is_doc(n)):
        try:
            with open(os.path.join(root, doc), encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        fenced = False
        for ln, line in enumerate(text.split("\n"), 1):
            if _FENCE.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            spans = []          # (start, file or None, spec)
            for m in _CITE.finditer(line):
                path = m.group(1)
                rel = files.resolve(doc, path)
                has_ext = "." in path.rsplit("/", 1)[-1] and path.rsplit(".", 1)[-1] in EXT
                if rel is None:
                    if has_ext:
                        problems.append("%s:%d: %s:%s (no such file)" % (doc, ln, path, m.group(2)))
                    spans.append((m.start(), None, None))
                    continue
                spans.append((m.start(), rel, path))
                _judge(files, doc, ln, rel, path, m.group(2), problems)
                seen += 1
            for m in _FOLLOW.finditer(line):
                prev = [s for s in spans if s[0] < m.start() and s[1]]
                if prev:
                    _judge(files, doc, ln, prev[-1][1], prev[-1][2], m.group(1), problems)
                    seen += 1
    check.seen = seen
    return problems


def _judge(files, doc, ln, rel, path, spec, problems):
    n = files.lines(rel)
    if n is None:
        return
    for a, b in split_refs(spec):
        if a < 1 or b < a:
            problems.append("%s:%d: %s:%s (not a line range)" % (doc, ln, path, spec))
            return
        if b > n:
            problems.append("%s:%d: %s:%s (%s has %d lines)" % (doc, ln, path, spec, rel, n))
            return


def selftest():
    with tempfile.TemporaryDirectory() as d:
        def w(rel, text):
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
        w("lib/a.py", "1\n2\n3\n4\n5\n")                     # 5 lines
        w("brainstem/bin/stem-hook", "x\ny\nz\n")            # 3 lines, no extension
        w("brainstem/install.sh", "1\n2\n")                  # 2 lines; the root has another install.sh
        w("install.sh", "\n".join("l%d" % i for i in range(50)) + "\n")
        w("docs/A.md",
          "ok `lib/a.py:3` and `lib/a.py:2-5` and `lib/a.py:1,4-5`\n"
          "follow `lib/a.py:1-2`, `:4-5`\n"
          "past the end `lib/a.py:6` and `lib/a.py:3-9`\n"
          "gone `lib/zz.py:1`\n"
          "a range backwards `lib/a.py:4-2`\n"
          "line zero `lib/a.py:0`\n"
          "a bare name `a.py:2`, a follow-on past the end `lib/a.py:1`, `:9`\n"
          "not a path: host 10.0.0.1:8787, `unknown/dir/thing:80`, https://x.test/a.py:99\n"
          "```\nfenced lib/a.py:99\n```\n")
        w("brainstem/docs/B.md",
          "layer root `bin/stem-hook:3` ok, `bin/stem-hook:4` past the end, `install.sh:2` is brainstem's, "
          "`install.sh:40` is not\n")
        w("katra/tasks/old.md", "dated `lib/a.py:99`\n")
        w("x/docs/receipts/r.md", "dated `lib/a.py:99`\n")
        w("docs/notes/n.md", "a dated note `lib/a.py:99`\n")
        w("README.md", "not under docs `lib/a.py:99`\n")
        got = check(d)
        want = ["brainstem/docs/B.md:1: bin/stem-hook:4 (brainstem/bin/stem-hook has 3 lines)",
                "brainstem/docs/B.md:1: install.sh:40 (brainstem/install.sh has 2 lines)",
                "docs/A.md:3: lib/a.py:6 (lib/a.py has 5 lines)",
                "docs/A.md:3: lib/a.py:3-9 (lib/a.py has 5 lines)",
                "docs/A.md:4: lib/zz.py:1 (no such file)",
                "docs/A.md:5: lib/a.py:4-2 (not a line range)",
                "docs/A.md:6: lib/a.py:0 (not a line range)",
                "docs/A.md:7: lib/a.py:9 (lib/a.py has 5 lines)"]
        assert got == want, "\n".join(got)
    assert split_refs("68,118-119") == [(68, 68), (118, 119)]
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--selftest"]:
        selftest()
        print("doc_cites_check: selftest ok")
        return 0
    root = argv[0] if argv else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    problems = check(root)
    for p in problems:
        print(p)
    if problems:
        print("doc_cites_check: %d citation(s) do not hold; fix the doc (the file moved or shrank)" % len(problems))
        return 1
    print("doc_cites_check: %d citations, each names an existing file and lines inside it" % check.seen)
    return 0


if __name__ == "__main__":
    sys.exit(main())
