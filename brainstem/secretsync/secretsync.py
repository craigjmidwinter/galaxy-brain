#!/usr/bin/env python3
"""secretsync — the vault VM's one-shot syncer: fabric ciphertext -> the wallet.

Runs on the ISOLATED VAULT VM, from a 60-second systemd timer, never on fabric.
Python 3 standard library only. It PULLS: it asks fabric (over a restricted SSH
key whose forced command is fleet-secret-fetch) which secrets exist, fetches
the age ciphertext of the ones that differ, decrypts in memory with the VM's own
identity, and upserts each into the Bitwarden free-org collection through the
`bw` CLI. It then tells fabric what it did (a second restricted key whose forced
command is fleet-secret-report). Fabric never holds the identity or the wallet
login; the VM never accepts a connection from fabric.

THE RULES THIS FILE EXISTS TO KEEP
  * An IDLE RUN TOUCHES NO `bw` AT ALL — no unlock, no API call, no quota.
  * The plaintext exists only in this process's memory and on the stdin of the
    `bw` children: never a file, never argv, never an environment variable.
  * `bw` is reached through ONE wrapper, `bw()`, with an allowlist, and it raises
    BEFORE spawning if any argument is or begins with delete / --permanent /
    restore / move / share / import / export / logout. There is no delete path
    to reach. (The only permanent delete is an interactive command the operator types.)
  * Errors are CLASSES (locked|auth|network|bw-error|decrypt|fetch), never the
    message of `bw`, `age` or an exception — those can echo their input.
  * sync.log lines are {ts, name, version, result, error_class?} and nothing else.

Credentials arrive as systemd credentials in $CREDENTIALS_DIRECTORY:
age-identity, bw-master-password, bw-client-id, bw-client-secret, ssh-fetch-key,
ssh-report-key. Config: FABRIC_HOST, BW_ORG_ID, BW_COLLECTION_ID (+ optional
FABRIC_USER, BW_WEB_URL, SECRETSYNC_STATE). State: /var/lib/secretsync
(state.json, sync.log), writable by the `secretsync` user only.

  secretsync.py            one run (what the timer invokes; exits 0 on success)
  secretsync.py --setup    one-time `bw config server` + `bw login --apikey`
  secretsync.py --selftest
"""
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time

NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,119}$")
CLASSES = ("locked", "auth", "network", "bw-error", "decrypt", "fetch")
VERIFY_EVERY = 7 * 24 * 3600
HEARTBEAT_EVERY = 300
RETRY_FAILED_AFTER = 600
TAG = "fleet-secret"
RETIRED_PREFIX = "[RETIRED] "

# ----- the bw wrapper (security-critical) ------------------------------------

ALLOWED = ((("unlock",), ("lock",), ("sync",), ("status",), ("encode",),
            ("list", "items"), ("get", "item"), ("get", "template"),
            ("create", "item"), ("edit", "item")))
SETUP_ONLY = (("config", "server"), ("login",))
FORBIDDEN = ("delete", "--permanent", "restore", "move", "share", "import", "export", "logout")


class BwRefused(Exception):
    """The wrapper refused BEFORE spawning anything. Carries no argument text."""


class Failed(Exception):
    """A step failed; `.cls` is the only thing that is ever recorded."""

    def __init__(self, cls):
        Exception.__init__(self, cls)
        self.cls = cls


def bw_check(args, setup=False):
    """Raise BwRefused unless `args` is an allowlisted command with no
    forbidden word anywhere. Pure, so the test can hammer it."""
    args = [str(a) for a in args]
    # EXACT match on every word (so a --search of "delete" is refused), but a
    # PREFIX match only where a bw subcommand can be: the first two words, plus
    # any flag spelled --permanent*. A prefix test on every value refused
    # legitimate names such as SHARE_TOKEN or EXPORTER_DSN (a functional bug,
    # not a safety one: it failed closed).
    # THE VALUE OF `list items --search` IS DATA. A secret may legitimately be
    # named DELETE or SHARE, and its name is that search value; the word is not
    # a command. So the exact-word test skips ONE word: the one directly after
    # `--search` in a `list items`, and only when it does not itself look like a
    # flag (a reviewer's F2: a data flag may not be another flag's value, and no other
    # command gets the exemption). The `--permanent*` prefix still applies to it.
    for i, a in enumerate(args):
        low = a.lower()
        data = (i > 1 and tuple(args[:2]) == ("list", "items") and args[i - 1] == "--search"
                and not a.startswith("-") and args.count("--search") == 1)
        if low.startswith("--permanent") if (i > 1) else any(low.startswith(f) for f in FORBIDDEN):
            raise BwRefused("forbidden word")
        if not data and low in FORBIDDEN:
            raise BwRefused("forbidden word")
    allowed = ALLOWED + (SETUP_ONLY if setup else ())
    if not any(tuple(args[:len(p)]) == p for p in allowed):
        raise BwRefused("not allowlisted")


