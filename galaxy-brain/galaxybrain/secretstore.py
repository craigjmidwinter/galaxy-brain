"""A file secret store: `<state_home>/secrets/<name>`, one value per file (EPIC keys-access, KA-02).

Files are 0600 in a 0700 directory, owned by the unix user that uses them, and both modes are
checked on every read. Values arrive as bytes from the caller (the CLI takes them from stdin
only) and leave in exactly one way: `creds.env_for`, into the environment of the one child whose
spec named them and whose project the secret is exposed to. Nothing here prints, logs or raises
a value; every message in this module is written as if it were already on the bus.

Beside a secret may sit `<name>.expose`, which lists the projects whose jobs may receive it
(review H13). Without it the secret is not visible to any job. A secret name may therefore not
end in `.expose`. Dotfiles (the receipts log and temp files) are never secrets.

Standard library only, Python 3.8 compatible.
"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
import time

from . import creds, proc, state_home

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
MAX_BYTES = 65536

EXPOSE_SUFFIX = ".expose"
RECEIPTS_NAME = ".receipts.log"
ALL_PROJECTS = "*"

_DIR_MODE = 0o700
_FILE_MODE = 0o600
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


class SecretExists(creds.CredentialError):
    """`put` without `replace` on a name that is already stored."""


class InsecureSecret(creds.CredentialError):
    """A file or the store directory is not private, so it was not read. Names no content."""


def valid_name(name):
    return (isinstance(name, str) and NAME_RE.match(name) is not None
            and not name.endswith(EXPOSE_SUFFIX))


def _check_name(name):
    # The rejected string is not echoed: it may be a value typed where a name belongs.
    if not valid_name(name):
        raise ValueError("invalid secret name: must match ^[a-z0-9][a-z0-9._-]{0,63}$ "
                         "and not end in .expose")


def env_name(name):
    """The `needs:` name a stored secret answers to: `cartesia-api-key` -> `CARTESIA_API_KEY`."""
    return name.upper().replace("-", "_").replace(".", "_")


def _dir_path(state=None):
    base = os.path.abspath(os.path.expanduser(state)) if state else state_home()
    return os.path.join(base, "secrets")


def _check_dir(path):
    """True when the store exists and is private, False when there is none."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise
    if not stat.S_ISDIR(st.st_mode):
        raise InsecureSecret("refusing the secret store {0}: not a directory".format(path))
    if os.name != "nt" and (st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != _DIR_MODE):
        raise InsecureSecret("refusing the secret store {0}: it must be a directory owned by "
                             "this user with mode 0700".format(path))
    return True


