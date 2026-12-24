#!/usr/bin/env python3
"""stability.py: the public surface, generated from the code, and the CI gate on it.

STABILITY.md, "How this is checked": a surface file is generated from the code and CI fails when
the committed copy differs. A route or flag added without regenerating the file fails the build,
and so does one removed: the diff is the review prompt that the change is a public one.

    tools/stability.py generate     write docs/SURFACE.json from the tree
    tools/stability.py check        exit 1, with the diff, if docs/SURFACE.json is stale
    tools/stability.py compare [--against REF]
                                    the surface against the newest v* tag (or REF), under the
                                    release rules: exit 1, naming each broken item
    tools/stability.py --selftest   the fault tests: an added flag, route or event state fails,
                                    and the release rules hold

WHAT IS IN IT (v1):

  * entry_points: MANIFEST.json's list per layer. A symlink is recorded as an alias of its target.
  * cli: each entry point's argparse tree: subcommands, flags, positionals, nargs, choices and
    `required`. Hidden flags (help=SUPPRESS, so every `--selftest`), help text, metavars and
    defaults are not surface (STABILITY.md: human-readable output is not covered). An entry point
    that does not build its parser with argparse is recorded as {"argparse": false}: its surface
    is not captured yet, and the file says so rather than inventing one.
  * routes: gbd's route table (galaxybrain.api.ROUTES) and stemd's served routes
    (stemd.served_routes(), plus every route an eye door may serve, stemd.eye_routes(), so a
    door-only route is never invisible here). The control and sensitive routes STABILITY.md lists carry
    `"unstable": true`.

  * events: the bus line format. The ten base keys, the payload keys, the `session` prefixes and
    every state galaxybrain writes (`galaxybrain.events`); every kind brainstem documents (the
    first column of brainstem/schema/events.md, which STABILITY.md makes the public list); and the
    `schema` number of each kind that is not 1 (the grant lines, `_stem_grant.KINDS` at
    `_stem_grant.SCHEMA`; read only, never changed here).
  * input_documents: the `version` each input document is at (job spec, envelope, project file).

THE COMPARISON WITH THE LAST RELEASE (`compare`): both surfaces are flattened to named items (a
flag, a route, a state, ...). A PATCH with any change fails; a removed or changed item needs a
higher MINOR and an earlier `### Deprecated` line naming it; an added item needs an `### Added`
line naming it under the new version's CHANGELOG section. Unstable routes promise nothing and
are left out. With no tag yet, there is nothing to compare and it passes.

HOW A PARSER IS READ WITHOUT RUNNING THE TOOL. Each entry point runs in a child interpreter whose
`ArgumentParser.parse_args` and `parse_known_args` are replaced: the first call dumps the parser it
was called on and stops the program. Every tool that builds its parser before acting is therefore
stopped before it acts. A tool that acts before parsing (or never parses) could still act, so the
child gets argv `--help` (a hand-rolled dispatcher prints its usage), then an unknown flag when
`--help` was answered by hand before any parser was built (`PROBES`), a scratch HOME and state
directories, a private TMUX_TMPDIR, and a PATH without tmux. It never sees the operator's tmux
server or state.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SURFACE = os.path.join("docs", "SURFACE.json")
MARK = "\x00SURFACE "
TIMEOUT = 60
#: The argv each entry point is tried with, in order, until one reaches argparse. `--help` first,
#: so a hand-rolled dispatcher prints its usage instead of acting; an unknown flag second, for a
#: tool that answers `--help` itself before it builds its parser (`fab`).
PROBES = ("--help", "--stability-probe")

#: STABILITY.md, "Control and sensitive routes: published, never stable". A route is unstable when
#: its path equals one of these or starts with one ending in "/".
#: /api/sessions-index and /api/focus (eye-contract/1, SC-05) stay unstable until the eye has
#: shipped to every node; the eye's promise is its contract number, not this class.
UNSTABLE_ROUTES = ("/api/type", "/api/press", "/api/send", "/api/enqueue", "/api/pane/",
                   "/api/transcript", "/api/unlock", "/api/secret-inventory",
                   "/api/sessions-index", "/api/focus")

# The child: run one script with argparse intercepted, print its tree after MARK.
_CLI_CHILD = r'''
import argparse, json, os, runpy, sys
MARK = "\x00SURFACE "
script, probe = sys.argv[1], sys.argv[2]

class _Got(BaseException):
    pass

def tree(p):
    out = {"options": [], "positionals": [], "subcommands": {}}
    for a in p._actions:
        if a.help == argparse.SUPPRESS or isinstance(a, argparse._HelpAction):
            continue
        if isinstance(a, argparse._SubParsersAction):
            for name, sp in sorted(a.choices.items()):
                out["subcommands"][name] = tree(sp)
            continue
        rec = {"action": type(a).__name__.lstrip("_"),
               "nargs": a.nargs if a.nargs is None or isinstance(a.nargs, int) else str(a.nargs)}
        if a.choices is not None:
            rec["choices"] = sorted(str(c) for c in a.choices)
        if a.option_strings:
            rec["flags"] = sorted(a.option_strings)
            rec["required"] = bool(a.required)
            out["options"].append(rec)
        else:
            rec["name"] = a.dest
            out["positionals"].append(rec)
    out["options"].sort(key=lambda r: r["flags"])
    return out

def grab(self, *a, **k):
    sys.stdout.write(MARK + json.dumps(tree(self), sort_keys=True) + "\n")
    sys.stdout.flush()
    raise _Got()

argparse.ArgumentParser.parse_args = grab
argparse.ArgumentParser.parse_known_args = grab
# The intermixed pair too: in newer CPython (3.13, and later 3.12 point releases) they no longer go through
# parse_known_args (they call a private _parse_known_args2), so a tool that parses intermixed read as
# {"argparse": false} there. Older CPython reached parse_known_args only after setting every positional's
# nargs to SUPPRESS (its first, optionals-only pass), and that is how docs/SURFACE.json has recorded those
# positionals since 0.1.0. Recording them the same way on every interpreter keeps the file from changing
# with the Python that generates it; their real nargs would be a surface change of their own.
def grab_intermixed(self, *a, **k):
    for act in self._get_positional_actions():
        act.nargs = argparse.SUPPRESS
    grab(self)

argparse.ArgumentParser.parse_intermixed_args = grab_intermixed
argparse.ArgumentParser.parse_known_intermixed_args = grab_intermixed
sys.argv = [script, probe]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
try:
    runpy.run_path(script, run_name="__main__")
except BaseException:
    pass
'''

# The child for routes: gbd's table and stemd's served set.
_ROUTE_CHILD = r'''
import importlib.machinery, importlib.util, json, os, sys
MARK = "\x00SURFACE "
root = sys.argv[1]
sys.path.insert(0, os.path.join(root, "galaxy-brain"))
from galaxybrain import api
gbd = sorted([m, r.path] for r in api.ROUTES for m in r.methods)
bindir = os.path.join(root, "brainstem", "bin")
sys.path.insert(0, bindir)
loader = importlib.machinery.SourceFileLoader("_stemd_surface", os.path.join(bindir, "stemd"))
mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("_stemd_surface", loader))
loader.exec_module(mod)
eye = getattr(mod, "eye_routes", None)            # the eye doors' routes: visible here too
stemd = sorted([m, p] for m, p in set(mod.served_routes()) | (set(eye()) if eye else set()))
sys.stdout.write(MARK + json.dumps({"gbd": gbd, "stemd": stemd}) + "\n")
'''


# The child for events and input documents: galaxybrain's vocabulary and brainstem's grant kinds.
_EVENTS_CHILD = r'''
import importlib, json, os, sys
MARK = "\x00SURFACE "
root = sys.argv[1]
sys.path.insert(0, os.path.join(root, "galaxy-brain"))
sys.path.insert(0, os.path.join(root, "brainstem", "bin"))
from galaxybrain import events
out = {"base_keys": list(events.BASE_KEYS), "payload_keys": list(events.PAYLOAD_KEYS),
       "states": sorted(events.ALL_STATES),
       "session_prefixes": sorted({f("x").split("/")[0] + "/" for f in (
           events.job_subject, lambda x: events.session_subject("r", x), events.runner_subject,
           lambda x: events.envelope_subject(x), events.project_subject,
           lambda x: events.lane_subject("p", x), events.link_subject, events.key_subject)})}
docs = {}
for mod, attr in (("spec", "SPEC_VERSION"), ("envelope", "VERSION"), ("projectfile", "VERSION")):
    try:
        docs[mod] = getattr(importlib.import_module("galaxybrain." + mod), attr)
    except (ImportError, AttributeError):
        pass
schema = {}
try:
    import _stem_grant as G
    schema = {k: G.SCHEMA for k in G.KINDS if G.SCHEMA != 1}
except ImportError:
    pass
sys.stdout.write(MARK + json.dumps({"gb": out, "docs": docs, "schema": schema}) + "\n")
'''


def brainstem_kinds(root):
    """The kinds brainstem documents: the first column of every table row in
    brainstem/schema/events.md that starts with a backticked name."""
    import re
    try:
        with open(os.path.join(root, "brainstem", "schema", "events.md"), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return []
    return sorted(set(re.findall(r"^\| `([^`]+)`", text, re.M)))


def event_surface(root, tmp):
    got = _run_child(_EVENTS_CHILD, [root], tmp)
    if got is None:
        raise SystemExit("stability: could not read the event vocabulary")
    gb = got["gb"]
    return ({"base_keys": gb["base_keys"], "payload_keys": gb["payload_keys"],
             "session_prefixes": gb["session_prefixes"], "galaxy_brain_states": gb["states"],
             "brainstem_kinds": brainstem_kinds(root),
             "schema_not_1": dict(sorted(got["schema"].items()))},
            dict(sorted(got["docs"].items())))


def _sandbox_env(tmp):
    """A child environment that cannot reach the operator's state or tmux server."""
    env = {k: v for k, v in os.environ.items()
           if k in ("LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP")}
    pybin = os.path.dirname(os.path.abspath(sys.executable))
    env.update({
        "HOME": tmp, "USERPROFILE": tmp, "PATH": pybin, "TMUX_TMPDIR": tmp,
        "GB_STATE": os.path.join(tmp, "gb"), "FABRIC_STATE": os.path.join(tmp, "gb"),
        "GB_BUS": os.path.join(tmp, "bus.jsonl"), "FABRIC_BUS": os.path.join(tmp, "bus.jsonl"),
        "CC_COCKPIT_STATE": os.path.join(tmp, "cockpit"), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1", "TERM": "dumb",
    })
    return env


