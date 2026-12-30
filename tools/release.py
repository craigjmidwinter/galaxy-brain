#!/usr/bin/env python3
"""tools/release.py — the one versioned release path for the galaxy-brain monorepo.

    python3 tools/release.py check TAG          refuse a tag that disagrees with VERSION
    python3 tools/release.py build TAG OUTDIR   source tarball + SHA256SUMS for TAG
    python3 tools/release.py versions           every declared version string agrees with VERSION
    python3 tools/release.py manifest           MANIFEST.json names every shipped bin, and every path exists
    python3 tools/release.py shipped [REV]       the built tarball (not the tree) against MANIFEST.json, forbidden paths, internal notes, dangling imports
    python3 tools/release.py reproducible [REV] build the tarball twice from a scratch clone of REV (default HEAD): same sha256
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

EVERY VERSION STRING AGREES. `versions` reads the working tree's root VERSION
and every other place a release version is declared (VERSION_SOURCES below)
and fails on any that disagree, or that it cannot read. CI runs it in every
cell. `galaxybrain/__init__.py` carried `0.1.0-phase1` against VERSION's
`0.1.0` until 2026-11-23 (OSS G4 R1/R2); a new declared version is one line
in VERSION_SOURCES, not a new check.

THE MANIFEST IS COMPLETE. The root MANIFEST.json says, per layer, what ships:
installer, entry points, prefix, units and licence. `manifest` (in CI, over
the tracked tree) and `check` (at the tag) refuse a manifest that names a path
that is not there, or that misses an entry point: every tracked file directly
under `<layer>/bin/` whose name does not start with `_` must be listed.

THE ARTIFACT IS REPRODUCIBLE. `build` runs `git archive` of the tagged tree,
with the `galaxy-brain-<version>/` prefix, and writes `SHA256SUMS` in the
`sha256sum -c` format. git sets the archive's mtimes from the commit, and the
gzip is ours (`tools/cut_fixups.py`: no time or name in its header), after the one
fix-up the cut needs: every AGENTS.md loses its `@.stem/MANAGER.md` import, whose target
is export-ignored. The same tag gives the same bytes on the same git. The selftest builds
twice and compares. Across git versions it is not promised, and the checksum file, not a
rebuild, is the reference.
Across platforms it is not promised either: Windows git defaults to core.autocrlf=true and `git archive`
applies it, so a Windows build matches itself (what `reproducible` checks), not the Linux sha256.
"""
import argparse
import fnmatch
import hashlib
import os
import re
import subprocess
import sys

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?$")
PROJECT = "galaxy-brain"


#: (path from the repo root, a regex whose group 1 is the version, what it is). Every entry must
#: match exactly once; a source that stops matching is a failure, never a silent skip.
VERSION_SOURCES = (
    ("galaxy-brain/galaxybrain/__init__.py", r'^_VERSION_FALLBACK = "([^"]+)"$',
     "the galaxybrain fallback used when no VERSION file is found"),
    ("brainstem/sett.yaml", r"^  version: (\S+)$",
     "the cockpit distribution's metadata.version"),
)


def _tracked(repo, ref=None):
    """The tracked paths of the working tree (ref None) or of a commit/tag."""
    args = ["ls-files"] if ref is None else ["ls-tree", "-r", "--name-only", ref]
    return set(_git(repo, *args).decode("utf-8").splitlines())


def manifest(repo, ref=None, files=None):
    """Problems with MANIFEST.json against the tree (ref None) or the tree at ref, or against `files`, an explicit set of repo-relative
    paths (the members of a built tarball)."""
    import json
    try:
        if ref is None:
            with open(os.path.join(repo, "MANIFEST.json"), encoding="utf-8") as f:
                text = f.read()
        else:
            text = _git(repo, "show", "%s:MANIFEST.json" % ref).decode("utf-8")
        m = json.loads(text)
    except (OSError, ValueError, SystemExit) as e:
        return ["MANIFEST.json is not readable%s (%s)" % ("" if ref is None else " at " + ref, e)]
    where = "the tarball" if files is not None else "the tree"
    files = set(files) if files is not None else _tracked(repo, ref)
    layers = m.get("layers")
    if not isinstance(layers, dict) or not layers:
        return ["MANIFEST.json has no layers"]
    probs = []
    if m.get("licence") is not None and m["licence"] not in files:
        probs.append("MANIFEST.json licence %s is not in %s" % (m["licence"], where))
    for name, layer in sorted(layers.items()):
        named = []
        for key in ("installer", "installer_windows", "licence"):
            if layer.get(key) is not None:
                named.append(layer[key])
        eps = layer.get("entry_points") or []
        named += eps + list(layer.get("units") or [])
        for path in named:
            if path not in files:
                probs.append("%s: %s is named in MANIFEST.json but not in %s" % (name, path, where))
        prefix = name + "/bin/"
        shipped = {f for f in files if f.startswith(prefix) and "/" not in f[len(prefix):]
                   and not f[len(prefix):].startswith("_")}
        for path in sorted(shipped - set(eps)):
            probs.append("%s: %s ships but MANIFEST.json does not list it" % (name, path))
    return probs


