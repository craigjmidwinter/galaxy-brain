#!/usr/bin/env python3
"""linkcheck: every relative link in the current docs resolves (OSS D2, lap 4).

    python3 tools/linkcheck.py [ROOT]     exit 0 when every link resolves, 1 when one does not
    python3 tools/linkcheck.py --selftest

WHAT IS CHECKED. Markdown links and images, `[text](target)` and `![alt](target)`, plus reference
definitions `[id]: target` and HTML `href=`/`src=` attributes, in every tracked `*.md` file. A
relative target must name a file or directory that exists, resolved against the file it is in.
An `#anchor` on a relative markdown target must match a heading in that file, so a renamed
section breaks the build, not the reader.

WHAT IS NOT. External URLs (http, https, mailto) are not fetched: CI needs no network, and a
remote site being down is not this repository's defect. Code spans and fenced code blocks are
skipped, because a path in an example is not a link, and so are the root templates under
tools/monorepo/root/, whose links point where they will land. Dated history is skipped too: katra
(the roadmap's records), `receipts/` and `history/` directories, and READINESS reports. They
record what was true on their date, and rewriting their links to the present would stop them
being evidence (a maintainer: "dated receipts and katra tasks, which are history, so they stay").
The Go eye's vendor/ tree is skipped as well: other projects' READMEs, copied without the images and
examples they link to, and never edited here.

Stdlib only, Python 3.8.
"""
import os
import re
import subprocess
import sys
import tempfile

HISTORY_PARTS = ("katra", "receipts", "history")
HISTORY_NAMES = ("READINESS-REPORT.md",)
# Templates the monorepo assembler copies to the repository root: their links are written
# relative to where they land, not to where they are stored (tools/monorepo/assemble.py).
TEMPLATE_DIRS = ("tools/monorepo/root/", "brainstem/tools/monorepo/root/")

# Third-party source copied in by `go mod vendor`. Only this one tree: a vendor/ elsewhere is checked.
VENDOR_DIRS = ("minds-eye/eye-go/vendor/",)

_FENCE = re.compile(r"^\s*(```|~~~)")
_CODE_SPAN = re.compile(r"`+[^`]*`+")
_INLINE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REFDEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_HTML = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)


def is_history(rel):
    rel = rel.replace("\\", "/")
    if rel.startswith(TEMPLATE_DIRS):
        return True
    parts = rel.split("/")
    return any(p in HISTORY_PARTS for p in parts[:-1]) or parts[-1] in HISTORY_NAMES


def is_vendored(rel):
    return rel.replace("\\", "/").startswith(VENDOR_DIRS)


def tracked_markdown(root):
    """Tracked *.md files, relative to root; every *.md under root when it is not a git tree."""
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-z", "--", "*.md"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout
        return sorted(p for p in out.decode("utf-8").split("\0") if p)
    except (OSError, subprocess.CalledProcessError):
        found = []
        for d, _, files in os.walk(root):
            if ".git" in d.split(os.sep):
                continue
            found += [os.path.relpath(os.path.join(d, f), root) for f in files if f.endswith(".md")]
        return sorted(found)


def slug(heading):
    """GitHub's anchor for a heading: lowercase, punctuation dropped, spaces to hyphens."""
    h = re.sub(r"<[^>]+>", "", heading)
    h = re.sub(r"[`*_~]|\[|\]\([^)]*\)", "", h).strip().lower()
    h = re.sub(r"[^\w\- ]", "", h, flags=re.UNICODE)
    return h.replace(" ", "-")


def anchors(path, cache):
    if path not in cache:
        found, seen, fence = set(), {}, False
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if _FENCE.match(line):
                        fence = not fence
                        continue
                    m = None if fence else _HEADING.match(line)
                    if m:
                        s = slug(m.group(1))
                        n = seen.get(s, 0)
                        seen[s] = n + 1
                        found.add(s if n == 0 else "%s-%d" % (s, n))
                    for a in re.findall(r"""<a\s+(?:name|id)=["']([^"']+)["']""", line):
                        found.add(a)
        except (OSError, UnicodeDecodeError):
            pass
        cache[path] = found
    return cache[path]


