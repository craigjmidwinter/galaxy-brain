#!/usr/bin/env python3
"""cut_fixups.py: what the PUBLIC cut changes in a tracked tree, and the one test for what it must not leave behind.

The development checkout's AGENTS.md files import the manager charter (`@.stem/MANAGER.md`); `/.stem` and `brainstem/.stem` are export-ignored, so in any
shipped tree that import points at nothing. Three places make or check a shipped tree and they must agree, so the rule lives here:

  * `tools/rc_snapshot.sh` cuts the public snapshot (git archive, then `strip_manager_import` over the extracted tree);
  * `tools/release.py build` writes the release tarball (git archive, then `strip_in_tarball`, deterministically);
  * `tools/rc_check.py` refuses a snapshot where `dangling_imports` finds anything.

`dangling_imports(root)` lists every `@path` import line (outside a code fence) in a Markdown file whose target does not exist beside it. The tracked tree
keeps the import (the maintainers' checkout needs it; stem-install re-appends it), so this is a property of CUTS, not of the repository.
"""
import gzip
import io
import os
import re
import sys
import tarfile

OLD = "The manager's charter is `.stem/MANAGER.md`:\n\n@.stem/MANAGER.md\n"
NEW = ("The manager's charter is `.stem/MANAGER.md` in the maintainers' own checkout. It is not part of the "
       "public\nsnapshot, so nothing here imports it.\n")
IMPORT = re.compile(r"@([\w./-]+)\s*$")


def strip_text(text):
    """AGENTS.md text with the manager import removed (the prose sentence kept, reworded to say the file is not shipped)."""
    new = text.replace(OLD, NEW)
    new = "\n".join(l for l in new.split("\n") if l.strip() != "@.stem/MANAGER.md")
    return new.rstrip("\n") + "\n" if new != text else text


def strip_manager_import(root):
    """Rewrite every AGENTS.md under `root`; returns the list of paths changed."""
    changed = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != ".git"]
        for n in files:
            if n != "AGENTS.md":
                continue
            p = os.path.join(d, n)
            try:
                text = open(p, encoding="utf-8").read()
            except (OSError, UnicodeError):
                continue
            new = strip_text(text)
            if new != text:
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(new)
                changed.append(p)
    return changed


def imports_in(text):
    """[(line number, target)] for each `@path` import line outside a code fence."""
    out, fence = [], False
    for i, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fence = not fence
        m = IMPORT.match(line)
        if m and not fence:
            out.append((i, m.group(1)))
    return out


def dangling_imports(root):
    """['path:line @target'] for each import whose target is not beside the file, over every Markdown file under `root`."""
    bad = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != ".git"]
        for n in files:
            if not (n.endswith(".md") or n == "AGENTS.md"):
                continue
            p = os.path.join(d, n)
            try:
                text = open(p, encoding="utf-8").read()
            except (OSError, UnicodeError):
                continue
            for line_no, target in imports_in(text):
                if not os.path.exists(os.path.join(d, target)):
                    bad.append("%s:%d @%s" % (os.path.relpath(p, root), line_no, target))
    return bad


def strip_in_tarball(raw_tar):
    """A git-archive tar (bytes) with every AGENTS.md's manager import removed, as a deterministic .tar.gz: members keep their order,
    mode and mtime, the gzip header carries no time or name, so the same input gives the same bytes."""
    src = tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:", format=tarfile.PAX_FORMAT) as out:
        for m in src.getmembers():
            if m.isfile() and os.path.basename(m.name) == "AGENTS.md":
                data = src.extractfile(m).read()
                try:
                    new = strip_text(data.decode("utf-8")).encode("utf-8")
                except UnicodeError:
                    new = data
                if new != data:
                    m.size = len(new)
                    out.addfile(m, io.BytesIO(new))
                    continue
                out.addfile(m, io.BytesIO(data))
            elif m.isfile():
                out.addfile(m, src.extractfile(m))
            else:
                out.addfile(m)
    gz = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz, mtime=0, compresslevel=9) as g:
        g.write(buf.getvalue())
    return gz.getvalue()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "strip":
        print("\n".join(strip_manager_import(sys.argv[2])))
    elif len(sys.argv) == 3 and sys.argv[1] == "dangling":
        bad = dangling_imports(sys.argv[2])
        print("\n".join(bad))
        sys.exit(1 if bad else 0)
    else:
        sys.stderr.write("usage: cut_fixups.py strip DIR | dangling DIR\n")
        sys.exit(2)