def _run_child(code, args, tmp):
    r = subprocess.run([sys.executable, "-I", "-c", code] + list(args), cwd=tmp,
                       env=_sandbox_env(tmp), stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=TIMEOUT)
    out = r.stdout.decode("utf-8", "replace")
    for line in out.splitlines():
        if line.startswith(MARK):
            return json.loads(line[len(MARK):])
    return None


def entry_points(root):
    with open(os.path.join(root, "MANIFEST.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    return {layer: sorted(spec.get("entry_points") or [])
            for layer, spec in sorted(manifest["layers"].items())}


def cli_surface(root, paths, tmp):
    out = {}
    for rel in paths:
        full = os.path.join(root, rel)
        if os.path.islink(full):
            target = os.path.relpath(os.path.realpath(full), root).replace(os.sep, "/")
            out[rel] = {"alias_of": target}
            continue
        got = None
        for probe in PROBES:
            got = _run_child(_CLI_CHILD, [full, probe], tmp)
            if got is not None:
                break
        out[rel] = got if got is not None else {"argparse": False}
    return out


def is_unstable(path):
    return any(path == u or (u.endswith("/") and path.startswith(u)) or path.startswith(u + "/")
               for u in UNSTABLE_ROUTES)


def route_surface(root, tmp):
    got = _run_child(_ROUTE_CHILD, [root], tmp)
    if got is None:
        raise SystemExit("stability: could not read the route tables")
    out = {}
    for daemon, rows in sorted(got.items()):
        recs = []
        for method, path in rows:
            rec = {"method": method, "path": path}
            if daemon == "stemd" and is_unstable(path):
                rec["unstable"] = True
            recs.append(rec)
        out[daemon] = recs
    return out


def generate(root=ROOT):
    tmp = tempfile.mkdtemp(prefix="stability-")
    try:
        eps = entry_points(root)
        flat = [p for layer in eps.values() for p in layer]
        events_, docs = event_surface(root, tmp)
        return {
            "_what": "The public surface, generated by tools/stability.py from the code "
                     "(STABILITY.md, How this is checked). Do not edit: run "
                     "`python3 tools/stability.py generate` and commit the result.",
            "schema": 1,
            "entry_points": eps,
            "cli": cli_surface(root, flat, tmp),
            "routes": route_surface(root, tmp),
            "events": events_,
            "input_documents": docs,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render(surface):
    return json.dumps(surface, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def check(root=ROOT, out=sys.stdout):
    path = os.path.join(root, SURFACE)
    try:
        with open(path, encoding="utf-8") as f:
            have = f.read()
    except FileNotFoundError:
        have = ""
    want = render(generate(root))
    if have == want:
        out.write("stability: %s matches the code\n" % SURFACE.replace(os.sep, "/"))
        return 0
    out.write("stability: %s is stale: the public surface changed. Review the diff below; if the "
              "change is intended, run `python3 tools/stability.py generate` and commit it.\n"
              % SURFACE.replace(os.sep, "/"))
    out.writelines(difflib.unified_diff(have.splitlines(True), want.splitlines(True),
                                        "committed", "generated", n=2))
    return 1


# ----------------------------------------------------- the comparison with the last release
#
# STABILITY.md, "How this is checked": compare the surface with the last tag. A removed or changed
# item needs an earlier `Deprecated` entry and a higher MINOR, an added item needs an `Added` line,
# and a PATCH with any surface change fails. `compare` is pure; `compare_with_ref` reads the old
# side from git.


def flatten(surface):
    """{item name: canonical value} for every public item. The name is what a CHANGELOG line
    would mention (a flag, a route, a state); unstable routes are not public and are left out."""
    out = {}
    for layer, eps in (surface.get("entry_points") or {}).items():
        for ep in eps:
            out["entry point %s" % ep] = ""

    def walk(prog, path, tree):
        for opt in tree.get("options", []):
            rec = {k: v for k, v in opt.items() if k != "flags"}
            out["flag %s %s" % (" ".join([prog] + path), "/".join(opt["flags"]))] = \
                json.dumps(rec, sort_keys=True)
        for pos in tree.get("positionals", []):
            rec = {k: v for k, v in pos.items() if k != "name"}
            out["argument %s %s" % (" ".join([prog] + path), pos["name"])] = \
                json.dumps(rec, sort_keys=True)
        for name, sub in sorted((tree.get("subcommands") or {}).items()):
            out["subcommand %s %s" % (" ".join([prog] + path), name)] = ""
            walk(prog, path + [name], sub)

    for ep, tree in (surface.get("cli") or {}).items():
        if "options" in tree:
            walk(os.path.basename(ep), [], tree)
    for daemon, rows in (surface.get("routes") or {}).items():
        for r in rows:
            if not r.get("unstable"):
                out["route %s %s %s" % (daemon, r["method"], r["path"])] = ""
    ev = surface.get("events") or {}
    for key in ("base_keys", "payload_keys", "session_prefixes"):
        for v in ev.get(key, []):
            out["%s %s" % (key[:-1].replace("_", " "), v)] = ""
    for v in ev.get("galaxy_brain_states", []) + ev.get("brainstem_kinds", []):
        out["event %s" % v] = ""
    for kind, n in (ev.get("schema_not_1") or {}).items():
        out["event %s schema" % kind] = str(n)
    for doc, n in (surface.get("input_documents") or {}).items():
        out["input document %s version" % doc] = str(n)
    return out


def _semver(v):
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else None


def _section(changelog, version):
    """The text of `## <version>` in a CHANGELOG, up to the next `## `."""
    m = re.search(r"^## %s\b.*?$(.*?)(?=^## |\Z)" % re.escape(version), changelog or "", re.M | re.S)
    return m.group(1) if m else ""


def _subsection(text, title):
    """Everything under `### <title>` (or a `**<title>**` lead) in a section."""
    m = re.search(r"^(?:### %s|\*\*%s\*\*).*?$(.*?)(?=^### |\Z)" % (title, title), text, re.M | re.S)
    return m.group(1) if m else ""


def _token(item):
    """The words a CHANGELOG line must contain to name an item: its last word (a flag, a path, a
    state, an entry point)."""
    return item.split()[-1] if not item.endswith((" schema", " version")) else item.split()[-2]


def _widened(item, old, new):
    """The words an Added line must contain when a flag or argument only accepts MORE than it did, else None (the change
    is breaking). Two widenings count, and nothing else about the item may differ:
      * choices were added and none was removed: each added choice is named;
      * a flag taking one value became repeatable (store -> append): the flag is named.
    Every call that worked before still works, so these are additions. The reverse of either is a change."""
    if not item.startswith(("flag ", "argument ")):
        return None
    a, b = json.loads(old), json.loads(new)
    words = []
    if "choices" in a and "choices" in b and a["choices"] != b["choices"]:
        if not set(a["choices"]) < set(b["choices"]):
            return None
        words += sorted(set(b["choices"]) - set(a["choices"]))
        a["choices"] = b["choices"]
    if item.startswith("flag ") and (a.get("action"), b.get("action")) == ("StoreAction", "AppendAction"):
        words.append(_token(item))
        a["action"] = b["action"]
    return words if words and a == b else None


def compare(old, new, old_version, new_version, old_changelog, new_changelog):
    """[problem] when `new` breaks a rule against `old`; [] when the release may ship."""
    a, b = flatten(old), flatten(new)
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    differs = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    widened = {k: w for k, w in ((k, _widened(k, a[k], b[k])) for k in differs) if w}
    changed = [k for k in differs if k not in widened]
    probs = []
    ov, nv = _semver(old_version), _semver(new_version)
    if ov is None or nv is None:
        return ["a version is not MAJOR.MINOR.PATCH: %r -> %r" % (old_version, new_version)]
    if not (added or removed or changed or widened):
        return []
    if nv[:2] == ov[:2]:
        probs.append("%s -> %s is a PATCH, and the surface changed (%d added, %d removed, %d changed)"
                     % (old_version, new_version, len(added) + len(widened), len(removed), len(changed)))
    deprecated = "\n".join(_subsection(_section(old_changelog, v), "Deprecated")
                           for v in re.findall(r"^## (\S+)", old_changelog or "", re.M))
    for item in removed + changed:
        if _token(item) not in deprecated:
            probs.append("%s: %s with no earlier Deprecated entry naming %s"
                         % (item, "removed" if item in removed else "changed", _token(item)))
    added_text = _subsection(_section(new_changelog, new_version), "Added")
    for item in added:
        if _token(item) not in added_text:
            probs.append("%s: added with no Added line naming %s under ## %s"
                         % (item, _token(item), new_version))
    for item, words in sorted(widened.items()):
        for word in words:
            if not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(word), added_text):
                probs.append("%s: accepts more than before with no Added line naming %s under ## %s"
                             % (item, word, new_version))
    return probs


def latest_tag(root):
    tags = subprocess.run(["git", "tag", "--list", "v*"], cwd=root, capture_output=True,
                          text=True).stdout.split()
    tags = [t for t in tags if _semver(t[1:])]
    return max(tags, key=lambda t: _semver(t[1:])) if tags else None


def compare_with_ref(root=ROOT, ref=None, out=sys.stdout):
    ref = ref or latest_tag(root)
    if not ref:
        out.write("stability: no release tag yet; nothing to compare against\n")
        return 0

    def at(path, rev=None):
        if rev is None:
            with open(os.path.join(root, path), encoding="utf-8") as f:
                return f.read()
        r = subprocess.run(["git", "show", "%s:%s" % (rev, path)], cwd=root, capture_output=True,
                           text=True)
        return r.stdout if r.returncode == 0 else None

    old_surface = at(SURFACE.replace(os.sep, "/"), ref)
    if old_surface is None:
        out.write("stability: %s has no %s; nothing to compare against\n" % (ref, SURFACE))
        return 0
    probs = compare(json.loads(old_surface), json.loads(at(SURFACE)), (at("VERSION", ref) or "").strip(),
                    at("VERSION").strip(), at("CHANGELOG.md", ref) or "", at("CHANGELOG.md"))
    if not probs:
        out.write("stability: the surface against %s keeps the rules\n" % ref)
        return 0
    out.write("stability: the surface against %s breaks STABILITY.md:\n" % ref)
    out.writelines("  %s\n" % p for p in probs)
    return 1


def compare_selftest():
    """The release rules, on two hand-built surfaces."""
    old = {"entry_points": {"x": ["bin/gb"]},
           "cli": {"bin/gb": {"options": [{"action": "StoreTrueAction", "flags": ["--json"],
                                           "nargs": 0, "required": False}],
                              "positionals": [], "subcommands": {}}},
           "routes": {"gbd": [{"method": "GET", "path": "/api/health"}],
                      "stemd": [{"method": "POST", "path": "/api/type", "unstable": True}]},
           "events": {"galaxy_brain_states": ["job-done"], "brainstem_kinds": ["working"],
                      "schema_not_1": {"grant-recorded": 2}},
           "input_documents": {"spec": 1}}
    cl = "# Changelog\n\n## 0.2.0\n\nfirst\n"
    assert compare(old, old, "0.2.0", "0.2.1", cl, cl) == [], "no change, a PATCH ships"
    added = json.loads(json.dumps(old))
    added["routes"]["gbd"].append({"method": "GET", "path": "/api/new"})
    p = compare(old, added, "0.2.0", "0.2.1", cl, cl)
    assert any("is a PATCH" in x for x in p) and any("/api/new" in x for x in p), p
    ok_cl = cl + "\n## 0.3.0\n\n### Added\n\n- `GET /api/new`\n"
    assert compare(old, added, "0.2.0", "0.3.0", cl, ok_cl) == [], \
        compare(old, added, "0.2.0", "0.3.0", cl, ok_cl)
    unstable = json.loads(json.dumps(old))
    unstable["routes"]["stemd"].append({"method": "POST", "path": "/api/press", "unstable": True})
    assert compare(old, unstable, "0.2.0", "0.2.1", cl, cl) == [], "unstable routes promise nothing"
    gone = json.loads(json.dumps(old))
    gone["events"]["galaxy_brain_states"] = []
    p = compare(old, gone, "0.2.0", "0.3.0", cl, cl)
    assert p and "job-done" in p[0] and "Deprecated" in p[0], p
    dep_cl = "# Changelog\n\n## 0.2.0\n\n### Deprecated\n\n- `job-done`, removed in 0.3\n"
    assert compare(old, gone, "0.2.0", "0.3.0", dep_cl, dep_cl) == [], "deprecated first, then removed"
    retyped = json.loads(json.dumps(old))
    retyped["cli"]["bin/gb"]["options"][0]["nargs"] = 1
    p = compare(old, retyped, "0.2.0", "0.3.0", cl, cl)
    assert p and "--json" in p[0] and "changed" in p[0], p
    # An item that only accepts more is an addition; one that accepts less is still a change.
    narrow = json.loads(json.dumps(old))
    narrow["cli"]["bin/gb"]["options"].append({"action": "StoreAction", "flags": ["--set"], "nargs": None,
                                               "required": False})
    narrow["cli"]["bin/gb"]["positionals"].append({"action": "StoreAction", "name": "verb", "nargs": None,
                                                   "choices": ["list", "show"]})
    wide = json.loads(json.dumps(narrow))
    wide["cli"]["bin/gb"]["options"][1]["action"] = "AppendAction"
    wide["cli"]["bin/gb"]["positionals"][0]["choices"] = ["export", "list", "show"]
    wide_cl = cl + "\n## 0.3.0\n\n### Added\n\n- `verb` gains `export`; `--set` can be repeated\n"
    assert compare(narrow, wide, "0.2.0", "0.3.0", cl, wide_cl) == [], \
        compare(narrow, wide, "0.2.0", "0.3.0", cl, wide_cl)
    p = compare(narrow, wide, "0.2.0", "0.3.0", cl, cl + "\n## 0.3.0\n\n### Added\n\n- `--settle`, exports\n")
    assert len(p) == 2 and "naming export" in p[0] and "naming --set" in p[1], p
    assert any("is a PATCH" in x for x in compare(narrow, wide, "0.2.0", "0.2.1", cl, cl)), "not in a PATCH"
    p = compare(wide, narrow, "0.2.0", "0.3.0", cl, wide_cl)
    assert len(p) == 2 and all("changed" in x and "Deprecated" in x for x in p), \
        "a removed choice, and a repeatable flag made single, stay breaking: %r" % p
    swapped = json.loads(json.dumps(wide))
    swapped["cli"]["bin/gb"]["positionals"][0]["choices"] = ["export", "list"]
    p = compare(narrow, swapped, "0.2.0", "0.3.0", cl, wide_cl)
    assert len(p) == 1 and "verb" in p[0] and "changed" in p[0], "one choice added and one removed: %r" % p
    stricter = json.loads(json.dumps(wide))
    stricter["cli"]["bin/gb"]["options"][1]["required"] = True
    p = compare(narrow, stricter, "0.2.0", "0.3.0", cl, wide_cl)
    assert len(p) == 1 and "--set" in p[0] and "changed" in p[0], "repeatable but now required: %r" % p
    bumped = json.loads(json.dumps(old))
    bumped["input_documents"]["spec"] = 2
    assert any("spec" in x for x in compare(old, bumped, "0.2.0", "0.3.0", cl, cl))


# ----------------------------------------------------------------- selftest

_FAKE_TOOL = '''#!/usr/bin/env python3
import argparse, sys
def main():
    ap = argparse.ArgumentParser(prog="tool")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("show")
    s.add_argument("what", choices=["a", "b"])
    #EXTRA
    ap.parse_args()
    open(sys.argv[0] + ".ran", "w").write("acted")   # must never run
main()
'''

_FAKE_STEMD = '''
def served_routes():
    return {("GET", "/api/health"), ("POST", "/api/type"), ("GET", "/api/pane/<x>")}#EXTRA
'''


_FAKE_EVENTS = '''
BASE_KEYS = ("ts", "session")
PAYLOAD_KEYS = ("job",)
ALL_STATES = ("job-queued", "job-done"#EXTRA)
def job_subject(x): return "job/" + x
def session_subject(r, x): return "fsession/%s/%s" % (r, x)
def runner_subject(x): return "runner/" + x
def envelope_subject(x): return "envelope/" + x
def project_subject(x): return "project/" + x
def lane_subject(p, x): return "lane/%s/%s" % (p, x)
def link_subject(x): return "link/" + x
def key_subject(x): return "key/" + x
'''


def _fake_tree(tmp, extra_flag="", extra_route="", extra_state=""):
    root = os.path.join(tmp, "repo")
    shutil.rmtree(root, ignore_errors=True)
    for d in ("docs", "galaxy-brain/galaxybrain", "brainstem/bin", "minds-eye/bin"):
        os.makedirs(os.path.join(root, d))
    with open(os.path.join(root, "MANIFEST.json"), "w") as f:
        json.dump({"layers": {"brainstem": {"entry_points": ["brainstem/bin/tool",
                                                              "brainstem/bin/tool-alias",
                                                              "brainstem/bin/tool-mixed"]},
                              "minds-eye": {"entry_points": ["minds-eye/bin/plain"]}}}, f)
    with open(os.path.join(root, "brainstem/bin/tool"), "w") as f:
        f.write(_FAKE_TOOL.replace("#EXTRA", extra_flag))
    if hasattr(os, "symlink"):
        try:
            os.symlink("tool", os.path.join(root, "brainstem/bin/tool-alias"))
        except OSError:
            shutil.copy(os.path.join(root, "brainstem/bin/tool"),
                        os.path.join(root, "brainstem/bin/tool-alias"))
    with open(os.path.join(root, "brainstem/bin/tool-mixed"), "w") as f:
        f.write(_FAKE_TOOL.replace("#EXTRA", "").replace('prog="tool"', 'prog="tool-mixed"')
                .replace("ap.parse_args()", "ap.parse_intermixed_args()")
                .replace('sub = ap.add_subparsers(dest="cmd")', 'ap.add_argument("rest", nargs="*")')
                .replace('s = sub.add_parser("show")\n', "").replace('    s.add_argument("what", choices=["a", "b"])\n', ""))
    with open(os.path.join(root, "minds-eye/bin/plain"), "w") as f:
        f.write("import sys\nif sys.argv[1:] == ['--help']:\n    print('usage: plain')\n")
    with open(os.path.join(root, "galaxy-brain/galaxybrain/__init__.py"), "w") as f:
        f.write("")
    with open(os.path.join(root, "galaxy-brain/galaxybrain/api.py"), "w") as f:
        f.write("class R:\n    def __init__(s, p): s.path, s.methods = p, ('GET',)\n"
                "ROUTES = (R('/api/health'), R('/api/bus'))\n")
    with open(os.path.join(root, "brainstem/bin/stemd"), "w") as f:
        f.write(_FAKE_STEMD.replace("#EXTRA", extra_route))
    with open(os.path.join(root, "galaxy-brain/galaxybrain/events.py"), "w") as f:
        f.write(_FAKE_EVENTS.replace("#EXTRA", extra_state))
    with open(os.path.join(root, "galaxy-brain/galaxybrain/spec.py"), "w") as f:
        f.write("SPEC_VERSION = 1\n")
    with open(os.path.join(root, "brainstem/bin/_stem_grant.py"), "w") as f:
        f.write("KINDS = ('grant-recorded',)\nSCHEMA = 2\n")
    os.makedirs(os.path.join(root, "brainstem/schema"))
    with open(os.path.join(root, "brainstem/schema/events.md"), "w") as f:
        f.write("| state | means |\n|---|---|\n| `working` | a turn started |\n| `done` | ended |\n")
    return root


def selftest():
    tmp = tempfile.mkdtemp(prefix="stability-selftest-")
    sink = open(os.devnull, "w")
    try:
        root = _fake_tree(tmp)
        s = generate(root)
        tool = s["cli"]["brainstem/bin/tool"]
        assert [o["flags"] for o in tool["options"]] == [["--json"]], tool   # --selftest hidden
        assert tool["subcommands"]["show"]["positionals"][0]["choices"] == ["a", "b"], tool
        assert not os.path.exists(os.path.join(root, "brainstem/bin/tool.ran")), \
            "the parser was read without the tool acting"
        alias = s["cli"]["brainstem/bin/tool-alias"]
        assert alias in ({"alias_of": "brainstem/bin/tool"}, tool), alias
        assert s["cli"]["minds-eye/bin/plain"] == {"argparse": False}, s["cli"]
        mixed = s["cli"]["brainstem/bin/tool-mixed"]     # read on every Python, whatever argparse's internals
        assert [o["flags"] for o in mixed.get("options", [])] == [["--json"]], mixed
        assert [(p["name"], p["nargs"]) for p in mixed["positionals"]] == [("rest", argparse.SUPPRESS)], mixed
        assert not os.path.exists(os.path.join(root, "brainstem/bin/tool-mixed.ran")), \
            "the intermixed parser was read without the tool acting"
        assert s["routes"]["gbd"] == [{"method": "GET", "path": "/api/bus"},
                                      {"method": "GET", "path": "/api/health"}], s["routes"]
        st = {r["path"]: r.get("unstable", False) for r in s["routes"]["stemd"]}
        assert st == {"/api/health": False, "/api/type": True, "/api/pane/<x>": True}, st
        assert render(generate(root)) == render(s), "generation is deterministic"
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(render(s))
        assert check(root, out=sink) == 0, "a fresh surface file passes"
        # FAULT 1: an added flag without regenerating fails.
        _fake_tree(tmp, extra_flag='s.add_argument("--since")')
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(render(s))
        assert check(root, out=sink) == 1, "an added flag must fail the gate"
        # FAULT 2: an added route without regenerating fails.
        _fake_tree(tmp, extra_route=' | {("GET", "/api/new-thing")}')
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(render(s))
        assert check(root, out=sink) == 1, "an added route must fail the gate"
        # ...and regenerating clears it.
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(render(generate(root)))
        assert check(root, out=sink) == 0
        # FAULT 2b: a route only an eye door serves (stemd.eye_routes(), not Handler) is surface
        # too, so adding one without regenerating fails (the B0-4 follow-up review ruling).
        good = render(generate(root))
        _fake_tree(tmp, extra_route='\ndef eye_routes():\n    return {("GET", "/api/eye-door-only")}')
        assert any(r["path"] == "/api/eye-door-only" for r in generate(root)["routes"]["stemd"]), \
            "an eye door's route is read beside served_routes()"
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(good)
        assert check(root, out=sink) == 1, "an added eye-door route must fail the gate"
        _fake_tree(tmp)
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(render(generate(root)))
        assert is_unstable("/api/transcript/x") and not is_unstable("/api/typewriter")
        ev = s["events"]
        assert ev["galaxy_brain_states"] == ["job-done", "job-queued"], ev
        assert ev["brainstem_kinds"] == ["done", "working"], ev
        assert ev["schema_not_1"] == {"grant-recorded": 2}, ev
        assert ev["session_prefixes"] == ["envelope/", "fsession/", "job/", "key/", "lane/", "link/",
                                          "project/", "runner/"], ev
        assert s["input_documents"] == {"spec": 1}, s["input_documents"]
        # FAULT 3: an added event state without regenerating fails.
        good = render(generate(root))
        _fake_tree(tmp, extra_state=', "job-teleported"')
        with open(os.path.join(root, SURFACE), "w", encoding="utf-8") as f:
            f.write(good)
        assert check(root, out=sink) == 1, "an added event state must fail the gate"
        compare_selftest()
    finally:
        sink.close()
        shutil.rmtree(tmp, ignore_errors=True)
    print("stability selftest ok: parser read without acting, hidden flags left out, an added "
          "flag fails, an added route fails, regenerating clears it, an added event state fails; the "
          "release rules (PATCH, Added, Deprecated, unstable routes) hold")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="stability.py", description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", choices=("generate", "check", "compare"))
    ap.add_argument("--against", metavar="REF", help="compare with REF instead of the newest v* tag")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if a.cmd == "generate":
        with open(os.path.join(ROOT, SURFACE), "w", encoding="utf-8", newline="\n") as f:
            f.write(render(generate(ROOT)))
        print("stability: wrote %s" % SURFACE.replace(os.sep, "/"))
        return 0
    if a.cmd == "check":
        return check(ROOT)
    if a.cmd == "compare":
        return compare_with_ref(ROOT, a.against)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
