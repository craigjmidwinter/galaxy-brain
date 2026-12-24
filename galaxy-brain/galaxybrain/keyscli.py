"""`gb keys request | add | in-use | revoke | retry-revokes | audit | list`: deploy keys.

Also `ruleset-plan | ruleset-check`: main protection (`rulesets`). `ruleset-check` reads the door's
`rulesets` and `actions` verbs, or two files with `--from-files`, and changes nothing.

`inventory` lists this node's keys and credentials, names only, as `KIND NAME DETAIL` rows. It needs
no door and creates nothing. It never reads a token, a per-node credential or a TLS private key; a
link key is only ever handed to `ssh-keygen -lf` (its `.pub` when there is one) for the fingerprint.

The ledger is `keyledger`; the forge is reached only through the key-admin door (KA-05), run as
`sudo -n -u gb-keyadmin /usr/local/lib/gb/gb-keyadmin-door VERB ...` (`sudo` from `/usr/bin` or
`/bin`, never PATH; the child gets only a fixed PATH and the locale). `<state>/keyadmin-door.json`
(`{"argv": [...]}`) replaces that prefix; it must be a regular file owned by this user with mode
0600 (no symlink), and every use prints a notice on stderr. The public key goes to the door on
stdin, never argv.

The door is read by exit code (6 is its rate limit) and its JSON stdout (at most 1 MiB; more is an
unreadable answer), never its stderr. Nothing
it prints reaches the bus except a key's numeric forge id, its fingerprint, and a title that
matches the closed title pattern.

An orphan (a `lane:` key on the forge that the ledger does not hold) has no ledger key id. Its
`key-orphan` line uses `o-` + 12 hex of sha256("<repo>\\n<forge_id>"), stable across audits, which
`keyledger.fold` ignores.

Exit codes: 0 done; 1 refused, failed, found an orphan or a missing key, S2 not passed or not
verified, or stopped by the rate limit; 2 bad usage, a bad door file or input file, or no door.
`inventory` exits 1 when a source could not be read (the other rows are still printed).
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time

from . import bus
from . import events
from . import keyledger
from . import labels
from . import rulesets
from . import secretstore
from . import state_home
from . import transport

DOOR_PATH = "/usr/local/lib/gb/gb-keyadmin-door"
DOOR_USER = "gb-keyadmin"
DOOR_ARGV = ("sudo", "-n", "-u", DOOR_USER, DOOR_PATH)
DOOR_FILE = "keyadmin-door.json"
NOT_INSTALLED = "key-admin door not installed (operator action KA-A1)"
_SUDO_PATHS = ("/usr/bin/sudo", "/bin/sudo")
_CHILD_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"

EXIT_RATE = 6                      # the door's
_TIMEOUT_S = 60
_STDOUT_MAX = 1024 * 1024
_PUBKEY_MAX = 4096
_SETTINGS_MAX = 4 * 1024 * 1024
_UNVERIFIED = "S2 UNVERIFIED (actions settings not read)"
# The door's title pattern (KA-05).
_TITLE = re.compile(r"lane:[A-Za-z0-9_-]{1,64}@[a-z0-9-]{1,40} "
                    r"tmpl:[a-z0-9-]{1,32} spec:[0-9a-f]{8}")


class DoorError(Exception):
    """There is no usable door; the message is fixed text, safe to print."""


class _Usage(Exception):
    pass


def _sudo():
    """`sudo` by absolute path, never through the caller's PATH; None when there is none."""
    return next((p for p in _SUDO_PATHS if os.path.isfile(p)), None)


def _child_env():
    """The whole environment of the door and of the probe, override commands included."""
    env = {"PATH": _CHILD_PATH}
    keep = ("LANG", "LC_ALL") + (("SystemRoot",) if os.name == "nt" else ())
    env.update((k, os.environ[k]) for k in keep if k in os.environ)
    return env