def bw(*args, input=None, env_extra=None, setup=False, timeout=120):
    """Run the bw CLI. Returns stdout bytes. Raises BwRefused (never spawned) or
    Failed('bw-error'). stdout/stderr of bw are NEVER logged or re-raised."""
    bw_check(args, setup)
    env = dict(os.environ)
    env.update(env_extra or {})
    env["BITWARDENCLI_APPDATA_DIR"] = os.path.join(state_dir(), "bw-data")
    env["BW_NOINTERACTION"] = "true"
    try:
        p = subprocess.run([os.environ.get("SECRETSYNC_BW", "bw")] + [str(a) for a in args],
                           input=input, env=env, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise Failed("bw-error")
    if p.returncode != 0:
        raise Failed("bw-error")
    return p.stdout


# ----- config, state, log ----------------------------------------------------


def state_dir():
    return os.environ.get("SECRETSYNC_STATE") or "/var/lib/secretsync"


def cred(name):
    return os.path.join(os.environ.get("CREDENTIALS_DIRECTORY") or "", name)


def now():
    return time.time()


def utc(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t or now()))


def log(name, version, result, error_class=None):
    line = {"ts": utc(), "name": name, "version": version, "result": result}
    if error_class:
        line["error_class"] = error_class
    try:
        fd = os.open(os.path.join(state_dir(), "sync.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        try:
            os.write(fd, (json.dumps(line) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass


def load_state():
    try:
        with open(os.path.join(state_dir(), "state.json"), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and isinstance(st.get("items"), dict):
            return st
    except (OSError, ValueError):
        pass
    return {"items": {}}


def save_state(st):
    path = os.path.join(state_dir(), "state.json")
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(st, f, sort_keys=True, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ----- fabric (ssh) ----------------------------------------------------------


def ssh(keyname, remote, input=None):
    """Run one forced command on fabric. Returns stdout bytes or raises
    Failed('network'). The remote command is only ever `manifest`, `get NAME N`
    or empty (report); the server side refuses everything else regardless."""
    host = os.environ.get("FABRIC_HOST") or ""
    user = os.environ.get("FABRIC_USER") or "fleet-secret-sync"
    cmd = [os.environ.get("SECRETSYNC_SSH", "ssh"), "-i", cred(keyname), "-o", "BatchMode=yes",
           "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "UserKnownHostsFile=" + os.path.join(state_dir(), "known_hosts"),
           "-o", "ConnectTimeout=15", "-o", "ClearAllForwardings=yes",
           "%s@%s" % (user, host)]
    if remote:
        cmd.append(remote)
    try:
        p = subprocess.run(cmd, input=input, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        raise Failed("network")
    if p.returncode != 0:
        raise Failed("network")
    return p.stdout


def get_manifest():
    try:
        doc = json.loads(ssh("ssh-fetch-key", "manifest").decode("utf-8"))
    except Failed:
        raise
    except (ValueError, UnicodeError):
        raise Failed("fetch")
    if not isinstance(doc, dict):
        raise Failed("fetch")
    out = {}
    for n, v in doc.items():
        if (NAME_RE.match(n) and isinstance(v, dict) and isinstance(v.get("version"), int)
                and not isinstance(v.get("version"), bool) and v["version"] >= 1):
            out[n] = {"version": v["version"], "retired": bool(v.get("retired"))}
    return out


FORBIDDEN_KEYS = frozenset(("value", "secret", "password", "passwd", "passphrase", "token",
                            "plaintext", "ciphertext", "private_key", "identity",
                            "master_password", "api_key", "apikey", "secret_key",
                            "client_secret", "bearer", "credential"))


def _has_value_key(doc):
    if isinstance(doc, dict):
        return any(str(k).lower().replace("-", "_") in FORBIDDEN_KEYS or _has_value_key(v)
                   for k, v in doc.items())
    if isinstance(doc, list):
        return any(_has_value_key(v) for v in doc)
    return False


def meta_ok(m, name):
    """The secret-meta rules this syncer relies on (a deliberately small copy:
    the VM has no checkout of brainstem). The test compares it to the real one."""
    if not isinstance(m, dict) or m.get("name") != name or _has_value_key(m):
        return False
    for k, n in (("purpose", 300), ("service", 120), ("scope", 200), ("owner", 80), ("registered_by", 80)):
        if not isinstance(m.get(k), str) or len(m[k]) > n:
            return False
    for k in ("version", "value_len"):
        if not isinstance(m.get(k), int) or isinstance(m.get(k), bool) or m[k] < (1 if k == "version" else 0):
            return False
    return all(isinstance(m.get(k), str) for k in ("created", "updated"))


def fetch_version(name, n):
    """(meta, ciphertext) for one version, read in memory from fabric's tar.
    Raises Failed('fetch') on anything off: wrong members, wrong version."""
    raw = ssh("ssh-fetch-key", "get %s %d" % (name, n))
    try:
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            members = {m.name: m for m in t.getmembers()}
            age_name = "v%04d.age" % n
            if set(members) != {"meta.json", age_name} or not all(m.isfile() and m.size <= 1 << 16
                                                                 for m in members.values()):
                raise Failed("fetch")
            meta = json.loads(t.extractfile("meta.json").read().decode("utf-8"))
            cipher = t.extractfile(age_name).read()
    except Failed:
        raise
    except Exception:
        raise Failed("fetch")
    if not meta_ok(meta, name) or meta["version"] != n or not cipher:
        raise Failed("fetch")
    return meta, cipher


def decrypt(cipher):
    try:
        p = subprocess.run([os.environ.get("SECRETSYNC_AGE", "age"), "-d", "-i", cred("age-identity")],
                           input=cipher, capture_output=True, timeout=60)
        if p.returncode != 0:
            raise Failed("decrypt")
        return p.stdout.decode("utf-8")
    except Failed:
        raise
    except Exception:
        raise Failed("decrypt")


# ----- the wallet ------------------------------------------------------------


def check_account(st):
    """THE ACCOUNT MUST BE THE EXPECTED ONE. A bw logged in as someone else
    would otherwise be unlocked and written to. Unset config fails closed.
    Used by every run's unlock AND by --setup right after the login."""
    if st.get("status") == "unauthenticated":
        raise Failed("auth")
    expected = (os.environ.get("BW_EXPECTED_EMAIL") or "").strip().lower()
    got = str(st.get("userEmail") or "").strip().lower()
    if not expected or got != expected:
        raise Failed("auth")


class Wallet:
    """One unlocked bw session. The session key lives in this object and in the
    environment of bw children only; `lock()` drops it."""

    def __init__(self):
        self.session = None
        self.org = os.environ.get("BW_ORG_ID") or ""
        self.col = os.environ.get("BW_COLLECTION_ID") or ""
        self.web = (os.environ.get("BW_WEB_URL") or "https://vault.bitwarden.com").rstrip("/")

    def _env(self):
        return {"BW_SESSION": self.session} if self.session else {}

    def unlock(self):
        try:
            st = json.loads(bw("status").decode("utf-8"))
        except (Failed, ValueError):
            raise Failed("bw-error")
        check_account(st)
        try:
            out = bw("unlock", "--passwordfile", cred("bw-master-password"), "--raw")
        except Failed:
            raise Failed("locked")
        self.session = out.decode("utf-8").strip()
        if not self.session:
            raise Failed("locked")
        bw("sync", env_extra=self._env())

    def lock(self):
        try:
            bw("lock", env_extra=self._env())
        except (Failed, BwRefused):
            pass
        self.session = None

    def list_tagged(self, search=None):
        args = ["list", "items", "--organizationid", self.org]
        if search:
            args += ["--search", search]
        try:
            items = json.loads(bw(*args, env_extra=self._env()).decode("utf-8"))
        except ValueError:
            raise Failed("bw-error")
        out = []
        for it in items if isinstance(items, list) else []:
            tag = [f.get("value") for f in (it.get("fields") or []) if f.get("name") == TAG]
            if tag:
                out.append((tag[0], it))
        return out

    def find(self, name):
        """The item whose `fleet-secret` field equals NAME EXACTLY — never the
        search ranking's first hit. More than one is ambiguous, so it fails."""
        hits = [it for tag, it in self.list_tagged(name) if tag == name]
        if len(hits) > 1:
            raise Failed("bw-error")
        return hits[0] if hits else None

    def ref(self, item_id):
        return "%s/#/vault?itemId=%s&organizationId=%s" % (self.web, item_id, self.org)

    def put(self, existing, item):
        """Create or edit through stdin: `bw encode` then `bw create/edit item`.
        The item JSON (value inside) is never on a command line."""
        enc = bw("encode", input=json.dumps(item).encode("utf-8"), env_extra=self._env())
        if existing:
            out = bw("edit", "item", existing["id"], input=enc, env_extra=self._env())
        else:
            out = bw("create", "item", input=enc, env_extra=self._env())
        try:
            return json.loads(out.decode("utf-8"))["id"]
        except (ValueError, KeyError, TypeError):
            raise Failed("bw-error")


def notes_for(meta):
    return "purpose: %s\nservice: %s\nscope: %s\nversion: %d\nregistered_by: %s" % (
        meta["purpose"], meta["service"], meta["scope"], meta["version"], meta["registered_by"])


def build_item(w, name, meta, value, retired=False):
    return {"organizationId": w.org, "collectionIds": [w.col], "folderId": None, "type": 1,
            "name": (RETIRED_PREFIX if retired else "") + name, "notes": notes_for(meta),
            "favorite": False, "reprompt": 0,
            "fields": [{"name": TAG, "value": name, "type": 0}],
            "login": {"username": name, "password": value, "totp": None, "uris": []}}


# ----- the run ---------------------------------------------------------------


def differing(manifest, items):
    out = []
    for n, m in sorted(manifest.items()):
        it = items.get(n) or {}
        if m["retired"]:
            if it.get("status") != "retired":
                out.append(n)
        elif it.get("synced_version") != m["version"] or it.get("status") != "synced":
            out.append(n)
    return out


def retry_ok(it, t):
    return not (it.get("status") == "failed" and t - it.get("failed_at", 0) < RETRY_FAILED_AFTER)


def sync_one(w, name, m, st, t):
    items = st["items"]
    if m["retired"]:
        existing = w.find(name)
        if existing is None:                       # never reached the wallet: nothing to retitle
            items[name] = {"synced_version": items.get(name, {}).get("synced_version"),
                           "status": "retired", "wallet_ref": None, "synced_at": utc(t)}
            return
        if not existing["name"].startswith(RETIRED_PREFIX):
            existing["name"] = RETIRED_PREFIX + existing["name"]      # the ONLY change to a retired item
            w.put(existing, existing)
        items[name] = {"synced_version": items.get(name, {}).get("synced_version"),
                       "status": "retired", "wallet_ref": w.ref(existing["id"]), "synced_at": utc(t)}
        return
    meta, cipher = fetch_version(name, m["version"])
    value = decrypt(cipher)
    existing = w.find(name)
    item_id = w.put(existing, build_item(w, name, meta, value))
    del value
    items[name] = {"synced_version": m["version"], "status": "synced",
                   "wallet_ref": w.ref(item_id), "synced_at": utc(t)}


def verify(w, manifest, st, t):
    """Weekly drift check: names, versions-in-notes and retired titles against
    state.json. Passwords are never read."""
    seen = {}
    for tag, it in w.list_tagged():
        m = re.search(r"^version: (\d+)$", it.get("notes") or "", re.M)
        seen[tag] = (int(m.group(1)) if m else None, str(it.get("name", "")).startswith(RETIRED_PREFIX))
    for n, rec in st["items"].items():
        if rec.get("status") == "synced":
            want = (rec.get("synced_version"), False)
        elif rec.get("status") == "retired" and n in seen:
            want = (seen[n][0], True)
        else:
            continue
        if seen.get(n) != want:
            rec.update({"status": "failed", "error_class": "bw-error", "failed_at": t})
            log(n, rec.get("synced_version"), "drift", "bw-error")
    st["last_verify"] = t


def build_report(st, syncer_status, error_class=None):
    syncer = {"last_run": st.get("last_run"), "status": syncer_status}
    if error_class:
        syncer["error_class"] = error_class
    items = {}
    for n, r in sorted(st["items"].items()):
        it = {"status": r.get("status", "pending"), "synced_version": r.get("synced_version")}
        for k in ("wallet_ref", "synced_at", "error_class"):
            if r.get(k):
                it[k] = r[k]
        items[n] = it
    return {"syncer": syncer, "items": items}


def run():
    os.makedirs(os.path.join(state_dir(), "bw-data"), exist_ok=True)
    lockfd = os.open(os.path.join(state_dir(), ".lock"), os.O_RDWR | os.O_CREAT, 0o640)
    try:
        fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0                                     # another run holds it
    t = now()
    st = load_state()
    syncer_status, err = "ok", None
    reported = False
    try:
        try:
            manifest = get_manifest()
        except Failed as e:
            log("-", None, "manifest-failed", e.cls)
            return 0                                 # cannot even ask; nothing to report TO
        todo = [n for n in differing(manifest, st["items"]) if retry_ok(st["items"].get(n, {}), t)]
        lv = st.get("last_verify")        # unset until the first sync, so run 2 is idle
        verify_due = lv is not None and t - lv >= VERIFY_EVERY and bool(st["items"])
        if todo or verify_due:
            w = Wallet()
            try:
                w.unlock()
            except Exception as e:
                cls = e.cls if isinstance(e, Failed) else "bw-error"
                syncer_status = "locked" if cls == "locked" else "error"
                err = cls
                log("-", None, "unlock-failed", cls)
                todo, verify_due = [], False
            try:
                for n in todo:
                    m = manifest[n]
                    try:
                        sync_one(w, n, m, st, t)
                        log(n, m["version"], "retired" if m["retired"] else "synced")
                    except Exception as e:
                        # ANY failure of one item (a malformed bw reply included)
                        # marks THAT item failed and the run goes on: an escape
                        # here would skip the report and the heartbeat, and
                        # fabric's sync-state would silently stop updating.
                        cls = e.cls if isinstance(e, Failed) else "bw-error"
                        prev = st["items"].get(n, {})
                        st["items"][n] = {"synced_version": prev.get("synced_version"),
                                          "status": "failed", "error_class": cls, "failed_at": t,
                                          "wallet_ref": prev.get("wallet_ref"),
                                          "synced_at": prev.get("synced_at")}
                        syncer_status, err = "error", cls
                        log(n, m["version"], "failed", cls)
                    save_state(st)                   # per item, after success or failure
                if verify_due:
                    try:
                        verify(w, manifest, st, t)
                    except Exception as e:
                        log("-", None, "verify-failed", e.cls if isinstance(e, Failed) else "bw-error")
                        st["last_verify"] = t       # a verify that raises must not re-run (and re-unlock) every minute
                    save_state(st)
            finally:
                if w.session:
                    w.lock()
            st.setdefault("last_verify", t)
            st["last_run"] = utc(t)
            st["last_status"] = [syncer_status, err]
            save_state(st)
            ssh("ssh-report-key", None, json.dumps(build_report(st, syncer_status, err)).encode())
            st["last_report"] = t
            save_state(st)
            reported = True
        if not reported and t - st.get("last_report", 0) >= HEARTBEAT_EVERY:
            st["last_run"] = utc(t)
            ls = st.get("last_status") or ["ok", None]
            ssh("ssh-report-key", None, json.dumps(build_report(st, ls[0], ls[1])).encode())
            st["last_report"] = t
            save_state(st)
    except Failed as e:
        log("-", None, "report-failed", e.cls)
    finally:
        os.close(lockfd)
    return 0


def setup():
    """One-time: point bw at the server and log in with the API key. Both are
    the only commands outside the run-time allowlist, reachable only here."""
    os.makedirs(os.path.join(state_dir(), "bw-data"), exist_ok=True)
    if os.environ.get("BW_SERVER"):
        bw("config", "server", os.environ["BW_SERVER"], setup=True)
    try:
        cid = open(cred("bw-client-id")).read().strip()
        csec = open(cred("bw-client-secret")).read().strip()
        bw("login", "--apikey", setup=True, env_extra={"BW_CLIENTID": cid, "BW_CLIENTSECRET": csec})
        # The same guard as every run, applied to the login just made: a key for
        # the WRONG account is found now, not at the first sync.
        check_account(json.loads(bw("status").decode("utf-8")))
    except (OSError, ValueError, Failed):
        print("secretsync: setup failed", file=sys.stderr)
        return 1
    print("secretsync: logged in")
    return 0


def main(argv):
    if argv == ["--selftest"]:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import secretsync_selftest
        return secretsync_selftest.run()
    if argv == ["--setup"]:
        return setup()
    if argv:
        print("usage: secretsync.py [--setup]", file=sys.stderr)
        return 2
    try:
        return run()
    except Exception:
        log("-", None, "crash")                      # the class of event, never its text
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