def links_in(text):
    """(line number, target) for every link outside code."""
    out, fence = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            fence = not fence
            continue
        if fence or line.startswith("    ") and not line.strip().startswith(("-", "*", "[", "<", "|")):
            continue
        bare = _CODE_SPAN.sub("", line)
        targets = _INLINE.findall(bare) + _HTML.findall(bare)
        m = _REFDEF.match(bare)
        if m:
            targets.append(m.group(1))
        out += [(n, t) for t in targets]
    return out


def check(root):
    """Broken links as 'file:line: target (why)' strings."""
    root = os.path.abspath(root)
    problems, cache = [], {}
    for rel in tracked_markdown(root):
        if is_history(rel) or is_vendored(rel):
            continue
        path = os.path.join(root, rel)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        for n, target in links_in(text):
            if _EXTERNAL.match(target) or target.startswith("{{"):
                continue
            file_part, _, anchor = target.partition("#")
            file_part = file_part.split("?", 1)[0]
            dest = path if not file_part else os.path.normpath(
                os.path.join(root, file_part.lstrip("/")) if file_part.startswith("/")
                else os.path.join(os.path.dirname(path), file_part))
            if not os.path.exists(dest):
                problems.append("%s:%d: %s (no such file)" % (rel, n, target))
            elif anchor and dest.endswith(".md") and anchor.lower() not in anchors(dest, cache):
                problems.append("%s:%d: %s (no heading #%s)" % (rel, n, target, anchor))
    return problems


def selftest():
    with tempfile.TemporaryDirectory() as d:
        def w(rel, text):
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
        w("README.md", "# Top\n\n## Install it\n\n[ok](docs/A.md) [dir](docs/) [anchor](#install-it)\n"
          "[ext](https://example.com/x) [mail](mailto:a@b) ![img](docs/pic.png)\n"
          "`[code](nope.md)`\n\n```\n[fenced](nope.md)\n```\n"
          "[bad](docs/missing.md)\n[badanchor](docs/A.md#nowhere)\n[ref]: docs/gone.md\n"
          "<a href=\"docs/A.md#second-part\">html</a>\n<img src=\"docs/nope.svg\">\n")
        w("docs/A.md", "# A\n\n## Second part\n\n[up](../README.md#top) [self](#a)\n")
        w("docs/pic.png", "x")
        w("katra/tasks/old.md", "[dead](nowhere.md)\n")
        w("x/receipts/r.md", "[dead](nowhere.md)\n")
        w("x/READINESS-REPORT.md", "[dead](nowhere.md)\n")
        w("minds-eye/eye-go/vendor/example.com/m/README.md", "[dead](nowhere.md)\n")
        w("minds-eye/eye-go/README.md", "[dead](vendor/nowhere.md)\n")
        w("x/vendor/README.md", "[dead](nowhere.md)\n")
        got = check(d)
        w("tools/monorepo/root/README.md", "[lands at the root](galaxy-brain/README.md)\n")
        want = ["README.md:12: docs/missing.md (no such file)",
                "README.md:13: docs/A.md#nowhere (no heading #nowhere)",
                "README.md:14: docs/gone.md (no such file)",
                "README.md:16: docs/nope.svg (no such file)",
                "minds-eye/eye-go/README.md:1: vendor/nowhere.md (no such file)",
                "x/vendor/README.md:1: nowhere.md (no such file)"]
        assert got == want, got
    assert slug("What runs `where`, today?") == "what-runs-where-today"
    assert slug("F1 + F2") == "f1--f2"
    print("linkcheck: selftest ok")
    return 0


def main(argv):
    if argv[1:2] == ["--selftest"]:
        return selftest()
    root = argv[1] if len(argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    problems = check(root)
    for p in problems:
        print(p)
    print("linkcheck: %s" % ("%d broken link(s)" % len(problems) if problems else "every relative link resolves"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
