#!/usr/bin/env python3
"""tools/vendor_eyedevices.py: brainstem's vendored copy of galaxybrain.eyedevices, kept from drifting.

    python3 tools/vendor_eyedevices.py --check      exit 1 when the copy is not what --write would write
    python3 tools/vendor_eyedevices.py --write      regenerate the copy from upstream
    python3 tools/vendor_eyedevices.py --selftest   the rules below fire; the copy's state_home() agrees
                                                    with galaxybrain.state_home under several environments

WHY THE COPY EXISTS. stemd refuses an eye answer key or an eye-act write unless the eye device store says
the device may (_stem_operator.device_state_fn, _stem_eyedevices.Watch). The store's reader is
galaxybrain.eyedevices, and on a host that runs a standalone brainstem the galaxybrain package is not
importable, so every device-labelled key failed closed. The security review chose to vendor the reader
(keeping the device check) over trusting the key alone. brainstem/bin/_stem_vendor_eyedevices.py is that
copy, and _stem_eyedevices.gb_devices() uses it only when the real module does not import.

WHAT THE COPY IS, exactly: a fixed comment header naming the upstream git blob and the sha256 of the
body, a marker line, then the upstream file byte for byte with its one top-level `from . import
state_home` line replaced by SUBSTITUTE (a local state_home() restating galaxybrain.state_home). Nothing
else is changed: the writers stay in the copy (brainstem never calls them; stem-keys --selftest asserts
it), and so do the two lazy, Windows-only relative imports (KNOWN_LAZY), which cannot resolve outside
the package and so make the copy's read raise there: the store fails closed on Windows standalone.

WHAT IS REFUSED. --write and --check refuse (exit 2) an upstream that does not hold the import line
exactly once, or that gains any other relative import or galaxybrain import, top-level or lazy: such a
change cannot be vendored by this one substitution and needs a person to look at it.

Standard library only. Runs in the monorepo, where both files are present; the standalone brainstem
carries only the copy, and its stem-keys --selftest checks the body hash recorded in the header.
"""
import argparse
import hashlib
import importlib.util
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
UPSTREAM = os.path.join("galaxy-brain", "galaxybrain", "eyedevices.py")
TARGET = os.path.join("brainstem", "bin", "_stem_vendor_eyedevices.py")

IMPORT_LINE = "from . import state_home\n"
SUBSTITUTE = (
    "\n"
    "def state_home():\n"
    "    # VENDORED: this function replaces `from . import state_home`, the copy's one change. It is\n"
    "    # galaxybrain.state_home restated: GB_STATE, else FABRIC_STATE, else ~/.fabric; ~ expanded and\n"
    "    # the path made absolute. An empty variable counts as unset, as there.\n"
    "    return os.path.abspath(os.path.expanduser(\n"
    "        os.environ.get(\"GB_STATE\") or os.environ.get(\"FABRIC_STATE\") or \"~/.fabric\"))\n"
    "\n"
)
#: The relative imports upstream makes lazily, inside functions, on Windows only. Kept verbatim.
KNOWN_LAZY = ("        from . import winacl\n", "            from . import proc\n")
MARKER = "# ---- vendored body below this line ----\n"
HEADER = (
    "# VENDORED COPY, DO NOT EDIT: galaxy-brain/galaxybrain/eyedevices.py at git blob {blob}.\n"
    "# It lets stemd's eye device check (the eye-act check and the device watch) run where the galaxybrain\n"
    "# package is not importable: a standalone brainstem install. Below the marker line it is the upstream\n"
    "# file byte for byte, except that its one `from . import state_home` line is replaced by a local\n"
    "# state_home() that resolves the state home exactly as galaxybrain.state_home does. brainstem only\n"
    "# READS the store through it (_stem_eyedevices.gb_devices); the writers stay in the copy only so that\n"
    "# it stays byte-identical, and stem-keys --selftest asserts brainstem never calls them.\n"
    "# Regenerate in the monorepo with `python3 tools/vendor_eyedevices.py --write`; `--check` fails on\n"
    "# drift, and stem-keys --selftest checks body-sha256 (and upstream-blob, where the upstream file is).\n"
    "# upstream-blob: {blob}\n"
    "# body-sha256: {sha}\n"
)
_RELATIVE = re.compile(r"^\s*(?:from\s+\.|from\s+galaxybrain\b|import\s+galaxybrain\b)")