def _run_capped(command, stdin_bytes):
    """(returncode, stdout) of the door, never holding more than `_STDOUT_MAX` + 1 bytes of it.
    An answer over the cap is (0, b""): a door failure like any unreadable answer. Raises
    `subprocess.TimeoutExpired` or OSError."""
    deadline = time.monotonic() + _TIMEOUT_S
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=_child_env())
    got = []
    # A thread, not select(): pipes cannot be selected on Windows.
    reader = threading.Thread(target=lambda: got.append(child.stdout.read(_STDOUT_MAX + 1)),
                              daemon=True)
    try:
        reader.start()
        try:
            with child.stdin:
                child.stdin.write(stdin_bytes)          # a public key: fits the pipe buffer
        except BrokenPipeError:
            pass
        reader.join(max(0, deadline - time.monotonic()))
        if not got:
            raise subprocess.TimeoutExpired(command, _TIMEOUT_S)
        if len(got[0]) > _STDOUT_MAX:
            return 0, b""
        return child.wait(max(0, deadline - time.monotonic())), got[0]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        if reader.ident is not None:
            reader.join(1)                              # EOF follows the exit
        # Closing under a blocked reader (a grandchild holding the pipe) would hang.
        if not reader.is_alive():
            child.stdout.close()


class SubprocessDoor:
    """`door(argv_tail, stdin_bytes) -> (rc, stdout)` over the configured command."""

    def __init__(self, prefix, override=None):
        self.prefix = list(prefix)
        self.override = override              # the file the prefix came from, if any

    def check(self):
        """Raise DoorError if the door cannot be started. Runs no door verb, so it costs
        nothing of the door's rate limit."""
        if tuple(self.prefix) != DOOR_ARGV:
            if shutil.which(self.prefix[0], path=_CHILD_PATH) is None:
                raise DoorError(NOT_INSTALLED)
            return
        sudo = _sudo()
        if not os.path.isfile(DOOR_PATH) or sudo is None:
            raise DoorError(NOT_INSTALLED)
        # `sudo -l CMD` asks whether the sudoers line is there without running CMD.
        probe = [sudo, "-n", "-l", "-u", DOOR_USER, DOOR_PATH, "remove", "o/r", "1"]
        try:
            rc = subprocess.run(probe, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=_TIMEOUT_S,
                                env=_child_env()).returncode
        except (OSError, subprocess.TimeoutExpired):
            raise DoorError(NOT_INSTALLED)
        if rc != 0:
            raise DoorError(NOT_INSTALLED)

    def _command(self):
        if tuple(self.prefix) != DOOR_ARGV:
            return self.prefix
        sudo = _sudo()
        if sudo is None:
            raise DoorError(NOT_INSTALLED)
        return [sudo] + self.prefix[1:]

    def __call__(self, argv_tail, stdin_bytes):
        command = self._command() + list(argv_tail)
        try:
            returncode, stdout = _run_capped(command, stdin_bytes)
        except subprocess.TimeoutExpired:
            return 124, b""
        except OSError:
            raise DoorError(NOT_INSTALLED)
        if returncode in (126, 127):
            raise DoorError(NOT_INSTALLED)
        return returncode, stdout


def default_door():
    """The door from `<state>/keyadmin-door.json`, else the sudo command. A file that is there
    but unusable or not private (`secretstore._read_private`) is DoorError, never a silent fall
    back to the default."""
    path = os.path.join(state_home(), DOOR_FILE)
    try:
        data = secretstore._read_private(path)
    except FileNotFoundError:
        return SubprocessDoor(DOOR_ARGV)
    except secretstore.InsecureSecret:
        raise DoorError("%s refused: it must be a regular file owned by this user with mode 0600"
                        % path)
    except OSError:
        raise DoorError("%s cannot be read" % DOOR_FILE)
    try:
        argv = json.loads(data.decode("utf-8"))["argv"]
    except (ValueError, KeyError, TypeError):
        argv = None
    if not (isinstance(argv, list) and argv
            and all(isinstance(a, str) and a and "\0" not in a for a in argv)):
        raise DoorError('%s must be {"argv": [non-empty strings]}' % DOOR_FILE)
    return SubprocessDoor(argv, override=path)


def _json(stdout):
    try:
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8")
        return json.loads(stdout)
    except ValueError:
        return None


def _forge_id(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _why(rc, stdout):
    """A refusal in closed words and numbers."""
    if rc == EXIT_RATE:
        return "door rate limit, exit 6"
    body = _json(stdout)
    status = body.get("status") if isinstance(body, dict) else None
    if rc == 5 and isinstance(status, int):
        return "door exit 5, forge status %d" % status
    if rc == 0:
        return "unreadable door answer"
    return "door exit %d" % rc


def _shown(text):
    """Forge text made harmless for a terminal."""
    text = text if isinstance(text, str) else ""
    return "".join(c if " " <= c <= "~" else "?" for c in text[:120])


def _by():
    try:
        name = getpass.getuser()
    except Exception:  # noqa: BLE001 - no passwd entry and no USER
        return "operator"
    return name if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}", name) else "operator"