def versions(repo, sources=VERSION_SOURCES):
    """Problems, empty when every declared version equals the root VERSION."""
    try:
        with open(os.path.join(repo, "VERSION"), encoding="utf-8") as f:
            want = f.read().strip()
    except OSError as e:
        return ["VERSION is not readable (%s)" % e]
    probs = [] if SEMVER.match(want) else ["VERSION is %r, not a SemVer" % want]
    for rel, pattern, what in sources:
        try:
            with open(os.path.join(repo, rel), encoding="utf-8") as f:
                found = re.findall(pattern, f.read(), re.M)
        except OSError as e:
            probs.append("%s (%s) is not readable (%s)" % (rel, what, e))
            continue
        if len(found) != 1:
            probs.append("%s (%s): expected one version declaration, found %d" % (rel, what, len(found)))
        elif found[0] != want:
            probs.append("%s (%s) says %s but VERSION says %s" % (rel, what, found[0], want))
    return probs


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
    probs += manifest(repo, tag)
    return probs


def build(repo, tag, outdir):
    probs = check(repo, tag)
    if probs:
        raise SystemExit("refusing to build %s:\n  %s" % (tag, "\n  ".join(probs)))
    ver = tag[1:]
    os.makedirs(outdir, exist_ok=True)
    name = "%s-%s.tar.gz" % (PROJECT, ver)
    path = os.path.join(outdir, name)
    # git archive to a plain tar, then the cut's one fix-up (the AGENTS.md manager import, whose target is export-ignored) and a
    # deterministic gzip: the artifact carries no import that points at a file it does not hold (tools/cut_fixups.py)
    raw = subprocess.run(["git", "-C", repo, "archive", "--format=tar", "--prefix=%s-%s/" % (PROJECT, ver), tag],
                         check=True, stdout=subprocess.PIPE).stdout
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cut_fixups
    with open(path, "wb") as f:
        f.write(cut_fixups.strip_in_tarball(raw))
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    with open(os.path.join(outdir, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write("%s  %s\n" % (digest, name))
    return path, digest


#: Paths that must not be in a release tarball, whatever else is: the development checkout's own charter copy, git metadata, the dated records.
FORBIDDEN_IN_TARBALL = (".git/", ".stem/", "katra/", "brainstem/katra/", "brainstem/.stem/")

#: Internal working notes that must never be in the exported tree (.gitattributes export-ignores the same paths): a trailing "/" is a directory,
#: anything else a pattern on the whole path. Kept here as well, so an attribute line that is dropped, misspelt or overridden fails `shipped`.
INTERNAL_NOTES = (".lead-notes/", "epic-notes/", "ROLLBACK-epic-*.md",
                  "galaxy-brain/docs/notes/REVIEW-*", "galaxy-brain/docs/notes/LEAD-NOTES*",
                  "galaxy-brain/docs/notes/ROLLBACK-*", "galaxy-brain/docs/notes/IN-90-*",
                  "minds-eye/eye-go/docs/PREVIEW.md")


def internal_notes(names):
    """The members of `names` (paths from the root of the exported tree) that are internal working notes, sorted."""
    return sorted(n for n in names if any(n.startswith(p) if p.endswith("/") else fnmatch.fnmatchcase(n, p) for p in INTERNAL_NOTES))


def shipped(repo, rev="HEAD"):
    """Problems with the BUILT TARBALL against MANIFEST.json (the audit's file-list comparison, automated). Returns (problems, member count).

    `manifest` checks MANIFEST.json against the TRACKED tree, but a tarball is `git archive` minus the export-ignore set, so a path can be tracked,
    named in the manifest, and still not ship. This builds the tarball from a scratch clone of `rev` (tagged there only), lists its members and
    asks the same questions of THEM: every path the manifest names is a member, every entry point a member under <layer>/bin is listed, no forbidden
    path (FORBIDDEN_IN_TARBALL) or internal working note (INTERNAL_NOTES) is a member, and no member imports (`@path`) a file the tarball lacks
    (tools/cut_fixups.py)."""
    import shutil
    import tarfile
    import tempfile
    probs = []
    tmp = tempfile.mkdtemp(prefix="release-shipped-")
    try:
        sha = _git(repo, "rev-parse", rev).decode().strip()
        clone = os.path.join(tmp, "clone")
        _scratch_clone(repo, sha, clone)
        with open(os.path.join(clone, "VERSION"), encoding="utf-8") as f:
            ver = f.read().strip()
        subprocess.run(["git", "-C", clone, "-c", "user.name=release", "-c", "user.email=release@example.com",
                        "tag", "-a", "v" + ver, "-m", "shipped-vs-manifest check"], check=True)
        path, _digest = build(clone, "v" + ver, os.path.join(tmp, "out"))
        top = "%s-%s/" % (PROJECT, ver)
        with tarfile.open(path) as t:
            members = [m.name for m in t.getmembers() if not m.isdir()]      # directories are implied by their files
            names = set(n[len(top):] for n in members if n.startswith(top) and not n.endswith("/") and len(n) > len(top))
            # the manifest and the plain-text imports are read out of the tarball itself
            probs += [("tarball: " + p) for p in manifest(clone, files=names)]
            probs += ["tarball: internal note %s is a member (export-ignore it)" % n for n in internal_notes(names)]
        for n in members:
            rel = n[len(top):] if n.startswith(top) else n
            if not n.startswith(top):
                probs.append("tarball: member %s is outside the %s prefix" % (n, top))
            for bad in FORBIDDEN_IN_TARBALL:
                if rel.startswith(bad) or rel == bad.rstrip("/"):
                    probs.append("tarball: forbidden path %s is a member" % rel)
        x = os.path.join(tmp, "x")
        with tarfile.open(path) as t:
            # regular files only: the tarball holds symlinks (the cockpit* aliases) and creating one fails on Windows without a privilege; no
            # import target is a symlink
            t.extractall(x, members=[m for m in t.getmembers() if m.isfile()])
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import cut_fixups
        for hit in cut_fixups.dangling_imports(os.path.join(x, top.rstrip("/"))):
            probs.append("tarball: dangling import %s" % hit)
        return probs, len(names)
    finally:
        _rmtree(tmp)


def _rmtree(path):
    """shutil.rmtree that also removes read-only files (git writes its pack and object files read-only, and on Windows a plain rmtree leaves them behind)."""
    import shutil
    import stat

    def onerror(func, p, _exc):
        try:
            os.chmod(os.path.dirname(p) or ".", stat.S_IRWXU)          # POSIX: a read-only parent directory blocks the unlink
            os.chmod(p, stat.S_IRWXU)                                  # Windows: the read-only attribute on the file itself
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerror)


def _scratch_clone(repo, sha, dest):
    """A scratch clone of `repo` at `sha`. core.longpaths: the repository has file names long enough to pass the 260-character path limit when cloned
    into a temp directory on Windows. --no-tags: the callers make tag v<VERSION> in the clone, and a checkout of a release already carries it."""
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--no-tags", "-c", "core.longpaths=true", repo, dest], check=True)
    _git(dest, "checkout", "-q", sha)


def reproducible(repo, rev="HEAD"):
    """Build the release tarball TWICE from a scratch clone of `rev`, tagged there only, and compare. Returns (problems, digest).

    The real tree, not a synthetic one (the selftest covers that): a build that depends on the time, the directory it ran in, the order of a
    directory listing or a stray untracked file would differ here. Nothing in `repo` is touched: the clone is a scratch directory, the tag exists only
    in it, and the directory is removed afterwards. `build` itself refuses a tag that disagrees with VERSION or lacks a CHANGELOG section."""
    import shutil
    import tempfile
    probs = []
    tmp = tempfile.mkdtemp(prefix="release-repro-")
    try:
        sha = _git(repo, "rev-parse", rev).decode().strip()
        clone = os.path.join(tmp, "clone")
        _scratch_clone(repo, sha, clone)
        with open(os.path.join(clone, "VERSION"), encoding="utf-8") as f:
            ver = f.read().strip()
        subprocess.run(["git", "-C", clone, "-c", "user.name=release", "-c", "user.email=release@example.com",
                        "tag", "-a", "v" + ver, "-m", "reproducibility check"], check=True)
        # two builds in two different directories, with the clone's own copy of this tool, so a path or a clock leaking in shows
        digests = []
        for n in ("a", "b"):
            out = os.path.join(tmp, "out-" + n)
            _path, d = build(clone, "v" + ver, out)
            digests.append(d)
        if digests[0] != digests[1]:
            probs.append("two builds of %s differ: %s and %s" % (sha[:10], digests[0][:16], digests[1][:16]))
        return probs, digests[0]
    finally:
        _rmtree(tmp)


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
    if a.verb == "manifest" and not a.rest:
        probs = manifest(a.repo)
        for p in probs:
            print("release: %s" % p)
        print("release: %s" % ("MANIFEST.json is INCOMPLETE" if probs else "MANIFEST.json matches the tree"))
        return 1 if probs else 0
    if a.verb == "versions" and not a.rest:
        probs = versions(a.repo)
        for p in probs:
            print("release: %s" % p)
        print("release: %s" % ("versions DISAGREE" if probs else "every version string agrees with VERSION"))
        return 1 if probs else 0
    if a.verb == "shipped" and len(a.rest) <= 1:
        probs, n = shipped(a.repo, a.rest[0] if a.rest else "HEAD")
        for p in probs:
            print("release: %s" % p)
        print("release: %s" % ("the TARBALL disagrees with MANIFEST.json" if probs else
                               "the tarball (%d files) holds every path MANIFEST.json names, lists every entry point it ships, and nothing forbidden" % n))
        return 1 if probs else 0
    if a.verb == "reproducible" and len(a.rest) <= 1:
        probs, digest = reproducible(a.repo, a.rest[0] if a.rest else "HEAD")
        for p in probs:
            print("release: %s" % p)
        print("release: %s" % ("NOT reproducible" if probs else "two builds of the same commit give the same sha256 (%s...)" % digest[:16]))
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
        os.makedirs(os.path.join(r, "lay", "bin"))
        put("lay/bin/tool", "#!/bin/sh\n")
        put("lay/bin/_helper.py", "\n")
        put("MANIFEST.json", '{"schema": 1, "licence": null, "layers": {"lay": '
            '{"installer": null, "entry_points": ["lay/bin/tool"], "units": [], "licence": null}}}\n')
        commit_tag("first", "v0.1.0")
        check_("a tag matching VERSION with a CHANGELOG section may be released",
               check(r, "v0.1.0") == [])
        out1, out2 = os.path.join(tmp, "o1"), os.path.join(tmp, "o2")
        _p1, d1 = build(r, "v0.1.0", out1)
        _p2, d2 = build(r, "v0.1.0", out2)
        check_("the artifact is reproducible: the same tag, the same sha256", d1 == d2)
        # release.yml runs these checks on a checkout of the tag: detached, no branch, and the version's own tag already there
        at = os.path.join(tmp, "at-the-tag")
        subprocess.run(["git", "init", "-q", at], check=True)
        _git(at, "fetch", "-q", r, "refs/tags/v0.1.0:refs/tags/v0.1.0")
        _git(at, "checkout", "-q", "--detach", "v0.1.0")
        for name, run in (("reproducible", lambda: reproducible(at) == ([], d1)), ("shipped", lambda: shipped(at)[0] == [])):
            try:
                passed = run()
            except subprocess.CalledProcessError:
                passed = False
            check_("%s passes on a checkout that already carries its own version tag" % name, passed)
        # a scratch clone holds read-only git files (on Windows a plain rmtree leaves them behind): _rmtree removes them
        ro = os.path.join(tmp, "ro")
        os.makedirs(os.path.join(ro, "d"))
        rof = os.path.join(ro, "d", "pack")
        with open(rof, "w") as f:
            f.write("x")
        os.chmod(rof, 0o444)
        os.chmod(os.path.join(ro, "d"), 0o555)
        _rmtree(ro)
        check_("_rmtree removes a directory holding read-only files", not os.path.exists(ro))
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

        # manifest: a bin nobody listed, and a listed path that is gone, are each refused, at the
        # tag (check) and in the tree (manifest).
        check_("manifest: the tagged tree's manifest is complete", manifest(r, "v0.1.0") == [])
        put("lay/bin/newtool", "#!/bin/sh\n")
        check_("manifest: a new bin missing from MANIFEST.json is named",
               any("lay/bin/newtool ships but MANIFEST.json does not list it" in p for p in manifest(r)))
        subprocess.run(["git", "-C", r, "rm", "-q", "--cached", "lay/bin/newtool"], check=True)
        subprocess.run(["git", "-C", r, "rm", "-q", "lay/bin/tool"], check=True)
        check_("manifest: a listed entry point that is gone is named",
               any("lay/bin/tool is named in MANIFEST.json but not in the tree" in p for p in manifest(r)))
        subprocess.run(["git", "-C", r] + A + ["commit", "-q", "-m", "drop tool"], check=True)
        put("VERSION", "0.4.0\n")
        put("CHANGELOG.md", "# Changelog\n\n## 0.4.0\n\nx\n")
        commit_tag("bad manifest", "v0.4.0")
        check_("check refuses a tag whose manifest is incomplete",
               any("lay/bin/tool is named" in p for p in check(r, "v0.4.0")))

        # internal notes: every listed directory and pattern is named, the notes that do ship are not, and `shipped` itself
        # goes from red to green on the export-ignore line alone.
        inside = [".lead-notes/a.md", "epic-notes/x/REVIEW-a.md", "ROLLBACK-epic-x.md", "galaxy-brain/docs/notes/REVIEW-a.md",
                  "galaxy-brain/docs/notes/LEAD-NOTES-a.md", "galaxy-brain/docs/notes/ROLLBACK-a.md", "galaxy-brain/docs/notes/IN-90-a.txt"]
        outside = ["README.md", "docs/epic-notes.md", "galaxy-brain/docs/notes/DESIGN-a.md", "galaxy-brain/docs/notes/PLAN.md"]
        check_("internal notes: every directory and pattern is named, other notes are not", internal_notes(inside + outside) == sorted(inside))
        os.makedirs(os.path.join(r, "epic-notes"))
        put("epic-notes/planted.md", "a note\n")
        put("lay/bin/tool", "#!/bin/sh\n")                          # the manifest is whole again: `build` refuses a tree where it is not
        put("VERSION", "0.5.0\n")
        put("CHANGELOG.md", "# Changelog\n\n## 0.5.0\n\nx\n")
        subprocess.run(["git", "-C", r] + A + ["commit", "-q", "-m", "a planted note"], check=True)
        check_("shipped: a planted internal note in the tarball is named",
               any("internal note epic-notes/planted.md is a member" in p for p in shipped(r)[0]))
        put(".gitattributes", "/epic-notes export-ignore\n")
        subprocess.run(["git", "-C", r] + A + ["commit", "-q", "-m", "ignore it"], check=True)
        check_("shipped: export-ignored, the note is gone from the tarball", not any("internal note" in p for p in shipped(r)[0]))

        # versions: agreement passes; a planted mismatch, a missing declaration and a
        # duplicate each fail, by name.
        v = os.path.join(tmp, "versions")
        os.makedirs(os.path.join(v, "pkg"))

        def vput(rel, text):
            with open(os.path.join(v, rel), "w", encoding="utf-8") as f:
                f.write(text)
        src = (("pkg/init.py", r'^_VERSION_FALLBACK = "([^"]+)"$', "fallback"),
               ("sett.yaml", r"^  version: (\S+)$", "distribution"))
        vput("VERSION", "1.4.0\n")
        vput("pkg/init.py", 'x = 1\n_VERSION_FALLBACK = "1.4.0"\n')
        vput("sett.yaml", "metadata:\n  version: 1.4.0\n")
        check_("versions: every declared version agrees", versions(v, src) == [])
        vput("pkg/init.py", '_VERSION_FALLBACK = "1.4.0-phase1"\n')
        check_("versions: a planted mismatch is named",
               any("pkg/init.py (fallback) says 1.4.0-phase1 but VERSION says 1.4.0" in p
                   for p in versions(v, src)))
        vput("pkg/init.py", "x = 1\n")
        check_("versions: a declaration that disappeared fails, never skips",
               any("found 0" in p for p in versions(v, src)))
        vput("pkg/init.py", '_VERSION_FALLBACK = "1.4.0"\n_VERSION_FALLBACK = "1.4.0"\n')
        check_("versions: two declarations in one file fail",
               any("found 2" in p for p in versions(v, src)))
        check_("versions: the real tree's sources are all named",
               {r for r, _p, _w in VERSION_SOURCES} >= {"galaxy-brain/galaxybrain/__init__.py",
                                                       "brainstem/sett.yaml"})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("release: %s" % ("ok" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