class Refused(Exception):
    """The upstream file cannot be vendored by the one substitution."""


def git_blob(data):
    """The git blob id of `data` (bytes), as `git hash-object` prints it."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def render(upstream):
    """The vendored file's bytes for the upstream file's bytes. Raises Refused."""
    text = upstream.decode("utf-8")
    lines = text.splitlines(True)
    hits = [i for i, ln in enumerate(lines) if ln == IMPORT_LINE]
    if len(hits) != 1:
        raise Refused("upstream holds %r %d times, not once" % (IMPORT_LINE.strip(), len(hits)))
    for i, ln in enumerate(lines):
        if i != hits[0] and ln not in KNOWN_LAZY and _RELATIVE.match(ln):
            raise Refused("upstream line %d is a package import the copy cannot resolve: %r" % (i + 1, ln.strip()))
    lines[hits[0]] = SUBSTITUTE
    body = "".join(lines).encode("utf-8")
    head = HEADER.format(blob=git_blob(upstream), sha=hashlib.sha256(body).hexdigest())
    return head.encode("utf-8") + MARKER.encode("utf-8") + body


def _read(path):
    """A file's bytes as git stores them here: a CRLF checkout (Windows autocrlf) read back as LF."""
    with open(path, "rb") as f:
        return f.read().replace(b"\r\n", b"\n")


def check(upstream_path, target_path):
    """[] when the copy is exactly what --write would write, else the problems. Raises Refused."""
    want = render(_read(upstream_path))
    try:
        have = _read(target_path)
    except OSError as e:
        return ["%s: cannot be read (%s)" % (target_path, e.__class__.__name__)]
    if have == want:
        return []
    out = ["%s differs from what --write makes of %s" % (target_path, upstream_path)]
    hl, wl = have.decode("utf-8", "replace").splitlines(), want.decode("utf-8", "replace").splitlines()
    for n, (a, b) in enumerate(zip(hl, wl)):
        if a != b:
            out.append("  first difference at line %d" % (n + 1))
            break
    else:
        out.append("  line count %d, want %d" % (len(hl), len(wl)))
    return out


def write(upstream_path, target_path):
    data = render(_read(upstream_path))
    tmp = target_path + ".tmp-vendor"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, target_path)


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def parity(vendored, gb_state_home):
    """[(env, vendored, upstream)] where the copy's state_home() and galaxybrain.state_home disagree,
    over every environment below; HOME/USERPROFILE and both state variables restored after."""
    keys = ("GB_STATE", "FABRIC_STATE", "HOME", "USERPROFILE")
    saved = dict((k, os.environ.get(k)) for k in keys)
    scratch = tempfile.mkdtemp(prefix="vendor-eyedev-")
    cwd = os.getcwd()
    a, b = os.path.join(scratch, "a"), os.path.join(scratch, "b")
    cases = [
        {},
        {"GB_STATE": a},
        {"FABRIC_STATE": b},
        {"GB_STATE": a, "FABRIC_STATE": b},
        {"GB_STATE": "", "FABRIC_STATE": b},
        {"GB_STATE": "", "FABRIC_STATE": ""},
        {"GB_STATE": "rel/state"},
        {"FABRIC_STATE": "rel/../other"},
        {"GB_STATE": "~/gbx"},
        {"FABRIC_STATE": "~/fbx", "HOME": scratch, "USERPROFILE": scratch},
        {"HOME": scratch, "USERPROFILE": scratch},
        {"GB_STATE": a + os.sep + os.sep + "x" + os.sep},
    ]
    bad = []
    try:
        os.chdir(scratch)
        for env in cases:
            for k in ("GB_STATE", "FABRIC_STATE"):
                os.environ.pop(k, None)
            for k in ("HOME", "USERPROFILE"):
                if saved[k] is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = saved[k]
            os.environ.update(env)
            v, u = vendored.state_home(), gb_state_home()
            if v != u:
                bad.append((env, v, u))
    finally:
        os.chdir(cwd)
        for k, val in saved.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        shutil.rmtree(scratch, ignore_errors=True)
    return bad, len(cases)