class _Run:
    def __init__(self, out, err, door):
        self.out, self.err, self._door = out, err, door

    def say(self, text):
        self.out.write(text + "\n")

    def warn(self, text):
        self.err.write("gb keys: %s\n" % text)

    def door(self):
        """The door, checked to be startable; call before the first ledger change."""
        if self._door is None:
            self._door = default_door()
            override = getattr(self._door, "override", None)
            if override:
                self.warn("using key-admin door override from %s" % override)
        check = getattr(self._door, "check", None)
        if check is not None:
            check()
        return self._door


def _call(door, argv_tail, stdin_bytes=b""):
    try:
        return door(argv_tail, stdin_bytes)
    except OSError:
        raise DoorError(NOT_INSTALLED)


def _request(run, args):
    record = keyledger.request(args.repo, args.node, args.lane, args.template, args.spec_sha8,
                               _by(), write=args.write)
    run.say(record["key_id"])
    run.say(record["title"])
    return 0


def _read_pubkey(path):
    try:
        with open(path, "rb") as f:
            data = f.read(_PUBKEY_MAX + 1)
    except OSError:
        return None
    if not data or len(data) > _PUBKEY_MAX or b"PRIVATE KEY" in data:
        return None
    return data


def _remove(door, repo, forge_id):
    """(removed, rc, stdout) of the door's `remove`."""
    rc, stdout = _call(door, ["remove", repo, str(forge_id)])
    body = _json(stdout)
    return rc == 0 and isinstance(body, dict) and body.get("removed") is True, rc, stdout


def _add(run, args):
    record = keyledger.read().get(args.key_id)
    if record is None or record["state"] != "requested":
        run.warn("unknown key" if record is None else
                 "%s is %s, not requested" % (args.key_id, record["state"]))
        return 1
    pubkey = _read_pubkey(args.pubkey_file)
    if pubkey is None:
        run.warn("the public key file is unreadable, empty, too large or a private key")
        return 2
    door = run.door()
    tail = ["add", record["repo"], record["title"]] + (["--write"] if record["write"] else [])
    rc, stdout = _call(door, tail, pubkey)
    body = _json(stdout)
    forge_id = _forge_id(body.get("id")) if isinstance(body, dict) else None
    if rc != 0 or forge_id is None:
        run.warn("%s not added: %s%s" % (args.key_id, _why(rc, stdout),
                                         "; run `gb keys audit`" if rc == 0 else ""))
        return 1
    try:
        keyledger.transition(args.key_id, "added", _by(), forge_id=forge_id,
                             fingerprint=body.get("fingerprint"))
    except keyledger.LedgerError as exc:
        # The forge holds a key the ledger does not: take it back.
        removed = _remove(door, record["repo"], forge_id)[0]
        run.warn("%s not recorded (%s); forge key %d %s" % (
            args.key_id, exc.code, forge_id,
            "removed again" if removed else "is still there, run `gb keys audit`"))
        return 1
    run.say("%s added forge_id=%d %s" % (args.key_id, forge_id, body["fingerprint"]))
    return 0


def _in_use(run, args):
    keyledger.transition(args.key_id, "in-use", _by())
    run.say("%s in-use" % args.key_id)
    return 0


def _revoke_one(run, door, key_id, by):
    """Revoke one live key. ("revoked" | "failed" | "rate", detail)."""
    record = keyledger.read().get(key_id)
    if record is None or record["state"] == "revoked":
        return "revoked", ""
    # A key left at revoke-pending (a run that died) goes straight to the door again.
    if record["state"] != "revoke-pending":
        record = keyledger.transition(key_id, "revoke-pending", by)
    missing = None
    try:
        removed, rc, stdout = _remove(door, record["repo"], record["forge_id"])
    except DoorError as exc:
        removed, rc, stdout, missing = False, 1, b"", exc
    try:
        keyledger.transition(key_id, "revoked" if removed else "revoke-failed", by)
    except keyledger.LedgerError:
        now = keyledger.read().get(key_id)
        if not (removed and now and now["state"] == "revoked"):
            raise
    if missing is not None:
        raise missing
    if removed:
        return "revoked", ""
    return ("rate" if rc == EXIT_RATE else "failed"), _why(rc, stdout)


