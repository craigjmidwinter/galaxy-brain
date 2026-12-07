#!/usr/bin/env python3
"""tools/release.py — the one versioned release path for the galaxy-brain monorepo.

    python3 tools/release.py check TAG          refuse a tag that disagrees with VERSION
    python3 tools/release.py build TAG OUTDIR   source tarball + SHA256SUMS for TAG
    python3 tools/release.py --selftest

Monorepo task M4. The operator named coordinated releases as the reason for the
monorepo, and the stack had never tagged anything: 0 tags and 0 releases
across three repos (a maintainer's Q2). So this is the first release path, not a
reconciliation of three.

ONE VERSION FOR ALL THREE LAYERS. The root `VERSION` file holds a SemVer, and
the tag is `v` + that version. `check` refuses:
  * a tag that is not `vMAJOR.MINOR.PATCH` (an optional -prerelease is allowed);
  * a tag whose version is not the VERSION file's at that commit;
  * a version with no `## <version>` section in the root CHANGELOG.md —
    because a release nobody described is a tag, not a release.

THE ARTIFACT IS REPRODUCIBLE. `build` runs `git archive` of the tagged tree,
with the `galaxy-brain-<version>/` prefix, and writes `SHA256SUMS` in the
`sha256sum -c` format. git sets the archive's mtimes from the commit, and the
gzip is `git archive`'s own, so the same tag gives the same bytes on the same
git. The selftest builds twice and compares. Across git versions it is not
promised, and the checksum file, not a rebuild, is the reference.
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?$")
PROJECT = "galaxy-brain"


def _git(repo, *args):
    p = subprocess.run(["git", "-C", repo] + list(args), capture_output=True)
    if p.returncode != 0:
        raise SystemExit("git %s: %s" % (" ".join(args), p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout


def check(repo, tag):
    """[problems] — empty means the tag may be released."""
    probs = []
    if not tag.startswith("v") or not SEMVER.match(tag[1:]):
        return ["tag %r is not vMAJOR.MINOR.PATCH" % tag]
    ver = tag[1:]
    try:
        have = _git(repo, "show", "%s:VERSION" % tag).decode("utf-8").strip()
    except SystemExit as e:
        return ["VERSION is not readable at %s (%s)" % (tag, e)]
    if not SEMVER.match(have):
        probs.append("VERSION at %s is %r, not a SemVer" % (tag, have))
    elif have != ver:
        probs.append("tag %s says %s but VERSION at that commit says %s" % (tag, ver, have))
    try:
        log = _git(repo, "show", "%s:CHANGELOG.md" % tag).decode("utf-8")
    except SystemExit:
        log = ""
    if not re.search(r"(?m)^## \[?%s\]?(\s|$)" % re.escape(ver), log):
        probs.append("CHANGELOG.md at %s has no '## %s' section — a release nobody "
                     "described is a tag, not a release" % (tag, ver))
    return probs


def build(repo, tag, outdir):
    probs = check(repo, tag)
    if probs:
        raise SystemExit("refusing to build %s:\n  %s" % (tag, "\n  ".join(probs)))
    ver = tag[1:]
    os.makedirs(outdir, exist_ok=True)
    name = "%s-%s.tar.gz" % (PROJECT, ver)
    path = os.path.join(outdir, name)
    _git(repo, "archive", "--format=tar.gz", "--prefix=%s-%s/" % (PROJECT, ver),
         "-o", path, tag)
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    with open(os.path.join(outdir, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write("%s  %s\n" % (digest, name))
    return path, digest


def main(argv):
    ap = argparse.ArgumentParser(prog="release")
    ap.add_argument("verb", nargs="?", help="check | build")
    ap.add_argument("rest", nargs="*")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_intermixed_args(argv)
    if a.selftest:
        return _selftest()
    if a.verb == "check" and len(a.rest) == 1:
        probs = check(a.repo, a.rest[0])
        for p in probs:
            print("release: %s" % p)
        print("release: %s" % ("REFUSED" if probs else "%s may be released" % a.rest[0]))
        return 1 if probs else 0
    if a.verb == "build" and len(a.rest) == 2:
        path, digest = build(a.repo, a.rest[0], a.rest[1])
        print("%s  %s" % (digest, os.path.basename(path)))
        return 0
    ap.print_help()
    return 2


def _selftest():
    import shutil
    import tempfile
    ok = True

    def check_(label, cond):
        nonlocal ok
        print("%s %s" % ("ok  " if cond else "FAIL", label))
        ok = ok and bool(cond)

    tmp = tempfile.mkdtemp(prefix="release-selftest-")
    A = ["-c", "user.name=t", "-c", "user.email=t@t"]
    try:
        r = os.path.join(tmp, "repo")
        subprocess.run(["git", "init", "-q", r], check=True)

        def put(rel, text):
            with open(os.path.join(r, rel), "w") as f:
                f.write(text)
            subprocess.run(["git", "-C", r, "add", rel], check=True)

        def commit_tag(msg, tag):
            subprocess.run(["git", "-C", r] + A + ["commit", "-q", "-m", msg], check=True)
            subprocess.run(["git", "-C", r] + A + ["tag", "-a", tag, "-m", tag], check=True)

        put("VERSION", "0.1.0\n")
        put("CHANGELOG.md", "# Changelog\n\n## 0.1.0\n\nThe monorepo.\n")
        put("README.md", "stack\n")
        commit_tag("first", "v0.1.0")
        check_("a tag matching VERSION with a CHANGELOG section may be released",
               check(r, "v0.1.0") == [])
        out1, out2 = os.path.join(tmp, "o1"), os.path.join(tmp, "o2")
        _p1, d1 = build(r, "v0.1.0", out1)
        _p2, d2 = build(r, "v0.1.0", out2)
        check_("the artifact is reproducible: the same tag, the same sha256", d1 == d2)
        sums = open(os.path.join(out1, "SHA256SUMS")).read()
        check_("SHA256SUMS is in sha256sum -c format",
               sums == "%s  galaxy-brain-0.1.0.tar.gz\n" % d1)
        listing = subprocess.run(["tar", "-tzf", os.path.join(out1, "galaxy-brain-0.1.0.tar.gz")],
                                 capture_output=True, text=True).stdout.split()
        check_("the tarball holds the tree under galaxy-brain-0.1.0/",
               "galaxy-brain-0.1.0/VERSION" in listing)

        # the refusals — each proven to fire
        put("README.md", "stack 2\n")
        commit_tag("mismatch", "v0.2.0")
        check_("a tag whose version is not VERSION's is refused",
               any("VERSION at that commit says 0.1.0" in p for p in check(r, "v0.2.0")))
        put("VERSION", "0.3.0\n")
        commit_tag("no changelog", "v0.3.0")
        check_("a version with no CHANGELOG section is refused",
               any("no '## 0.3.0' section" in p for p in check(r, "v0.3.0")))
        check_("a tag that is not vMAJOR.MINOR.PATCH is refused",
               check(r, "release-1") != [] and check(r, "v1.2") != [])
        try:
            build(r, "v0.3.0", os.path.join(tmp, "o3"))
            refused = False
        except SystemExit:
            refused = True
        check_("build refuses what check refuses — no artifact for a bad tag", refused
               and not os.path.exists(os.path.join(tmp, "o3", "SHA256SUMS")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("release: %s" % ("ok" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
