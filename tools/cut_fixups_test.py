#!/usr/bin/env python3
"""tools/cut_fixups.py and its three users: no shipped file imports (`@path`) a file the cut does not hold.

  * strip_text: the manager import goes (both shapes: the root AGENTS.md's prose + import, brainstem's bare trailing import), the prose sentence stays;
  * dangling_imports: finds an import whose target is missing, ignores one inside a code fence and one whose target exists;
  * strip_in_tarball: removes the import from every AGENTS.md member, keeps every other member byte for byte, and is deterministic;
  * release.py build on a scratch repo with a manager import and an export-ignored .stem: the tarball holds no dangling import (and the repository
    itself still does: the maintainers' checkout needs the line);
  * rc_check.check_tree refuses a snapshot with a dangling import (the rule), and accepts it once stripped.
    Skipped, with a SKIP line, where tools/rc_check.py is absent (it is export-ignored, so on the public tree).
usage: cut_fixups_test.py            exit 0 / 1
"""
import io
import os
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cut_fixups as F  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


ROOT_TEXT = "# x\n\nThe manager's charter is `.stem/MANAGER.md`:\n\n@.stem/MANAGER.md\n\nafter\n"
BARE_TEXT = "# layer\n\nbody\n\n@.stem/MANAGER.md\n"
out = F.strip_text(ROOT_TEXT)
check("the import line is removed and the sentence says the file is not shipped",
      "@.stem/MANAGER.md" not in out and "nothing here imports it" in out and "after" in out, out)
check("a trailing bare import (brainstem's AGENTS.md) is removed", F.strip_text(BARE_TEXT) == "# layer\n\nbody\n", repr(F.strip_text(BARE_TEXT)))
check("text without the import is returned unchanged", F.strip_text("plain\n") == "plain\n")

d = tempfile.mkdtemp(prefix="cut-fixups-")
os.makedirs(os.path.join(d, "sub"))
for rel, text in (("AGENTS.md", ROOT_TEXT), ("sub/AGENTS.md", BARE_TEXT), ("sub/real.md", "x\n"),
                  ("ok.md", "a\n\n@sub/real.md\n"), ("fenced.md", "```\n@nowhere.md\n```\n"), ("gone.md", "@missing.md\n")):
    with open(os.path.join(d, rel), "w") as f:
        f.write(text)
bad = F.dangling_imports(d)
check("dangling_imports finds the missing targets and only those",
      sorted(bad) == ["AGENTS.md:5 @.stem/MANAGER.md", "gone.md:1 @missing.md", "sub/AGENTS.md:5 @.stem/MANAGER.md"], bad)
changed = F.strip_manager_import(d)
bad = F.dangling_imports(d)
check("strip_manager_import rewrites both AGENTS.md; the unrelated dangling import is still reported", len(changed) == 2 and bad == ["gone.md:1 @missing.md"], (changed, bad))

# the tarball
raw = io.BytesIO()
with tarfile.open(fileobj=raw, mode="w:") as t:
    for name, text in (("p/AGENTS.md", ROOT_TEXT), ("p/other.md", "keep\n"), ("p/sub/AGENTS.md", BARE_TEXT)):
        data = text.encode()
        ti = tarfile.TarInfo(name)
        ti.size, ti.mtime, ti.mode = len(data), 1700000000, 0o644
        t.addfile(ti, io.BytesIO(data))
    ti = tarfile.TarInfo("p/bin")
    ti.type, ti.mode, ti.mtime = tarfile.DIRTYPE, 0o755, 1700000000
    t.addfile(ti)
a, b = F.strip_in_tarball(raw.getvalue()), F.strip_in_tarball(raw.getvalue())
check("strip_in_tarball is deterministic", a == b)
check("the gzip header carries no time (bytes 4 to 8) and no file name", a[4:8] == b"\0\0\0\0" and not (a[3] & 8), a[:10])
tf = tarfile.open(fileobj=io.BytesIO(a), mode="r:gz")
got = {m.name: (tf.extractfile(m).read().decode() if m.isfile() else None) for m in tf.getmembers()}
check("every AGENTS.md member lost the import, the other member is untouched, the directory is kept",
      all("@.stem" not in (got[n] or "") for n in ("p/AGENTS.md", "p/sub/AGENTS.md")) and got["p/other.md"] == "keep\n" and "p/bin" in got, got)