def store_dir(state=None):
    """`<state_home>/secrets`, created 0700. An existing directory is checked, never re-moded."""
    path = _dir_path(state)
    if not _check_dir(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.mkdir(path, _DIR_MODE)
        except FileExistsError:
            pass
        else:
            os.chmod(path, _DIR_MODE)      # the umask may have narrowed it
        _check_dir(path)
    return path


def _read_private(path):
    """The bytes of a regular, owned, 0600 file, never through a symlink.

    Checked on the open descriptor, so the file that is judged is the file that is read.
    Raises `FileNotFoundError` when absent and `InsecureSecret` for anything else wrong.
    """
    refusal = InsecureSecret("refusing to read {0}: it must be a regular file owned by this "
                             "user with mode 0600".format(path))
    if os.name == "nt" and os.path.islink(path):
        raise refusal
    try:
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise refusal
        raise
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise refusal
        if os.name == "nt":
            if not creds._windows_acl_private(path):
                raise refusal
        elif st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != _FILE_MODE:
            raise refusal
        return handle.read(MAX_BYTES + 1)


def _write_private(directory, filename, data):
    """Atomically place `data` at `directory/filename`, mode 0600."""
    tmp = os.path.join(directory, ".tmp-" + os.urandom(8).hex())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, _FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as handle:
            if os.name != "nt":
                os.fchmod(handle.fileno(), _FILE_MODE)
            elif not proc.restrict_windows_acl(tmp):
                # Owner-only before any byte lands; a mode means nothing on Windows.
                raise OSError(errno.EACCES, "could not protect a secret store file")
            handle.write(data)
        os.replace(tmp, os.path.join(directory, filename))
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _unlink_if_present(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _sha8(data):
    return hashlib.sha256(data.replace(b"\r", b"").replace(b"\n", b"")).hexdigest()[:8]


def _receipt(directory, verb, name, size, sha8, now):
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    line = "{0} {1} {2} {3} {4}\n".format(when, verb, name, size, sha8)
    fd = os.open(os.path.join(directory, RECEIPTS_NAME),
                 os.O_WRONLY | os.O_APPEND | os.O_CREAT | _O_NOFOLLOW, _FILE_MODE)
    try:
        os.write(fd, line.encode("ascii"))
    finally:
        os.close(fd)


def put(name, data, replace=False, state=None, now=None):
    """Store `data` (bytes) under `name`. Returns {"name", "bytes", "sha8"}."""
    _check_name(name)
    if not isinstance(data, bytes) or not data.rstrip(b"\r\n"):
        raise ValueError("empty secret")
    if len(data) > MAX_BYTES:
        raise ValueError("secret is larger than {0} bytes".format(MAX_BYTES))
    directory = store_dir(state)
    path = os.path.join(directory, name)
    if not os.path.lexists(path):
        # A new secret is exposed to nothing, whatever a leftover sibling says.
        _unlink_if_present(path + EXPOSE_SUFFIX)
    elif not replace:
        raise SecretExists("secret {0!r} already exists".format(name))
    _write_private(directory, name, data)
    info = {"name": name, "bytes": len(data), "sha8": _sha8(data)}
    _receipt(directory, "put", name, info["bytes"], info["sha8"], now)
    return info


def read(name, state=None):
    """The stored bytes. `KeyError` when unknown, `InsecureSecret` when not private."""
    _check_name(name)
    directory = _dir_path(state)
    if not _check_dir(directory):
        raise KeyError(name)
    try:
        return _read_private(os.path.join(directory, name))
    except FileNotFoundError:
        raise KeyError(name)


def _stored_names(directory):
    return sorted(n for n in os.listdir(directory) if valid_name(n))


def names(state=None):
    """[{"name", "bytes", "sha8", "mtime"}], sorted. No values.

    A file `read` would refuse is still listed, with `sha8` None, so the operator sees it.
    """
    directory = _dir_path(state)
    if not _check_dir(directory):
        return []
    out = []
    for name in _stored_names(directory):
        path = os.path.join(directory, name)
        try:
            st = os.lstat(path)
            try:
                sha8 = _sha8(_read_private(path))
            except (InsecureSecret, PermissionError):
                sha8 = None
        except FileNotFoundError:
            continue
        out.append({"name": name, "bytes": st.st_size, "sha8": sha8, "mtime": int(st.st_mtime)})
    return out


def remove(name, state=None):
    """Unlink the secret and its `.expose`. `KeyError` when unknown."""
    _check_name(name)
    directory = _dir_path(state)
    if not _check_dir(directory):
        raise KeyError(name)
    path = os.path.join(directory, name)
    if not os.path.lexists(path):
        raise KeyError(name)
    try:
        data = _read_private(path)
        size, sha8 = len(data), _sha8(data)
    except (InsecureSecret, PermissionError):
        size, sha8 = "-", "-"
    _unlink_if_present(path + EXPOSE_SUFFIX)
    os.unlink(path)
    _receipt(directory, "rm", name, size, sha8, None)


def expose(name, projects, state=None):
    """Set who may receive `name`: project ids, `["*"]` for all, or `[]` for nobody."""
    _check_name(name)
    wanted = sorted(set(projects))
    if wanted != [ALL_PROJECTS] and not all(PROJECT_RE.match(p) for p in wanted):
        raise ValueError("invalid project id: must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    directory = _dir_path(state)
    if not _check_dir(directory) or not os.path.lexists(os.path.join(directory, name)):
        raise KeyError(name)
    if not wanted:
        _unlink_if_present(os.path.join(directory, name + EXPOSE_SUFFIX))
        return
    _write_private(directory, name + EXPOSE_SUFFIX,
                   "".join(p + "\n" for p in wanted).encode("ascii"))


def exposure(name, state=None):
    """The projects `name` is exposed to. Anything doubtful about the file reads as nobody."""
    _check_name(name)
    directory = _dir_path(state)
    if not _check_dir(directory):
        return []
    try:
        raw = _read_private(os.path.join(directory, name + EXPOSE_SUFFIX))
    except (OSError, InsecureSecret):
        return []
    lines = [s.strip() for s in raw.decode("ascii", "replace").splitlines() if s.strip()]
    if lines == [ALL_PROJECTS]:
        return lines
    return [s for s in lines if PROJECT_RE.match(s)]


def value_for(need, project, state=None):
    """The env value of the stored secret that answers `need` and is exposed to `project`.

    None when there is none. For `creds.env_for` only: it is the one door a value leaves by.
    """
    if not project:
        return None
    directory = _dir_path(state)
    if not _check_dir(directory):
        return None
    found = []
    for name in _stored_names(directory):
        if env_name(name) != need:
            continue
        allowed = exposure(name, state)
        if allowed == [ALL_PROJECTS] or project in allowed:
            found.append(name)
    if not found:
        return None
    if len(found) > 1:
        raise creds.CredentialError(
            "ambiguous credential {0!r}: stored as {1}".format(need, ", ".join(found)))
    data = read(found[0], state)
    if data.endswith(b"\n"):
        data = data[:-2] if data.endswith(b"\r\n") else data[:-1]
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        value = None                # that exception's text quotes the bytes
    if value is None or "\0" in value:
        raise creds.CredentialError(
            "stored secret {0!r} is not usable as an environment value".format(found[0]))
    return value