def _revoke_batch(run, key_ids):
    if not key_ids:
        run.say("no keys to revoke")
        return 0
    door, by, code = run.door(), _by(), 0
    for index, key_id in enumerate(key_ids):
        try:
            result, detail = _revoke_one(run, door, key_id, by)
        except keyledger.LedgerError as exc:
            run.say("%s not recorded (%s)" % (key_id, exc.code))
            code = 1
            continue
        if result == "revoked":
            run.say("%s revoked" % key_id)
            continue
        run.say("%s revoke-failed (%s)" % (key_id, detail))
        code = 1
        if result == "rate":
            remaining = key_ids[index:]
            run.say("stopped by the door's rate limit; %d not revoked: %s"
                    % (len(remaining), " ".join(remaining)))
            run.say("run the same command again later")
            break
    return code


def _revoke(run, args):
    folded = keyledger.read()
    if args.key_id is not None:
        record = folded.get(args.key_id)
        if record is None:
            run.warn("unknown key")
            return 1
        if record["state"] == "requested":          # never reached the forge
            keyledger.transition(args.key_id, "revoked", _by())
            run.say("%s revoked" % args.key_id)
            return 0
        if record["state"] == "revoked":
            run.say("%s already revoked" % args.key_id)
            return 0
        return _revoke_batch(run, [args.key_id])
    if args.template is not None:
        selected = keyledger.by_template(folded, args.template)
    else:
        selected = keyledger.by_lane(folded, args.lane)
    chosen = keyledger.live(selected)
    pending = {k: r for k, r in selected.items() if r["state"] == "requested"}
    if chosen:
        run.door()                  # no door: exit 2 before anything changes
    if args.template is not None:
        # Printed before any door call, so the caller can hold them whatever happens next.
        for lane in sorted(set(r["lane"] for k in (chosen, pending) for r in k.values())):
            run.say("lane %s" % lane)
    # Cancelled first, so nothing left over can be `add`ed once the revoke has run.
    code, by = 0, _by()
    for key_id, record in pending.items():
        try:
            keyledger.transition(key_id, "revoked", by)
        except keyledger.LedgerError as exc:
            run.say("%s not cancelled (%s)" % (key_id, exc.code))
            code = 1
        else:
            run.say("%s cancelled (%s was only requested)" % (key_id, record["lane"]))
    if pending and not chosen:
        return code
    return _revoke_batch(run, list(chosen)) or code


def _retry(run, args):
    return _revoke_batch(run, [k for k, r in keyledger.read().items()
                               if r["state"] == "revoke-failed"])


def _orphan(repo, forge_id, title):
    """Append the `key-orphan` line; its id, or None if the bus refused it."""
    seed = ("%s\n%d" % (repo, forge_id)).encode("utf-8")
    key_id = "o-" + hashlib.sha256(seed).hexdigest()[:12]
    payload = {"key_id": key_id, "repo": repo, "forge_id": forge_id, "by": _by()}
    if _TITLE.fullmatch(title):          # anything else is free text and stays off the bus
        payload["title"] = title
    ev = events.key_event("key-orphan", key_id, payload, "key %s orphan" % key_id,
                          keyledger.SOURCE)
    return key_id if bus.append(ev) else None


def _listing(rc, stdout):
    body = _json(stdout)
    if rc != 0 or not isinstance(body, list):
        return None
    if not all(isinstance(k, dict) and _forge_id(k.get("id")) for k in body):
        return None
    return body


