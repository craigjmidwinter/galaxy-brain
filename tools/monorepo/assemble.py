#!/usr/bin/env python3
"""tools/monorepo/assemble.py — build the galaxy-brain monorepo from the three repos.

    python3 tools/monorepo/assemble.py --out DIR \\
        --galaxy-brain SRC[@SHA] --brainstem SRC[@SHA] --minds-eye SRC[@SHA]

This is monorepo task M3. It is a SCRIPT rather than a set of commands someone
typed, so the trial a reviewer reads and the push M5 makes are the same
construction, re-runnable from pinned SHAs. It never touches a remote: it
clones from local paths into DIR and writes nothing anywhere else.

The construction (epic `monorepo-galaxy-brain-brainstem-and-minds-eye-in-one-repository`):

  1. MANIFEST BEFORE — a full walk of `git ls-files katra` in each repo at its
     SHA: path, size, sha256. Directories are never named, because naming
     entries/decisions/epics/tasks once dropped articles/ and media/.
  2. MOVE — in each repo, ONE commit `git mv`s every top-level entry under
     `<layer>/`.
  3. MERGE — galaxy-brain's history is the base (the name is galaxy-brain).
     The other two are merged with --allow-unrelated-histories. Nothing is
     rewritten, so EVERY ORIGINAL SHA stays reachable and unchanged. The
     fleet's docs cite about 500 of them.
  4. KATRA, in two commits so each can be checked alone:
       a. pure renames into one root store. Content is byte-identical, which
          MANIFEST AFTER proves by hash. The three config.yml become one (the operator,
          fa9395, option A) with the originals kept verbatim as comments.
          Identical .gitignore files collapse to one.
       b. a `layer:<name>` tag added to each markdown artifact's frontmatter.
          The diff is tag lines only, and this script checks that too.
  5. ROOT — AGENTS.md (canonical), a one-line CLAUDE.md, README.md,
     .stem/projects declaring the three layers (M1), tools/ lifted to the root,
     and the single CI workflow.

What breaks is RECORDED, not silently fixed (review item 5). This script
writes `ASSEMBLY.json` with the manifests, the reachability proof and the list
of known breaks. `rehearse.sh` runs the suites.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

LAYERS = ("galaxy-brain", "brainstem", "minds-eye")
BASE = "galaxy-brain"
# THE COMMIT IDENTITY IS AN ARGUMENT, NEVER A CONSTANT (a reviewer's lap-4 flag): a
# hard-coded personal address here would be stamped on every assembled commit
# and published with them. The real run takes --author-name/--author-email;
# the selftest uses a reserved example.invalid identity.
AUTHOR = ["-c", "user.name=Assembler Selftest", "-c", "user.email=selftest@example.invalid"]
TRAILER = "\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
MD_DIRS = ("entries", "decisions", "epics", "tasks", "articles")


def git(repo, *args, capture=True):
    p = subprocess.run(["git", "-C", repo] + list(args), capture_output=capture, text=True)
    if p.returncode != 0:
        raise SystemExit("git %s failed in %s:\n%s" % (" ".join(args), repo, p.stderr))
    return p.stdout.strip() if capture else ""


def commit(repo, msg):
    git(repo, *AUTHOR, "commit", "-q", "-m", msg + TRAILER)
    return git(repo, "rev-parse", "HEAD")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def katra_manifest(repo, prefix="katra"):
    """{path: {size, sha256}} for every TRACKED file under prefix — a walk,
    not a list of directory names."""
    out = {}
    listed = git(repo, "ls-files", "-z", "--", prefix)
    for rel in [r for r in listed.split("\0") if r]:
        full = os.path.join(repo, rel)
        out[rel] = {"size": os.path.getsize(full), "sha256": sha256(full)}
    return out


def move_under(repo, layer):
    top = [e for e in git(repo, "ls-tree", "--name-only", "HEAD").splitlines() if e]
    os.makedirs(os.path.join(repo, layer), exist_ok=True)
    for e in top:
        git(repo, "mv", e, "%s/%s" % (layer, e))
    return commit(repo, "monorepo: move %s under %s/\n\nOne commit, renames only, so every "
                        "earlier SHA of %s stays reachable and unchanged in the monorepo."
                  % (layer, layer, layer))


def add_layer_tag(text, layer):
    """Insert `layer:<name>` into a katra frontmatter's tags. Returns new text
    or None if there is no frontmatter to tag."""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 4)
    if end < 0:
        return None
    fm, rest = text[4:end], text[end:]
    tag = "    - layer:%s" % layer
    lines = fm.split("\n")
    if any(ln.strip() == "- layer:%s" % layer for ln in lines):
        return text
    for i, ln in enumerate(lines):
        if ln.startswith("tags:"):
            j = i + 1
            while j < len(lines) and lines[j].startswith(("    - ", "  - ", "- ")):
                j += 1
            if ln.strip() == "tags: []":
                lines[i] = "tags:"
            lines.insert(j, tag)
            return "---\n" + "\n".join(lines) + rest
    # no tags key: add one before `summary:` or at the end of the frontmatter
    at = next((i for i, ln in enumerate(lines) if ln.startswith(("summary:", "type:"))), len(lines))
    lines[at:at] = ["tags:", tag]
    return "---\n" + "\n".join(lines) + rest


ROOT_CONFIG = """title: galaxy-brain
description: One repository for the Galaxy Brain stack — galaxy-brain, brainstem and minds-eye, one roadmap.
accent: '#e0533d'
commitPrefix: 'katra:'