check("member mtimes and modes are kept", all(m.mtime == 1700000000 for m in tf.getmembers()))

# release.py build end to end on a scratch repo
r = tempfile.mkdtemp(prefix="cut-fixups-repo-")
A = ["-c", "user.name=t", "-c", "user.email=t@example.com"]


def git(*a):
    subprocess.run(["git", "-C", r] + A + list(a), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


git("init", "-q")


def put(rel, text):
    p = os.path.join(r, rel)
    os.makedirs(os.path.dirname(p) or r, exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    git("add", "-f", rel)


put("VERSION", "0.1.0\n")
put("CHANGELOG.md", "# c\n\n## 0.1.0\n\nx\n")
put("AGENTS.md", ROOT_TEXT)
put(".stem/MANAGER.md", "charter\n")
os.makedirs(os.path.join(r, "lay", "bin"))
put("lay/bin/tool", "#!/bin/sh\n")
put("MANIFEST.json", '{"schema": 1, "licence": null, "layers": {"lay": {"installer": null, "entry_points": ["lay/bin/tool"], "units": [], "licence": null}}}\n')
put(".gitattributes", "/.stem export-ignore\n")
git("commit", "-q", "-m", "first")
git("tag", "-a", "v0.1.0", "-m", "v0.1.0")
o1, o2 = os.path.join(r, "o1"), os.path.join(r, "o2")
for o in (o1, o2):
    subprocess.run([sys.executable, os.path.join(HERE, "release.py"), "--repo", r, "build", "v0.1.0", o], check=True, stdout=subprocess.DEVNULL)
t1, t2 = open(os.path.join(o1, "galaxy-brain-0.1.0.tar.gz"), "rb").read(), open(os.path.join(o2, "galaxy-brain-0.1.0.tar.gz"), "rb").read()
check("release.py build is reproducible after the fix-up", t1 == t2)
x = tempfile.mkdtemp(prefix="cut-fixups-x-")
tarfile.open(os.path.join(o1, "galaxy-brain-0.1.0.tar.gz")).extractall(x)
top = os.path.join(x, "galaxy-brain-0.1.0")
check("the tarball holds no dangling import and no .stem", F.dangling_imports(top) == [] and not os.path.exists(os.path.join(top, ".stem")), F.dangling_imports(top))
check("the repository itself still has the import (the maintainers' checkout needs it)", "@.stem/MANAGER.md" in open(os.path.join(r, "AGENTS.md")).read())

# rc_check refuses a snapshot with a dangling import. tools/rc_check.py is export-ignored, so on the PUBLIC tree it is
# absent: that case alone is skipped there (said, never silent), and everything above still runs.
RC_CHECK = os.path.join(HERE, "rc_check.py")
if not os.path.exists(RC_CHECK):
    print("SKIP  rc_check.check_tree cases: tools/rc_check.py is not in this tree (export-ignored; the public snapshot)")
else:
    import importlib.util  # noqa: E402
    spec = importlib.util.spec_from_file_location("rc_check", RC_CHECK)
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    snap = tempfile.mkdtemp(prefix="cut-fixups-snap-")
    subprocess.run(["git", "-C", snap, "init", "-q"], check=True)
    with open(os.path.join(snap, "AGENTS.md"), "w") as f:
        f.write(ROOT_TEXT)
    subprocess.run(["git", "-C", snap, "add", "-A"], check=True)

    def findings():
        c = rc.Ctx(set(), set(), {}, rc.f3.DIGESTS)                      # the real context, with no digests: only the dangling-import rule can fire here
        rc.check_tree(c, snap)
        return [f for f in c.findings if "dangling" in f[2]]

    f1 = findings()
    check("rc_check.check_tree flags the dangling import in a snapshot", len(f1) == 1 and f1[0][0] == "shape" and "@.stem/MANAGER.md" in f1[0][2], f1)
    F.strip_manager_import(snap)
    check("and is quiet once the cut has stripped it", findings() == [], findings())

print("cut_fixups_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