def _audit(run, args):
    extra = args.repo or []
    if not all(keyledger.REPO.fullmatch(r) for r in extra):
        run.warn("--repo takes owner/name")
        return 2
    door = run.door()
    repos = sorted(set(extra) | set(r["repo"] for r in keyledger.live(keyledger.read()).values()))
    code = 0
    for index, repo in enumerate(repos):
        before = keyledger.read()
        rc, stdout = _call(door, ["list", repo])
        if rc == EXIT_RATE:
            run.say("stopped by the door's rate limit; %d repo(s) not audited: %s"
                    % (len(repos) - index, " ".join(repos[index:])))
            return 1
        keys = _listing(rc, stdout)
        if keys is None:
            run.say("failed %s (%s)" % (repo, _why(rc, stdout)))
            code = 1
            continue
        # The ledger is read on both sides of the call, so a key added or revoked meanwhile is
        # not reported.
        after = keyledger.read()
        held = set(r["forge_id"] for folded in (before, after)
                   for r in keyledger.live(folded).values() if r["repo"] == repo)
        present = set(k["id"] for k in keys)
        for key in keys:
            if key["id"] in held:
                continue
            title = key.get("title") if isinstance(key.get("title"), str) else ""
            if not title.startswith("lane:"):
                run.say("foreign %s %d %s" % (repo, key["id"], _shown(title)))
                continue
            code = 1
            run.say("orphan %s %d %s" % (repo, key["id"], _shown(title)))
            if _orphan(repo, key["id"], title) is None:
                run.warn("the key-orphan line could not be appended")
        for key_id, record in before.items():
            if (record["repo"] == repo and record["state"] == "in-use"
                    and record["forge_id"] not in present
                    and after.get(key_id, {}).get("state") == "in-use"):
                code = 1
                run.say("missing %s %s %d %s" % (key_id, repo, record["forge_id"], record["lane"]))
    return code


def _list(run, args):
    records = [r for r in keyledger.read().values() if args.all or r["state"] != "revoked"]
    if args.json:
        run.say(json.dumps(records, sort_keys=True))
        return 0
    for r in records:
        run.say("%s %-14s %s %s %s" % (r["key_id"], r["state"], r["repo"], r["lane"], r["title"]))
    return 0


def _rulesets_shape(value):
    return isinstance(value, list) and all(
        isinstance(r, dict) and isinstance(r.get("name"), str) for r in value)


def _actions_shape(value):
    return (isinstance(value, dict)
            and value.get("default_workflow_permissions") in ("read", "write")
            and isinstance(value.get("can_approve_pull_request_reviews"), bool)
            and type(value.get("self_hosted_runners")) is int
            and value["self_hosted_runners"] >= 0
            and isinstance(value.get("enabled", True), bool))


def _unique(pairs):
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate key")
    return found


def _read_settings(path, shape):
    """The JSON in `path` if it parses and has the shape, else None."""
    try:
        with open(path, "rb") as f:
            data = f.read(_SETTINGS_MAX + 1)
        if len(data) > _SETTINGS_MAX:
            return None
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, RecursionError):
        return None
    return value if shape(value) else None


def _repo_ok(run, repo):
    if keyledger.REPO.fullmatch(repo):
        return True
    run.warn("REPO takes owner/name")
    return False


def _ruleset_plan(run, args):
    if not _repo_ok(run, args.repo):
        return 2
    for doc in rulesets.desired():
        name = doc["name"] + ".json"
        run.say("# %s" % name)
        run.say(json.dumps(doc, indent=2))
        run.say("gh api -X POST repos/%s/rulesets --input %s" % (args.repo, name))
    return 0


def _ruleset_check(run, args):
    if not _repo_ok(run, args.repo):
        return 2
    if args.from_files:
        found = _read_settings(args.from_files[0], _rulesets_shape)
        actions = _read_settings(args.from_files[1], _actions_shape)
        for value, what in ((found, "rulesets"), (actions, "actions")):
            if value is None:
                run.warn("the %s file is unreadable or not in the expected shape" % what)
                return 2
    else:
        door = run.door()
        rc, stdout = _call(door, ["rulesets", args.repo])
        found = _json(stdout)
        if rc != 0 or not _rulesets_shape(found):
            run.say("failed %s (%s)" % (args.repo, _why(rc, stdout)))
            return 1
        rc, stdout = _call(door, ["actions", args.repo])
        actions = _json(stdout)
        if rc != 0 or not _actions_shape(actions):
            run.warn("actions settings not read (%s)" % _why(rc, stdout))
            actions = None
    problems = rulesets.verify(found, actions)
    for problem in problems:
        run.say(problem)
    if actions is None:
        run.say(_UNVERIFIED)
        return 1
    if problems:
        return 1
    run.say("S2 PASS %s" % args.repo)
    return 0


_UNAVAILABLE = "fingerprint-unavailable"
_READ_MAX = 1024 * 1024
_TOOL_TIMEOUT_S = 10
_CERT = re.compile(r"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----")
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,63}) ([A-Za-z0-9._:\[\]-]{1,253}) "
                  r"([0-9]{1,5}) ([0-9a-fA-F]{64})")
