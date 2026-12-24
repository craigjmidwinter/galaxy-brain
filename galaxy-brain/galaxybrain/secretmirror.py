"""Mirror the secret store to an operator-configured sink, as ciphertext only (EPIC keys-access, KA-11).

Off unless `<state_home>/secret-mirror.json` exists (0600, owned by this user):

    {"adapter": "exec", "recipient": "age1...", "command": [argv],
     "list_command": [argv] or null, "exclude": [globs]}

For each secret the sink does not already list, the value goes to `age -a -r <recipient>` on
stdin and the armored ciphertext goes to `command + [name]` on stdin. The value is never in
argv, an environment variable or any output. One direction: nothing is read back or deleted.

Children get a short allowlist of environment variables, their stderr is discarded (it could
contain anything) and the sink's stdout is discarded with it. Only an exit status is reported.

Standard library only, Python 3.8 compatible.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess

from . import creds, secretstore, state_home

CONFIG_NAME = "secret-mirror.json"
RECIPIENT_RE = re.compile(r"^age1[0-9a-z]{58}\Z")
ARMOR_HEADER = b"-----BEGIN AGE ENCRYPTED FILE-----"
AGE_TIMEOUT_S = 60
SINK_TIMEOUT_S = 120

_KEYS = frozenset(("adapter", "recipient", "command", "list_command", "exclude"))
# What an `ssh` or cloud-CLI sink needs to find itself. Nothing that carries a gb credential.
_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR",
             "SSH_AUTH_SOCK", "SYSTEMROOT", "PATHEXT", "USERPROFILE")


class NotConfigured(Exception):
    """There is no config file."""


class BadConfig(Exception):
    """The config file is unusable. The message quotes nothing from it."""


class SinkListError(Exception):
    """`list_command` failed. The message is a closed code: an exit status, `timeout` or `exec`."""


def config_path():
    return os.path.join(state_home(), CONFIG_NAME)


def _is_argv(value):
    return (isinstance(value, list) and len(value) > 0
            and all(isinstance(a, str) and "\0" not in a for a in value) and value[0] != "")


def load_config():
    """The validated config. `NotConfigured` when absent, `BadConfig` for anything else wrong."""
    try:
        raw = secretstore._read_private(config_path())
    except (FileNotFoundError, NotADirectoryError):
        raise NotConfigured()
    except secretstore.InsecureSecret as exc:
        raise BadConfig(str(exc))
    except OSError as exc:
        raise BadConfig("cannot read {0}: errno {1}".format(CONFIG_NAME, exc.errno))
    try:
        config = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise BadConfig("{0} is not valid JSON".format(CONFIG_NAME))
    if not isinstance(config, dict):
        raise BadConfig("{0} must be a JSON object".format(CONFIG_NAME))
    if set(config) - _KEYS:
        # A misspelt `exclude` would otherwise send what it was meant to hold back.
        raise BadConfig("unknown key in {0} (known: {1})".format(
            CONFIG_NAME, ", ".join(sorted(_KEYS))))
    if config.get("adapter") != "exec":
        raise BadConfig('adapter must be "exec"')
    recipient = config.get("recipient")
    if not isinstance(recipient, str) or not RECIPIENT_RE.match(recipient):
        raise BadConfig("recipient must match ^age1[0-9a-z]{58}$")
    if not _is_argv(config.get("command")):
        raise BadConfig("command must be a non-empty list of strings")
    list_command = config.get("list_command")
    if list_command is not None and not _is_argv(list_command):
        raise BadConfig("list_command must be null or a non-empty list of strings")
    exclude = config.get("exclude", [])
    if not isinstance(exclude, list) or not all(isinstance(g, str) for g in exclude):
        raise BadConfig("exclude must be a list of globs")
    return {"recipient": recipient, "command": config["command"],
            "list_command": list_command, "exclude": exclude}


def plan(store_rows, sink_names, exclude):
    """What a mirror run would do with each stored secret. Pure.

    An excluded name is `excluded` even when the sink already has it.
    """
    have = set(sink_names)
    out = []
    for row in store_rows:
        name = row["name"]
        if any(fnmatch.fnmatchcase(name, glob) for glob in exclude):
            action = "excluded"
        elif name in have:
            action = "exists"
        else:
            action = "drop"
        out.append({"name": name, "bytes": row["bytes"], "sha8": row["sha8"], "action": action})
    return out


def child_env():
    return {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}


def find_age():
    """The `age` binary on PATH, or None."""
    return shutil.which("age")


def _child(argv, timeout, data=None, capture=False):
    """(code, stdout). `code` is None for success, else an exit status, `timeout` or `exec`."""
    kwargs = {"stdout": subprocess.PIPE if capture else subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "env": child_env(), "timeout": timeout}
    if data is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = data
    try:
        done = subprocess.run(argv, **kwargs)
    except subprocess.TimeoutExpired:
        return "timeout", b""
    except (OSError, ValueError):
        return "exec", b""
    if done.returncode != 0:
        return done.returncode, b""
    return None, done.stdout or b""


def sink_names(config):
    """The names the sink says it holds; none when there is no `list_command`.

    A failed listing is an error, never an empty sink: that would re-send everything.
    """
    if config["list_command"] is None:
        return []
    code, out = _child(config["list_command"], SINK_TIMEOUT_S, capture=True)
    if code is not None:
        raise SinkListError(str(code))
    return [s.strip() for s in out.decode("utf-8", "replace").splitlines() if s.strip()]


def drop(name, config, age):
    """Encrypt one secret and hand the ciphertext to the sink: `dropped` or `failed:<code>`."""
    try:
        value = secretstore.read(name)
    except (KeyError, OSError, creds.CredentialError):
        return "failed:unreadable"
    if len(value) > secretstore.MAX_BYTES:
        return "failed:too-large"          # `read` stops one byte past the cap
    code, sealed = _child([age, "-a", "-r", config["recipient"]], AGE_TIMEOUT_S,
                          data=value, capture=True)
    if code is not None:
        return "failed:{0}".format(code)
    if not sealed.startswith(ARMOR_HEADER):
        return "failed:not-armored"
    code, _ = _child(config["command"] + [name], SINK_TIMEOUT_S, data=sealed)
    if code is not None:
        return "failed:{0}".format(code)
    return "dropped"
