"""`gb secret drift`: find credential-shaped files that nothing accounts for (EPIC keys-access, KA-03).

A names-only scan of this node: parity with `fleet-cred-drift`. A file's content is read for one
purpose, to hash it with the store's `sha8` rule, and is never returned, printed or raised.

What is and is not looked at:

- Only `<home>/<root>` for the given roots, with files at most `max_depth` levels below a root
  (`<root>/a/b/file` is depth 3).
- Symlinks are never followed: not a root, not a directory, not a file.
- A file larger than `max_bytes` is skipped. It is not opened and gives no row.
- A matching file that cannot be read keeps its row, with `sha8` None, so it is `drift` unless a
  known glob covers it. A directory that cannot be listed is reported through `errors`; the scan
  goes on.

In a known glob `*`, `?` and `[...]` never cross a `/`.

Standard library only, Python 3.8 compatible.
"""
from __future__ import annotations

import errno
import fnmatch
import glob
import os
import re
import stat

from . import secretstore, state_home

DEFAULT_ROOTS = (".config", ".ssh", ".fabric", ".cockpit", ".claude", ".aws")
NAME_GLOBS = ("*token*", "*.env", "*.key", "id_*", "*_ed25519", "*credential*", "*secret*",
              "deploy*", "*.pem")
EXCLUDE_GLOBS = ("*.pub", "*.pub.pem", "known_hosts*", "*.sha256", "*.lock", "*.log")
PRUNE_DIRS = frozenset(("node_modules", ".git", "projects", "plugins", "cache", "Cache",
                        "file-history", "telemetry", "shell-snapshots"))
#: gb's own key material, relative to the state home.
BUILTIN_KNOWN = ("peer/key", "token", "peer-creds/*", "tls/key.pem", "links/*.key", "secrets/*",
                 "peer-tokens", "peer-tokens.revoked", "token.retired",      # transport.py
                 "secret-known")          # not key material, but its own name matches `*secret*`
KNOWN_NAME = "secret-known"
_KNOWN_MAX_BYTES = 1 << 20

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


class ScanError(Exception):
    """The scan could not be done. The message names paths only, never content."""


def credential_shaped(name):
    return (any(fnmatch.fnmatchcase(name, g) for g in NAME_GLOBS)
            and not any(fnmatch.fnmatchcase(name, g) for g in EXCLUDE_GLOBS))


def _hash(path, max_bytes):
    """(size, sha8) of a regular file; sha8 None if unreadable. None if it is not to be listed."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ELOOP):    # gone, or became a symlink
            return None
        return st.st_size, None
    if len(data) > max_bytes:
        return None
    return len(data), secretstore._sha8(data)


def scan(home, roots=DEFAULT_ROOTS, max_depth=3, max_bytes=70000, errors=None):
    """[{"path", "bytes", "sha8"}] of the credential-shaped files under `home`, sorted by path.

    Paths that could not be examined are appended to `errors` when a list is given; without one
    the first of them raises `ScanError`, so an incomplete scan is never mistaken for a clean one.
    """
    home = os.path.abspath(os.path.expanduser(home))
    if not os.path.isdir(home):
        raise ScanError("the home directory is not a directory")
    failed = [] if errors is None else errors
    rows = {}
    stack = []

    def is_real_dir(path):
        try:
            return stat.S_ISDIR(os.lstat(path).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            failed.append(path)
            return False

    for root in roots:
        path = os.path.normpath(os.path.join(home, root))
        if is_real_dir(path):
            stack.append((path, 1))
    while stack:
        directory, depth = stack.pop()
        try:
            entries = os.listdir(directory)
        except FileNotFoundError:
            continue
        except OSError:
            failed.append(directory)
            continue
        for name in entries:
            path = os.path.join(directory, name)
            try:
                mode = os.lstat(path).st_mode
            except FileNotFoundError:
                continue
            except OSError:
                failed.append(path)
                continue
            if stat.S_ISDIR(mode):
                if depth < max_depth and name not in PRUNE_DIRS:
                    stack.append((path, depth + 1))
            elif stat.S_ISREG(mode) and credential_shaped(name):
                found = _hash(path, max_bytes)
                if found is not None:
                    rows[path] = {"path": path, "bytes": found[0], "sha8": found[1]}
    if errors is None and failed:
        raise ScanError("cannot examine {0}".format(failed[0]))
    return [rows[p] for p in sorted(rows)]


def _state_dir(state):
    return os.path.abspath(os.path.expanduser(state)) if state else state_home()


def known_globs(home, state=None):
    """The built-in key material globs plus the lines of `<state>/secret-known`.

    A line is `<glob>  # reason`. A glob that starts with `~/`, or is relative, is under `home`.
    """
    state = _state_dir(state)
    out = []
    for base in sorted({state, os.path.realpath(state)}):
        out.extend(os.path.join(glob.escape(base), g) for g in BUILTIN_KNOWN)
    path = os.path.join(state, KNOWN_NAME)
    try:
        fd = os.open(path, os.O_RDONLY | _O_NONBLOCK | _O_BINARY)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ScanError("{0} is not a regular file".format(path))
            raw = handle.read(_KNOWN_MAX_BYTES + 1)
    except FileNotFoundError:
        return out
    except OSError as exc:
        raise ScanError("cannot read {0}: errno {1}".format(path, exc.errno))
    if len(raw) > _KNOWN_MAX_BYTES:
        raise ScanError("{0} is too large".format(path))
    home = os.path.abspath(os.path.expanduser(home))
    for line in raw.decode("utf-8", "surrogateescape").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pattern = re.split(r"\s+#", line, maxsplit=1)[0]
        if pattern.startswith("~/"):
            pattern = pattern[2:]
        if not os.path.isabs(pattern):
            pattern = os.path.join(glob.escape(home), pattern)
        out.append(pattern)
    return out


def _matches(path, pattern):
    parts, wanted = path.split(os.sep), os.path.normpath(pattern).split(os.sep)
    return len(parts) == len(wanted) and all(map(fnmatch.fnmatchcase, parts, wanted))


def classify(rows, store_rows, known):
    """Copies of `rows`, each with "status": `ok-store`, `ok-known` or `drift`."""
    stored = {r["sha8"] for r in store_rows if r["sha8"]}
    out = []
    for row in rows:
        paths = (row["path"], os.path.realpath(row["path"]))
        if row["sha8"] in stored:
            status = "ok-store"
        elif any(_matches(p, g) for p in paths for g in known):
            status = "ok-known"
        else:
            status = "drift"
        out.append(dict(row, status=status))
    return out


def drift(home, state=None, errors=None):
    """The classified rows for `home` against this state home's store and known list."""
    known = known_globs(home, state)
    return classify(scan(home, errors=errors), secretstore.names(state), known)