_SHA256_FP = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")


def _text(path):
    """A regular file's text (bounded), or None when there is no such file."""
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        return f.read(_READ_MAX).decode("utf-8", "replace")


def _files(directory):
    """The plain names of the files in `directory`; [] when there is no such directory."""
    try:
        found = os.listdir(directory)
    except FileNotFoundError:
        return []
    return sorted(n for n in found
                  if not n.startswith(".") and os.path.isfile(os.path.join(directory, n)))


def _tool(argv):
    """A tool's stdout, or None when it is missing or fails. Its stderr is dropped."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=_TOOL_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def _inv_identity(state):
    key, pub = transport.key_path(), transport.pub_path()
    rotated = any(n.startswith(("key" + transport.ROTATED_SUFFIX, "pub" + transport.ROTATED_SUFFIX))
                  for n in _files(os.path.dirname(key)))
    if not (os.path.isfile(key) or os.path.isfile(pub) or rotated):
        return
    words = (_text(pub) or "").split()
    blob = transport.ssh_pub_blob(" ".join(words))
    fingerprint = _UNAVAILABLE
    if blob is not None:
        fingerprint = transport.fingerprint(blob)
    elif len(words) == 2 and words[0] == "fabric-sha256-commit":
        try:
            fingerprint = transport.fingerprint(bytes.fromhex(words[1]))
        except ValueError:
            pass
    yield "self", "%s rotated-predecessor=%s" % (fingerprint, "yes" if rotated else "no")


def _inv_legacy_token(state):
    have = [os.path.isfile(p) for p in (transport.token_path(), transport.retired_token_path())]
    switch = transport.legacy_enabled()
    if any(have) or switch:
        yield "shared-token", "token=%s retired-record=%s legacy-switch=%s" % (
            "present" if have[0] else "absent", "yes" if have[1] else "no",
            "on" if switch else "off")


def _inv_peer_creds(state):
    names = {}
    for fp, entry in labels.read_inventory().items():
        if transport.valid_fingerprint(fp):
            names[os.path.basename(transport.peer_creds_path(fp))] = entry["name"]
    for filename in _files(os.path.join(state, transport.PEER_CREDS_DIR)):
        yield names.get(filename, "unknown"), "file=%s" % filename


def _inv_peer_tokens(state):
    entries, malformed = transport.read_peer_tokens()
    for e in entries:
        yield e["name"], "role=%s via=%s" % (e["role"], e["via"])
    if malformed:
        yield "-", "malformed-lines=%d" % malformed


def _inv_tls_cert(state):
    path = os.path.join(state, "tls", "cert.pem")
    text = _text(path)
    if text is None:
        return
    found = _CERT.search(text)
    try:
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(found.group(0))).hexdigest()
    except (AttributeError, ValueError):
        yield "cert.pem", "unreadable-certificate"
        return
    # The stdlib has no certificate parser, so the date is openssl's or a marker.
    end = (_tool(["openssl", "x509", "-noout", "-enddate", "-in", path]) or "").strip()
    end = end[len("notAfter="):] if end.startswith("notAfter=") else "unavailable"
    yield "cert.pem", "sha256=%s not-after=%s" % (pin, end)


def _inv_tls_pins(state):
    bad = 0
    for line in (_text(os.path.join(state, "tls", "pins")) or "").splitlines():
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        found = _PIN.fullmatch(" ".join(fields))
        if found is None:
            bad += 1                # not echoed: it is not what this file holds
            continue
        yield found.group(1), "host=%s port=%s sha256=%s" % found.groups()[1:]
    if bad:
        yield "-", "malformed-lines=%d" % bad


def _inv_link_keys(state):
    directory = os.path.join(state, "links")
    for filename in _files(directory):
        if not filename.endswith(".key"):
            continue
        path = os.path.join(directory, filename)
        if os.path.isfile(path + ".pub"):
            path += ".pub"
        found = _SHA256_FP.search(_tool(["ssh-keygen", "-lf", path]) or "")
        yield filename[:-len(".key")], found.group(0) if found else _UNAVAILABLE


def _inv_secrets(state):
    for row in secretstore.names():
        yield row["name"], "bytes=%d sha8=%s" % (row["bytes"], row["sha8"] or "INSECURE")


def _inv_deploy_keys(state):
    for key_id, r in sorted(keyledger.live(keyledger.read()).items()):
        yield key_id, "repo=%s lane=%s state=%s" % (r["repo"], r["lane"], r["state"])


_INVENTORY = (("identity", _inv_identity), ("legacy-token", _inv_legacy_token),
              ("peer-cred", _inv_peer_creds), ("peer-token", _inv_peer_tokens),
              ("tls-cert", _inv_tls_cert), ("tls-pin", _inv_tls_pins),
              ("link-key", _inv_link_keys), ("secret", _inv_secrets),
              ("deploy-key", _inv_deploy_keys))


def _cell(text):
    """A file name or field made harmless for a terminal and a one-row line."""
    return "".join(c if " " <= c <= "~" else "?" for c in str(text)[:300])


def _inventory(run, args):
    state, rows, code = state_home(), [], 0
    for kind, source in _INVENTORY:
        try:
            for name, detail in source(state):
                rows.append({"kind": kind, "name": _cell(name), "detail": _cell(detail)})
        except (OSError, secretstore.InsecureSecret) as exc:
            # The class only: an OSError or a refusal can name a path, never more.
            run.warn("%s not read (%s)" % (kind, type(exc).__name__))
            code = 1
    if args.json:
        run.say(json.dumps(rows, sort_keys=True))
    else:
        for row in rows:
            run.say("%-12s %-24s %s" % (row["kind"], row["name"], row["detail"]))
    return code


def _parser(out):
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise _Usage("%sgb keys: %s" % (self.format_usage(), message))

        def print_help(self, file=None):
            argparse.ArgumentParser.print_help(self, file or out)

    top = Parser(prog="gb keys", description="Deploy keys: the ledger and the key-admin door.")
    sub = top.add_subparsers(dest="verb", parser_class=Parser)

    def verb(name, func, text):
        p = sub.add_parser(name, prog="gb keys " + name, help=text)
        p.set_defaults(func=func)
        return p

    p = verb("request", _request, "record a key request")
    p.add_argument("--repo", required=True)
    p.add_argument("--lane", required=True, help="project/name")
    p.add_argument("--node", required=True)
    p.add_argument("--template", required=True)
    p.add_argument("--spec-sha8", required=True)
    p.add_argument("--write", action="store_true")
    p = verb("add", _add, "put a requested key on the forge")
    p.add_argument("key_id")
    p.add_argument("--pubkey-file", required=True)
    verb("in-use", _in_use, "mark an added key in use").add_argument("key_id")
    p = verb("revoke", _revoke, "remove keys from the forge")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("key_id", nargs="?")
    which.add_argument("--lane")
    which.add_argument("--template")
    verb("retry-revokes", _retry, "revoke every revoke-failed key again")
    p = verb("audit", _audit, "compare the forge with the ledger")
    p.add_argument("--repo", action="append", help="also audit this repo; repeatable")
    p = verb("list", _list, "keys in the ledger")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="include revoked keys")
    verb("ruleset-plan", _ruleset_plan,
         "print the rulesets a repo needs; applies nothing").add_argument("repo")
    p = verb("ruleset-check", _ruleset_check, "verify a repo's rulesets and Actions settings")
    p.add_argument("repo")
    p.add_argument("--from-files", nargs=2, metavar=("RULESETS.json", "ACTIONS.json"),
                   help="read a list of full ruleset details and the actions settings "
                        "(fields in galaxybrain/rulesets.py) instead of calling the door")
    p = verb("inventory", _inventory, "this node's keys and credentials, names only")
    p.add_argument("--json", action="store_true")
    return top


def main(argv=None, out=None, err=None, door=None):
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    parser = _parser(out)
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
        if not args.verb:
            raise _Usage(parser.format_usage().rstrip("\n"))
    except _Usage as exc:
        err.write("%s\n" % exc)
        return 2
    except SystemExit as exc:           # --help
        return exc.code
    run = _Run(out, err, door)
    try:
        return args.func(run, args)
    except DoorError as exc:
        run.warn(str(exc))
        return 2
    except keyledger.LedgerError as exc:
        run.warn("refused by the ledger: %s" % exc.code)
        return 1
    except OSError as exc:
        run.warn("the ledger could not be read: errno %s" % exc.errno)
        return 1
