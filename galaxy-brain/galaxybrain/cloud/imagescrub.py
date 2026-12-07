"""Scrub a build machine of everything that must not be baked into a shared machine image, and CHECK that nothing remains (slice 1, part d).

An image made from a machine that has been used carries that machine's identity: its SSH host keys (every clone would impersonate it), its `authorized_keys`, its
`machine-id`, shell histories, an agent's login, the state directories of Galaxy Brain and Brainstem (a node identity and tokens), `/tmp` and package caches. This module
removes them from a ROOT directory, and `check` independently looks for each. The image build refuses to create an image unless `check` finds nothing; there is NO image
when it fails.

Both work on a root path so a test can plant every leftover in a scratch directory. On the real build machine the root is `/`, and then three things hold:
the module refuses `/` unless the marker file `/etc/gb-image-build` exists (the build's user-data creates it, so running this by hand on a workstation destroys nothing),
it never follows a symlink out of the root, and it imports no subprocess (the one command the real build also runs, `cloud-init clean --logs`, is in the build script).

    python3 imagescrub.py scrub ROOT      remove the leftovers, print what was removed
    python3 imagescrub.py check ROOT      print what remains; exit 1 if anything does, 0 if the root is clean
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import shutil
import sys

MARKER = "etc/gb-image-build"

# What must go, relative to the root. A pattern ending in "/*" means the CONTENTS of that directory (the directory stays).
SYSTEM_FILES = ("etc/ssh/ssh_host_*", "var/log/cloud-init*", "var/log/wtmp*", "var/log/btmp*", "var/log/lastlog", "var/log/auth.log*", "var/log/syslog*",
                "var/log/dpkg.log*", "var/lib/systemd/random-seed")
SYSTEM_TREES = ("var/lib/cloud/instances/*", "var/lib/cloud/instance", "var/lib/cloud/data/*", "var/lib/cloud/sem/*",
                "var/log/journal/*", "var/log/apt/*", "tmp/*", "var/tmp/*", "var/cache/apt/archives/*", "var/lib/apt/lists/*", "var/cache/apt/pkgcache.bin", "var/cache/apt/srcpkgcache.bin")
MACHINE_IDS = ("etc/machine-id", "var/lib/dbus/machine-id")          # truncated (kept, empty): systemd makes a new one at first boot
# Under every home (root's and each /home/<user>), relative to it:
HOME_FILES = (".ssh/authorized_keys", ".ssh/authorized_keys2", ".ssh/id_*", ".bash_history", ".zsh_history", ".python_history", ".lesshst", ".viminfo",
              ".psql_history", ".node_repl_history", ".sh_history", ".claude.json", ".claude.json.*", ".credentials*", ".netrc", ".git-credentials")
HOME_TREES = (".claude", ".claude-*", ".aws", ".fabric", ".cockpit", ".config/gh", ".config/claude*", ".gnupg")


class RefusedRoot(Exception):
    pass


def homes(root):
    out = [os.path.join(root, "root")]
    base = os.path.join(root, "home")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        names = []
    out += [os.path.join(base, n) for n in names if not os.path.islink(os.path.join(base, n))]
    return [h for h in out if os.path.isdir(h) and not os.path.islink(h)]


def _expand(base, pattern):
    """Entries under `base` matching a glob whose wildcard is only in its last component (no recursion, no following symlinks)."""
    head, _, last = pattern.rpartition("/")
    parent = os.path.join(base, head) if head else base
    if os.path.islink(parent) or not os.path.isdir(parent):
        return []
    try:
        names = os.listdir(parent)
    except OSError:
        return []
    return sorted(os.path.join(parent, n) for n in names if fnmatch.fnmatchcase(n, last))


def _targets(root):
    """(kind, path) for every leftover present: kind is 'file' (a file or symlink), 'tree' (a directory, or anything) or 'id' (a machine-id that is not empty)."""
    found = []
    for pat in SYSTEM_FILES:
        found += [("file", p) for p in _expand(root, pat)]
    for pat in SYSTEM_TREES:
        found += [("tree", p) for p in _expand(root, pat)]
    for rel in MACHINE_IDS:
        p = os.path.join(root, rel)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if os.path.islink(p) or st.st_size > 0:
            found.append(("id", p))
    for home in homes(root):
        for pat in HOME_FILES:
            found += [("file", p) for p in _expand(home, pat)]
        for pat in HOME_TREES:
            found += [("tree", p) for p in _expand(home, pat)]
    return found


def _rel(root, path):
    return os.path.relpath(path, root)


def _guard(root):
    if not os.path.isdir(root) or os.path.islink(root):
        raise RefusedRoot("%s is not a plain directory" % root)
    if os.path.realpath(root) == os.sep and not os.path.isfile(os.path.join(root, MARKER)):
        raise RefusedRoot("refusing to touch / unless /%s exists (the image build creates it): this would destroy a working machine's keys and state" % MARKER)


def check(root):
    """The leftovers, as paths relative to `root` (empty when the root is clean). Read-only."""
    _guard(root)
    return [_rel(root, p) for _, p in _targets(root)]


def scrub(root):
    """Remove every leftover from `root`; returns the relative paths removed. A symlink is unlinked, never followed."""
    _guard(root)
    removed = []
    for kind, p in _targets(root):
        if kind == "id":
            os.unlink(p) if os.path.islink(p) else None
            open(p, "w").close()                       # empty, not absent: the file stays and systemd fills it at first boot
        elif os.path.islink(p) or not os.path.isdir(p):
            os.unlink(p)
        else:
            shutil.rmtree(p)
        removed.append(_rel(root, p))
    return removed


def main(argv=None):
    ap = argparse.ArgumentParser(prog="imagescrub", description=__doc__.split("\n")[0])
    ap.add_argument("verb", choices=("scrub", "check"))
    ap.add_argument("root")
    args = ap.parse_args(argv)
    try:
        if args.verb == "scrub":
            for rel in scrub(args.root):
                print("removed", rel)
            return 0
        left = check(args.root)
    except RefusedRoot as exc:
        print("imagescrub: %s" % exc, file=sys.stderr)
        return 2
    for rel in left:
        print("LEFTOVER", rel)
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