# ONE ROADMAP (the operator, [ask:20260927-fa9395], option A). The three layer stores
# merged here on the monorepo move. Each artifact carries a `layer:<name>` tag.
# The three original configs, kept verbatim so nothing about them is lost:
#
{originals}"""


def _selftest():
    """Three tiny repos, assembled: reachability, the katra proof, tag-only."""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="assemble-selftest-")
    ok = True

    def check(label, cond):
        nonlocal ok
        print("%s %s" % ("ok  " if cond else "FAIL", label))
        ok = ok and bool(cond)

    def mk(name, files):
        r = os.path.join(tmp, "src", name)
        os.makedirs(r)
        subprocess.run(["git", "init", "-q", "-b", "main", r], check=True)
        for i, (rel, text) in enumerate(files):
            full = os.path.join(r, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(text)
            git(r, "add", rel)
            git(r, *AUTHOR, "commit", "-q", "-m", "%s %d" % (name, i))
        return r
    task = "---\ntitle: t\nsummary: s\ntype: task\n---\nbody\n"
    tagged = "---\ntitle: a\ntags:\n    - x\ntype: article\n---\nbody\n"
    try:
        srcs = {
            "galaxy-brain": mk("galaxy-brain", [
                ("README.md", "galaxy-brain layer\n"), ("katra/config.yml", "title: GB\n"),
                ("katra/articles/a.md", tagged), ("katra/.gitignore", ".state/\n")]),
            "brainstem": mk("brainstem", [
                ("README.md", "bs\n"), ("katra/config.yml", "title: BS\n"),
                ("katra/tasks/t1.md", task), ("katra/.gitignore", ".state/\n"),
                ("docs/spec.md", "the spec\n"),
                ("katra/tasks/t3.md", "---\ntitle: s\nspec: docs/spec.md\ntype: task\n---\nb\n"),
                (".github/workflows/tests.yml", "name: t\n"),
                ("tools/boundaries.py", "# gate\n"), (".stem/MANAGER.md", "charter\n")]),
            "minds-eye": mk("minds-eye", [
                ("README.md", "me\n"), ("katra/config.yml", "title: ME\naccent: '#C8933A'\n"),
                ("katra/tasks/t2.md", task), ("katra/media/m.html", "<p>\n")]),
        }
        out = os.path.join(tmp, "out")
        with open(os.devnull, "w") as dn:
            import contextlib
            with contextlib.redirect_stdout(dn):
                main(["--out", out, "--rebuild", "--author-name", "Assembler Selftest",
                      "--author-email", "selftest@example.invalid"]
                     + sum([["--" + l, srcs[l]] for l in LAYERS], []))
        rep = json.load(open(os.path.join(out, "ASSEMBLY.json")))
        trial = os.path.join(out, "galaxy-brain")
        check("every original commit is reachable and unchanged, all three layers",
              all(rep["layers"][l]["original_commits_missing"] == [] and
                  rep["layers"][l]["original_commits_reachable"] == rep["layers"][l]["commits"]
                  for l in LAYERS))
        orig = git(srcs["minds-eye"], "rev-parse", "HEAD")
        check("a source SHA resolves, unchanged, in the monorepo",
              git(trial, "cat-file", "-t", orig) == "commit")
        kp = rep["katra_proof"]
        check("katra full walk: articles/ and media/ counted, nothing lost",
              kp["before_total_tracked"] == 10 and kp["lost"] == []
              and kp["moved_byte_identical"] == 6
              and os.path.exists(os.path.join(trial, "katra", "articles", "a.md"))
              and os.path.exists(os.path.join(trial, "katra", "media", "m.html")))
        cfg = open(os.path.join(trial, "katra", "config.yml")).read()
        check("one root config, the three originals verbatim as comments",
              "title: galaxy-brain" in cfg and "# title: ME" in cfg and "# accent: '#C8933A'" in cfg)
        check("the tag commit changed tag lines only, and tagged what it should",
              rep["katra_tag_proof"]["non_tag_changed_lines"] == []
              and "    - layer:minds-eye" in open(os.path.join(trial, "katra", "tasks", "t2.md")).read()
              and "    - layer:galaxy-brain" in open(os.path.join(trial, "katra", "articles", "a.md")).read())
        check("root files: .stem/projects, tools/ lifted, ci/pages/release workflows, "
              "VERSION 0.1.0, a CHANGELOG with its section",
              open(os.path.join(trial, ".stem", "projects")).read().count("\n") >= 3
              and os.path.exists(os.path.join(trial, "tools", "boundaries.py"))
              and all(os.path.exists(os.path.join(trial, ".github", "workflows", w))
                      for w in ("ci.yml", "pages.yml", "release.yml"))
              and open(os.path.join(trial, "VERSION")).read().strip() == "0.1.0"
              and "## 0.1.0" in open(os.path.join(trial, "CHANGELOG.md")).read())
        t3 = open(os.path.join(trial, "katra", "tasks", "t3.md")).read()
        check("a layer-only spec is repointed to its layer, in a spec-only commit",
              "spec: brainstem/docs/spec.md" in t3
              and rep.get("katra_specs_repointed") == [{"file": "katra/tasks/t3.md",
                                                        "from": "docs/spec.md",
                                                        "to": "brainstem/docs/spec.md"}])
        check("each layer's inert .github/ is removed; the root's stays",
              not os.path.exists(os.path.join(trial, "brainstem", ".github"))
              and os.path.exists(os.path.join(trial, ".github", "workflows", "ci.yml"))
              and rep.get("layer_github_removed") == ["brainstem/.github"])
        try:
            with open(os.devnull, "w") as dn:
                import contextlib
                with contextlib.redirect_stdout(dn):
                    main(["--out", out, "--rebuild", "--author-name", "Assembler Selftest",
                      "--author-email", "selftest@example.invalid"]
                     + sum([["--" + l, srcs[l]] for l in LAYERS], []))
            refused = False
        except SystemExit:
            refused = True
        check("it refuses to build over an existing output", refused)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("assemble: %s" % ("ok" if ok else "FAILED"))
    return 0 if ok else 1


def main(argv):
    if argv == ["--selftest"]:
        return _selftest()
    ap = argparse.ArgumentParser(prog="assemble")
    ap.add_argument("--out", required=True)
    ap.add_argument("--author-name", required=True, help="the assembled commits' author name")
    ap.add_argument("--author-email", required=True,
                    help="the assembled commits' author email (a noreply address for a public build)")
    ap.add_argument("--rebuild", action="store_true",
                    help="acknowledge this is a HISTORICAL rebuild (README.md, 'Retired')")
    for l in LAYERS:
        ap.add_argument("--" + l, required=True, help="SRC[@SHA]")
    a = ap.parse_args(argv)
    if not a.rebuild:
        raise SystemExit("assemble: RETIRED. The monorepo was assembled once (M5); root/ holds "
                         "that build's snapshots, not the live root files. Pass --rebuild to run "
                         "a historical rebuild into a new --out directory.")
    global AUTHOR
    AUTHOR = ["-c", "user.name=%s" % a.author_name, "-c", "user.email=%s" % a.author_email]
    out = os.path.realpath(a.out)
    if os.path.exists(out):
        raise SystemExit("%s exists — refusing to build over it" % out)
    work = os.path.join(out, "work")
    os.makedirs(work)
    report = {"layers": {}, "breaks": []}

    # 0-1. clone at the pinned SHA, manifest before
    for l in LAYERS:
        spec = getattr(a, l.replace("-", "_"))
        src, _, sha = spec.partition("@")
        dst = os.path.join(work, l)
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", src, dst], check=True)
        if sha:
            git(dst, "checkout", "-q", "-B", "main", sha)
        else:
            git(dst, "checkout", "-q", "-B", "main")
        head = git(dst, "rev-parse", "HEAD")
        commits = git(dst, "rev-list", "HEAD").splitlines()
        report["layers"][l] = {"source": src, "head": head, "commits": len(commits),
                               "katra_before": katra_manifest(dst)}

    # 2. move each under its layer directory
    for l in LAYERS:
        report["layers"][l]["move_commit"] = move_under(os.path.join(work, l), l)

    # 3. merge onto galaxy-brain's history
    trial = os.path.join(out, "galaxy-brain")
    shutil.move(os.path.join(work, BASE), trial)
    for l in LAYERS:
        if l == BASE:
            continue
        git(trial, "fetch", "-q", os.path.join(work, l), "main:refs/heads/import-" + l)
        git(trial, *AUTHOR, "merge", "-q", "--allow-unrelated-histories", "--no-edit",
            "-m", "monorepo: merge %s's full history under %s/%s" % (l, l, TRAILER),
            "import-" + l)
        git(trial, "branch", "-q", "-D", "import-" + l)
    report["merged_head"] = git(trial, "rev-parse", "HEAD")

    # reachability: every original commit, unchanged, is an ancestor of HEAD
    reach = set(git(trial, "rev-list", "HEAD").splitlines())
    for l in LAYERS:
        orig = set(git(os.path.join(work, l) if l != BASE else trial, "rev-list",
                       report["layers"][l]["head"]).splitlines())
        missing = sorted(orig - reach)
        report["layers"][l]["original_commits_reachable"] = len(orig) - len(missing)
        report["layers"][l]["original_commits_missing"] = missing

    # 4a. katra: pure renames into one root store
    moved, collisions, dropped = {}, [], {}
    originals = []
    for l in LAYERS:
        for rel in sorted(report["layers"][l]["katra_before"]):
            src = "%s/%s" % (l, rel)
            dst = rel                                   # katra/<sub>/<file> at the root
            if rel == "katra/config.yml":
                with open(os.path.join(trial, src), encoding="utf-8") as f:
                    originals.append((l, f.read()))
                git(trial, "rm", "-q", src)
                dropped[src] = "merged into katra/config.yml (verbatim as comments)"
                continue
            if rel == "katra/.gitignore" and os.path.exists(os.path.join(trial, dst)):
                if sha256(os.path.join(trial, dst)) == sha256(os.path.join(trial, src)):
                    git(trial, "rm", "-q", src)
                    dropped[src] = "identical to katra/.gitignore already moved"
                    continue
            if os.path.exists(os.path.join(trial, dst)):
                collisions.append(src)
                continue
            os.makedirs(os.path.dirname(os.path.join(trial, dst)), exist_ok=True)
            git(trial, "mv", src, dst)
            moved[src] = dst
    if collisions:
        raise SystemExit("katra collisions, refusing to guess: %s" % collisions)
    with open(os.path.join(trial, "katra", "config.yml"), "w", encoding="utf-8") as f:
        f.write(ROOT_CONFIG.format(originals="".join(
            "# --- %s/katra/config.yml ---\n%s" % (l, "".join("# " + ln + "\n" if ln else "#\n"
                                                              for ln in txt.splitlines()))
            for l, txt in originals)))
    git(trial, "add", "katra/config.yml")
    report["katra_rename_commit"] = commit(
        trial, "katra: one root store — the three layer stores moved by path\n\n"
               "Renames only; content byte-identical (ASSEMBLY.json manifests). The three "
               "config.yml become one (the operator, fa9395, option A), originals verbatim as comments.")
    after = katra_manifest(trial)
    report["katra_after"] = after
    # the no-loss proof: every before-file maps to an after-file with the same bytes
    lost = []
    for l in LAYERS:
        for rel, meta in report["layers"][l]["katra_before"].items():
            src = "%s/%s" % (l, rel)
            if src in dropped:
                continue
            got = after.get(moved.get(src, ""))
            if not got or got["sha256"] != meta["sha256"]:
                lost.append(src)
    before_total = sum(len(report["layers"][l]["katra_before"]) for l in LAYERS)
    report["katra_proof"] = {
        "before_total_tracked": before_total, "moved_byte_identical": len(moved) - len(lost),
        "merged_or_collapsed": dropped, "lost": lost,
        "after_total_tracked": len(after)}
    if lost:
        raise SystemExit("katra lost or altered files: %s" % lost)

    # 4b. layer tags, then prove the diff is tag lines only
    tagged = 0
    for src, dst in moved.items():
        parts = dst.split("/")
        if len(parts) != 3 or parts[1] not in MD_DIRS or not dst.endswith(".md"):
            continue
        layer = src.split("/", 1)[0]
        p = os.path.join(trial, dst)
        with open(p, encoding="utf-8") as f:
            text = f.read()
        new = add_layer_tag(text, layer)
        if new is None:
            report["breaks"].append("katra artifact without frontmatter, left untagged: %s" % dst)
            continue
        if new != text:
            with open(p, "w", encoding="utf-8") as f:
                f.write(new)
            tagged += 1
    git(trial, "add", "-A", "katra")
    report["katra_tag_commit"] = commit(
        trial, "katra: tag every artifact with its layer (layer:<name>)\n\nFrontmatter tag "
               "lines only; ASSEMBLY.json records the check.")
    diff = git(trial, "diff", "-U0", report["katra_rename_commit"], "HEAD", "--", "katra")
    body = [ln for ln in diff.splitlines()
            if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    non_tag = [ln for ln in body if not re.match(r"^\+(    - layer:[a-z-]+|tags:)$", ln)
               and not re.match(r"^-tags: \[\]$", ln)]
    report["katra_tag_proof"] = {"artifacts_tagged": tagged, "non_tag_changed_lines": non_tag}
    if non_tag:
        raise SystemExit("the tag commit changed more than tag lines: %s" % non_tag[:5])

    # 4c. katra specs that resolve only inside their layer (M3 break 2): a task's
    #     `spec: docs/X.md` meant the brainstem repo's docs/; at the monorepo root it
    #     is brainstem/docs/X.md. Repointed in their OWN commit, verified spec-only.
    repointed = []
    for dst in sorted(set(moved.values())):
        p = os.path.join(trial, dst)
        if not dst.endswith(".md"):
            continue
        with open(p, encoding="utf-8") as f:
            text = f.read()
        m = re.search(r"(?m)^spec: *[\"']?([^\"'\n]+?)[\"']?\s*$", text.split("\n---", 1)[0])
        if not m:
            continue
        ref = m.group(1).strip()
        layer = next(src.split("/", 1)[0] for src, d in moved.items() if d == dst)
        if os.path.exists(os.path.join(trial, ref)) or not os.path.exists(os.path.join(trial, layer, ref)):
            continue
        new = text.replace(m.group(0), m.group(0).replace(ref, "%s/%s" % (layer, ref)), 1)
        with open(p, "w", encoding="utf-8") as f:
            f.write(new)
        repointed.append({"file": dst, "from": ref, "to": "%s/%s" % (layer, ref)})
    if repointed:
        git(trial, "add", "-A", "katra")
        report["katra_spec_commit"] = commit(
            trial, "katra: repoint %d spec path(s) to their layer (docs/X -> <layer>/docs/X)"
                   % len(repointed))
        d2 = git(trial, "diff", "-U0", "HEAD~1", "HEAD", "--", "katra")
        body2 = [ln for ln in d2.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
        stray = [ln for ln in body2 if not re.match(r"^[+-]spec: ", ln)]
        if stray:
            raise SystemExit("the spec commit changed more than spec lines: %s" % stray[:5])
    report["katra_specs_repointed"] = repointed

    # 5. root files
    here = os.path.dirname(os.path.realpath(__file__))
    for name in ("AGENTS.md", "CLAUDE.md", "README.md"):
        shutil.copyfile(os.path.join(here, "root", name), os.path.join(trial, name))
    os.makedirs(os.path.join(trial, ".stem"), exist_ok=True)
    with open(os.path.join(trial, ".stem", "projects"), "w", encoding="utf-8") as f:
        f.write("# The layers of the stack (monorepo M1): a cwd inside one keys\n"
                "# remote#<layer> for stem-memory and stem-skill, and still sees the root.\n"
                + "".join(l + "\n" for l in LAYERS))
    os.makedirs(os.path.join(trial, ".github", "workflows"), exist_ok=True)
    for name in ("VERSION", "CHANGELOG.md"):
        shutil.copyfile(os.path.join(here, "root", name), os.path.join(trial, name))
    for wf in ("ci.yml", "pages.yml", "release.yml"):
        shutil.copyfile(os.path.join(here, "root", wf),
                        os.path.join(trial, ".github", "workflows", wf))
    # The manager's charter at the root, where the one manager's cwd is: the
    # root AGENTS.md imports it. stem-install re-renders it at cutover (M6).
    src_mgr = os.path.join(trial, "brainstem", ".stem", "MANAGER.md")
    if os.path.exists(src_mgr):
        shutil.copyfile(src_mgr, os.path.join(trial, ".stem", "MANAGER.md"))
    git(trial, "mv", "brainstem/tools", "tools")
    # Each layer's .github/ is inert in a monorepo (GitHub reads only the root's)
    # and is superseded by the root workflows: removed here, recorded (M3 break 4).
    removed_github = []
    for l in LAYERS:
        if os.path.isdir(os.path.join(trial, l, ".github")):
            git(trial, "rm", "-r", "-q", "%s/.github" % l)
            removed_github.append("%s/.github" % l)
    report["layer_github_removed"] = removed_github
    git(trial, "add", "-A", "AGENTS.md", "CLAUDE.md", "README.md", "VERSION", "CHANGELOG.md",
        ".stem", ".github", "tools")
    report["root_commit"] = commit(
        trial, "monorepo: root — AGENTS.md, CLAUDE.md, README, .stem/projects, tools/, one CI workflow")
    report["head"] = git(trial, "rev-parse", "HEAD")

    # what the construction itself knows breaks — recorded, not fixed
    report["breaks"].append(
        "the root .stem/MANAGER.md is a copy of brainstem's rendered charter; stem-install "
        "re-renders it at the root at cutover (M6)")
    with open(os.path.join(out, "ASSEMBLY.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, sort_keys=True)
    print(json.dumps({k: report[k] for k in ("merged_head", "head", "katra_proof",
                                             "katra_tag_proof")}, indent=2))
    for l in LAYERS:
        L = report["layers"][l]
        print("%s: %s commits at %s; reachable %d, missing %d" % (
            l, L["commits"], L["head"][:9], L["original_commits_reachable"],
            len(L["original_commits_missing"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