def selftest():
    n = [0]

    def ok(cond, what):
        n[0] += 1
        if not cond:
            raise AssertionError(what)

    up_path, tgt_path = os.path.join(ROOT, UPSTREAM), os.path.join(ROOT, TARGET)
    upstream = _read(up_path)
    tmp = tempfile.mkdtemp(prefix="vendor-eyedev-st-")
    try:
        # 1. render: the one substitution, the header's two hashes, the marker
        out = render(upstream)
        head, _, body = out.partition(MARKER.encode())
        ok(body == upstream.replace(IMPORT_LINE.encode(), SUBSTITUTE.encode(), 1), "the body is upstream + one change")
        ok(("upstream-blob: %s" % git_blob(upstream)).encode() in head, "the blob is recorded")
        ok(("body-sha256: %s" % hashlib.sha256(body).hexdigest()).encode() in head, "the body hash is recorded")
        ok(git_blob(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a", "git_blob is git's")
        # 2. refusals
        for what, mutated in (
                ("no import line", upstream.replace(IMPORT_LINE.encode(), b"", 1)),
                ("two import lines", upstream + IMPORT_LINE.encode()),
                ("a new top-level relative import", upstream + b"from . import bus\n"),
                ("a new lazy relative import", upstream + b"def f():\n    from .labels import x\n"),
                ("a galaxybrain import", upstream + b"import galaxybrain.bus\n")):
            try:
                render(mutated)
                ok(False, "refused: " + what)
            except Refused:
                ok(True, what)
        # 3. --check: clean, then an edited copy, then a moved upstream, then an absent copy
        u, t = os.path.join(tmp, "up.py"), os.path.join(tmp, "copy.py")
        with open(u, "wb") as f:
            f.write(upstream)
        write(u, t)
        ok(check(u, t) == [], "a fresh copy checks clean")
        with open(t, "ab") as f:
            f.write(b"# an edit\n")
        ok(check(u, t) != [], "an edited copy is drift")
        write(u, t)
        with open(u, "ab") as f:
            f.write(b"X = 1\n")
        ok(check(u, t) != [], "an upstream change is drift")
        os.unlink(t)
        ok(check(u, t) != [], "an absent copy is drift")
        # 4. the real copy in this tree is current
        ok(check(up_path, tgt_path) == [], "the tree's copy is current: run --write")
        # 5. state_home parity: the copy's against galaxybrain's, under each environment
        sys.path.insert(0, os.path.join(ROOT, "galaxy-brain"))
        try:
            import galaxybrain
            from galaxybrain import eyedevices as real
        finally:
            sys.path.pop(0)
        vendored = _load(tgt_path, "_vendor_eyedevices_under_test")
        ok(real.state_home is galaxybrain.state_home, "upstream uses the package's state_home")
        bad, cases = parity(vendored, galaxybrain.state_home)
        ok(bad == [], "state_home parity: %r" % (bad,))
        # 6. the copy is the module, but for state_home: same public names, same constants
        names = lambda m: sorted(k for k in vars(m) if not k.startswith("__"))
        ok(names(vendored) == names(real), "the same names")
        for k in ("DEVICES_FILE", "TOMBSTONES_FILE", "LAST_SEEN_FILE", "SCOPES", "MAX_BYTES", "LIFETIME_S"):
            ok(getattr(vendored, k) == getattr(real, k), k)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("vendor_eyedevices selftest ok: %d checks, state_home parity over %d environments" % (n[0], cases))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true")
    g.add_argument("--write", action="store_true")
    g.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    up, tgt = os.path.join(ROOT, UPSTREAM), os.path.join(ROOT, TARGET)
    try:
        if a.write:
            write(up, tgt)
            print("wrote %s from %s" % (TARGET, UPSTREAM))
            return 0
        problems = check(up, tgt)
    except Refused as e:
        print("vendor_eyedevices: REFUSED: %s" % e, file=sys.stderr)
        return 2
    if problems:
        print("\n".join(problems + ["run: python3 tools/vendor_eyedevices.py --write"]), file=sys.stderr)
        return 1
    print("vendor_eyedevices: %s is current with %s" % (TARGET, UPSTREAM))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
