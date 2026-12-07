"""secretsync's selftest — a fake `bw`, a fake `ssh`, REAL age, and the real forced-command scripts.

Kept out of secretsync.py so the file that ships to the vault VM stays small.
The end-to-end half needs the rest of this checkout (bin/stem-secret and
deploy/secrets/) and `age`; without either it runs the wrapper tests only and
says so. The fake wallet IS allowed to hold the dummy values — it plays the
wallet; every OTHER place is scanned for them.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.join(HERE, "..")
V1, V2, V3 = "dummy-ONE-4f1c9a-never-leak", "dummy-TWO-77be02-never-leak", "dummy-THREE-5d93c1-never-leak"

FAKE_BW = r'''#!/usr/bin/env python3
import base64, json, os, sys, uuid
db_path, log_path = os.environ["FAKE_DB"], os.environ["FAKE_CALLS"]
db = json.load(open(db_path))
args = sys.argv[1:]
watch = [v for k, v in os.environ.items() if k.startswith("FAKE_WATCH")]
blob = json.dumps(args) + json.dumps({k: v for k, v in os.environ.items() if not k.startswith("FAKE_WATCH")})
rec = {"argv": args, "leak": any(w in blob for w in watch), "session": os.environ.get("BW_SESSION")}
open(log_path, "a").write(json.dumps(rec) + "\n")
def out(x): sys.stdout.write(json.dumps(x))
def save(): json.dump(db, open(db_path, "w"))
def need_session():
    if os.environ.get("BW_SESSION") != "SESSIONKEY": sys.exit(1)
c = args[:2]
if args[0] == "status": out({"status": db.get("auth", "locked"), "userEmail": db.get("userEmail", "fleet-sync@example.test")})
elif args[0] == "unlock":
    if db.get("userEmail", "fleet-sync@example.test") != "fleet-sync@example.test": sys.exit(77)
    if db.get("badpass") or db.get("auth") == "unauthenticated": sys.exit(1)
    open(args[args.index("--passwordfile") + 1]).read(); sys.stdout.write("SESSIONKEY")
elif args[0] in ("sync", "lock"): pass
elif args[0] == "login":
    if db.get("badlogin"): sys.exit(1)
    db["auth"] = "locked"; save()
elif args[0] == "encode": sys.stdout.write(base64.b64encode(sys.stdin.buffer.read()).decode())
elif c == ["list", "items"]:
    need_session()
    s = args[args.index("--search") + 1] if "--search" in args else ""
    if db.get("malformed"): sys.stdout.write(json.dumps(["oops"])); sys.exit(0)
    out([i for i in db["items"] if s.lower() in i["name"].lower()])
elif c == ["create", "item"]:
    need_session(); it = json.loads(base64.b64decode(sys.stdin.read())); it["id"] = str(uuid.uuid4()); db["items"].append(it); save(); out(it)
elif c == ["edit", "item"]:
    need_session(); it = json.loads(base64.b64decode(sys.stdin.read())); it["id"] = args[2]
    db["items"] = [it if i["id"] == args[2] else i for i in db["items"]]; save(); out(it)
else: sys.exit(99)
'''

FAKE_SSH = r'''#!/usr/bin/env python3
import os, subprocess, sys
a = sys.argv[1:]
key = os.path.basename(a[a.index("-i") + 1])
dest = [x for x in a if "@" in x][0]
rest = a[a.index(dest) + 1:]
open(os.environ["FAKE_SSH_CALLS"], "a").write(key + " " + " ".join(rest) + "\n")
script = {"ssh-fetch-key": "fleet-secret-fetch", "ssh-report-key": "fleet-secret-report"}[key]
env = {"PATH": os.environ["PATH"], "FLEET_SECRETS_DIR": os.environ["FAKE_FABRIC_STORE"],
       "STEM_BIN": os.environ["FAKE_STEM_BIN"]}
if rest: env["SSH_ORIGINAL_COMMAND"] = " ".join(rest)
sys.exit(subprocess.run([sys.executable, "-I", os.path.join(os.environ["FAKE_DEPLOY"], script)], env=env).returncode)
'''


def run():
    sys.path.insert(0, HERE)
    import secretsync as SY
    tmp = tempfile.mkdtemp(prefix="secretsync-selftest-")
    try:
        wrapper_tests(SY, tmp)
        have = (shutil.which("age") and shutil.which("age-keygen")
                and os.path.isfile(os.path.join(ROOT, "bin", "stem-secret"))
                and os.path.isdir(os.path.join(ROOT, "deploy", "secrets")))
        if not have:
            print("selftest ok (wrapper only: age or the rest of the checkout is absent)")
            return 0
        e2e(SY, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest ok")
    return 0


def wrapper_tests(SY, tmp):
    # THE ALLOWLIST: every permitted shape passes, everything else raises first.
    for ok in (("unlock", "--passwordfile", "/x"), ("lock",), ("sync",), ("status",), ("encode",),
               ("list", "items", "--organizationid", "o"), ("get", "item", "i"), ("get", "template", "item"),
               ("create", "item"), ("edit", "item", "i")):
        SY.bw_check(ok)
    # (4) values that merely BEGIN with a forbidden word are fine; the words themselves are not
    for fine in ("SHARE_TOKEN", "MOVE_X", "IMPORT_KEY", "EXPORTER_DSN", "DELETE_ME_NOT", "RESTORE_POINT", "LOGOUT_URL"):
        SY.bw_check(("list", "items", "--organizationid", "o", "--search", fine))
        SY.bw_check(("edit", "item", fine.lower()))
    # a secret NAMED after a forbidden word is data after --search, not a command
    for name in ("DELETE", "SHARE", "MOVE", "IMPORT", "EXPORT", "LOGOUT", "RESTORE", "delete"):
        SY.bw_check(("list", "items", "--organizationid", "o", "--search", name))
    for bad in (("list", "items", "delete"), ("list", "items", "--search", "x", "delete"),
                ("list", "items", "--search", "--permanent"), ("list", "items", "--search", "--permanently"),
                ("list", "items", "--search"  , "x", "--permanent"),
                ("list", "items", "--permanent"), ("list", "items", "--permanently"),
                ("share", "x"), ("deleteitem", "x"), ("delete", "--search", "x"),
                # A reviewer's F1: only `--search` exempts; any other flag before a forbidden word is refused
                ("list", "items", "--pretty", "delete"), ("edit", "item", "--quiet", "share"),
                ("list", "items", "--organizationid", "delete"), ("list", "items", "--collectionid", "share"),
                ("unlock", "--passwordfile", "delete"),
                # A reviewer's F2: a data flag is not another flag's value, and `--search` exempts only in `list items`
                ("list", "items", "--search", "--search", "delete"),
                ("list", "items", "--search", "--organizationid", "share"),
                ("edit", "item", "--search", "delete"), ("get", "item", "--search", "share")):
        try:
            SY.bw_check(bad)
            raise AssertionError("allowed: %r" % (bad,))
        except SY.BwRefused:
            pass
    for bad in (("delete", "item", "i"), ("delete",), ("get", "item", "--permanent"), ("edit", "item", "--permanently"),
                ("restore", "item", "i"), ("move", "i", "f"), ("share", "i", "o"), ("import", "bitwardenjson", "f"),
                ("export",), ("logout",), ("Delete", "item"),
                ("login", "--apikey"), ("config", "server", "https://x"), ("serve",), ("generate",), (), ("get", "password", "i"),
                ("get", "item", "--permanently"), ("list", "items", "x", "--permanent")):
        try:
            SY.bw_check(bad)
        except SY.BwRefused:
            continue
        raise AssertionError("allowed: %r" % (bad,))
    SY.bw_check(("login", "--apikey"), setup=True)                 # setup-only commands, only with setup=True
    SY.bw_check(("config", "server", "https://x"), setup=True)
    try:
        SY.bw_check(("delete", "item", "i"), setup=True)
        raise AssertionError("setup unlocked delete")
    except SY.BwRefused:
        pass
    # ...and the refusal happens BEFORE anything is spawned.
    marker = os.path.join(tmp, "spawned")
    fake = os.path.join(tmp, "spy-bw")
    open(fake, "w").write("#!/bin/sh\ntouch %s\n" % marker)
    os.chmod(fake, 0o755)
    os.environ["SECRETSYNC_BW"], os.environ["SECRETSYNC_STATE"] = fake, tmp
    try:
        SY.bw("delete", "item", "x")
        raise AssertionError("delete reached bw()")
    except SY.BwRefused:
        pass
    assert not os.path.exists(marker), "bw was spawned for a refused command"
    SY.bw("status")
    assert os.path.exists(marker)
    # the meta rules this file relies on agree with the real ones
    sys.path.insert(0, os.path.join(ROOT, "bin"))
    try:
        import _stem_secret as S
    except ImportError:
        return
    good = {"name": "A_B", "purpose": "p", "service": "s", "scope": "w", "owner": "o", "registered_by": "r",
            "created": "2026-10-19T10:00:00Z", "updated": "2026-10-19T10:00:00Z", "version": 1, "value_len": 3}
    for doc in (good, dict(good, version=0), dict(good, value="x"), dict(good, nested={"Password": 1}),
                dict(good, purpose="x" * 301), dict(good, name="OTHER"), dict(good, used_by=["a"]),
                dict(good, value_len=True)):
        assert SY.meta_ok(doc, doc["name"]) == (not S.check_meta(doc)), doc


def e2e(SY, tmp):
    stem_secret = os.path.join(ROOT, "bin", "stem-secret")
    deploy = os.path.abspath(os.path.join(ROOT, "deploy", "secrets"))
    store, state, creds, cockpit = (os.path.join(tmp, d) for d in ("store", "vmstate", "creds", "cockpit"))
    for d in (os.path.join(store, "entries"), os.path.join(store, "sync"), state, creds, cockpit):
        os.makedirs(d)
    os.symlink("sync/sync-state.json", os.path.join(store, "sync-state.json"))
    ids = {}
    for who in ("vault", "recovery"):
        kp = os.path.join(tmp, who + ".key")
        r = subprocess.run(["age-keygen", "-o", kp], capture_output=True, text=True)
        ids[who] = (kp, [l.split(": ")[1] for l in (r.stdout + r.stderr).splitlines() if "ublic key" in l][0])
    open(os.path.join(store, "recipients.txt"), "w").write("%s\n%s\n" % (ids["vault"][1], ids["recovery"][1]))
    shutil.copy(ids["vault"][0], os.path.join(creds, "age-identity"))
    for c, v in (("bw-master-password", "pw"), ("bw-client-id", "id"), ("bw-client-secret", "sec"),
                 ("ssh-fetch-key", "k1"), ("ssh-report-key", "k2")):
        open(os.path.join(creds, c), "w").write(v)
    fbw, fssh = os.path.join(tmp, "bw"), os.path.join(tmp, "ssh")
    for p, body in ((fbw, FAKE_BW), (fssh, FAKE_SSH)):
        open(p, "w").write(body)
        os.chmod(p, 0o755)
    db, calls, scalls = (os.path.join(tmp, n) for n in ("wallet.json", "bwcalls.jsonl", "sshcalls.txt"))
    json.dump({"items": []}, open(db, "w"))
    env = dict(os.environ, FLEET_SECRETS_DIR=store, CC_COCKPIT_STATE=cockpit, KATRA_AUTHOR="fitness",
               SECRETSYNC_STATE=state, CREDENTIALS_DIRECTORY=creds, FABRIC_HOST="fabric.test",
               BW_ORG_ID="org-1", BW_COLLECTION_ID="col-1", BW_EXPECTED_EMAIL="fleet-sync@example.test", SECRETSYNC_BW=fbw, SECRETSYNC_SSH=fssh,
               FAKE_DB=db, FAKE_CALLS=calls, FAKE_SSH_CALLS=scalls, FAKE_FABRIC_STORE=store,
               FAKE_STEM_BIN=os.path.join(ROOT, "bin"), FAKE_DEPLOY=deploy,
               FAKE_WATCH1=V1, FAKE_WATCH2=V2, FAKE_WATCH3=V3)
    env.pop("COCKPIT_TMUX", None)

    def ss(args, stdin=None):
        r = subprocess.run([sys.executable, stem_secret] + args, input=stdin, env=env, capture_output=True, cwd=tmp)
        assert r.returncode == 0, (args, r.stderr)
        return r.stdout.decode()

    def reg(name, v):
        ss(["register", name, "--purpose", "test " + name, "--service", "svc", "--scope", "w", "--owner", "fitness"], v.encode())

    def sync(expect=0):
        r = subprocess.run([sys.executable, os.path.join(HERE, "secretsync.py")], env=env, capture_output=True)
        assert r.returncode == expect, (r.returncode, r.stderr)
        return r

    def bwlog():
        return [json.loads(l) for l in open(calls)] if os.path.exists(calls) else []

    def wallet():
        return json.load(open(db))["items"]

    def inv():
        return {s["name"]: s for s in json.loads(ss(["inventory", "--stdout"]))["secrets"]}

    # 1) NOTHING REGISTERED: an idle run makes ZERO bw calls.
    sync()
    assert bwlog() == [], "idle run touched bw"

    # 2) FIRST SYNC creates both; a decoy whose name merely CONTAINS ours sits first in the list.
    reg("ALPHA_ONE", V1)
    reg("BETA_TWO", V3)
    json.dump({"items": [{"id": "decoy", "name": "ALPHA_ONE_EXTRA", "fields": [{"name": "fleet-secret", "value": "ALPHA_ONE_EXTRA"}],
                          "login": {"password": "decoy-pass"}, "notes": "x"},
               {"id": "untagged", "name": "ALPHA_ONE", "login": {"password": "someone elses"}}]}, open(db, "w"))
    assert inv()["ALPHA_ONE"]["sync"]["status"] == "pending"
    sync()
    items = {i["name"]: i for i in wallet()}
    a = items["ALPHA_ONE"] if "ALPHA_ONE" in items else None
    mine = [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"]
    assert len(mine) == 1 and mine[0]["login"]["password"] == V1 and mine[0]["login"]["username"] == "ALPHA_ONE"
    assert mine[0]["type"] == 1 and mine[0]["organizationId"] == "org-1" and mine[0]["collectionIds"] == ["col-1"]
    assert V1 not in mine[0]["notes"] and "version: 1" in mine[0]["notes"]
    assert {i["id"]: i["login"]["password"] for i in wallet() if i["id"] in ("decoy", "untagged")} == \
           {"decoy": "decoy-pass", "untagged": "someone elses"}, "touched an item it does not own"
    assert sum(1 for i in wallet() if i["name"] == "BETA_TWO") == 1
    calls1 = bwlog()
    assert all(not c["leak"] for c in calls1), "a value reached bw argv or env"
    assert calls1[0]["argv"][0] == "status" and "lock" == calls1[-1]["argv"][0] and calls1[-1]["session"] == "SESSIONKEY"
    assert not any(c["argv"][0] in ("delete", "logout", "export") for c in calls1)
    stt = json.load(open(os.path.join(state, "state.json")))
    assert stt["items"]["ALPHA_ONE"]["synced_version"] == 1 and stt["items"]["ALPHA_ONE"]["wallet_ref"].startswith("https://")
    # the report landed on fabric THROUGH the real forced command, via the symlink
    rep = json.load(open(os.path.join(store, "sync", "sync-state.json")))
    assert rep["syncer"]["status"] == "ok" and rep["items"]["ALPHA_ONE"]["status"] == "synced"
    assert os.path.islink(os.path.join(store, "sync-state.json"))
    i = inv()
    assert i["ALPHA_ONE"]["sync"]["status"] == "synced" and i["BETA_TWO"]["sync"]["wallet_ref"].startswith("https://")

    # 3) IDLE AGAIN: the only traffic is the manifest; bw untouched; no report (heartbeat is fresh).
    n_bw, n_ssh = len(bwlog()), len(open(scalls).read().splitlines())
    sync()
    assert len(bwlog()) == n_bw, "idle run called bw"
    assert len(open(scalls).read().splitlines()) == n_ssh + 1, "idle run did more than the manifest"

    # 4) A RETRY UPDATES, NEVER DUPLICATES: forget the state (a crash before it was written), run again.
    st = json.load(open(os.path.join(state, "state.json")))
    del st["items"]["ALPHA_ONE"]
    json.dump(st, open(os.path.join(state, "state.json"), "w"))
    before = len(wallet())
    sync()
    assert len(wallet()) == before and len([i for i in wallet() if i["name"] == "ALPHA_ONE" and i.get("fields")]) == 1
    assert [c["argv"][:2] for c in bwlog()[n_bw:] if c["argv"][0] in ("create", "edit")] == [["edit", "item"]]

    # 5) ROTATE: a new version is one edit; the exact-match rule skips the decoy.
    ss(["rotate", "ALPHA_ONE"], V2.encode())
    n_bw = len(bwlog())
    sync()
    mine = [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"]
    assert len(mine) == 1 and mine[0]["login"]["password"] == V2 and "version: 2" in mine[0]["notes"]
    assert [c["argv"][0] for c in bwlog()[n_bw:] if c["argv"][0] in ("create", "edit")] == ["edit"]
    assert inv()["ALPHA_ONE"]["sync"]["synced_version"] == 2

    # 6) RETIRE: retitled, password untouched, NEVER deleted.
    ss(["retire", "BETA_TWO", "--reason", "gone"])
    n_bw = len(bwlog())
    sync()
    beta = [i for i in wallet() if i["name"] == "[RETIRED] BETA_TWO"]
    assert len(beta) == 1 and beta[0]["login"]["password"] == V3, "retired item changed beyond its title"
    assert not [i for i in wallet() if i["name"] == "BETA_TWO"]
    assert all(c["argv"][0] not in ("delete", "restore", "move") for c in bwlog())
    assert inv()["BETA_TWO"]["sync"]["status"] == "retired"
    n_bw = len(bwlog())
    sync()
    assert len(bwlog()) == n_bw, "a settled retire called bw again"

    # 7) DECRYPT FAILURE: class only, no message; the other items are unaffected.
    reg("GAMMA_THREE", V3)
    open(os.path.join(store, "entries", "GAMMA_THREE", "v0001.age"), "wb").write(b"not an age file")
    sync()
    rep = json.load(open(os.path.join(store, "sync", "sync-state.json")))
    assert rep["items"]["GAMMA_THREE"]["status"] == "failed" and rep["items"]["GAMMA_THREE"]["error_class"] == "decrypt", rep
    assert rep["syncer"]["status"] == "error" and rep["syncer"]["error_class"] == "decrypt"
    assert inv()["GAMMA_THREE"]["sync"]["status"] == "failed"
    assert not [i for i in wallet() if i["name"] == "GAMMA_THREE"]
    n_bw = len(bwlog())
    sync()                                       # inside the retry back-off: not hammered
    assert len(bwlog()) == n_bw, "a failed item was retried inside its back-off"

    # 8) LOCKED is REPORTED, not raised: exit 0, class recorded, nothing written to the wallet.
    ss(["rotate", "ALPHA_ONE"], V1.encode())
    d = json.load(open(db))
    d["badpass"] = True
    json.dump(d, open(db, "w"))
    sync()
    rep = json.load(open(os.path.join(store, "sync", "sync-state.json")))
    assert rep["syncer"]["status"] == "locked" and rep["syncer"]["error_class"] == "locked", rep
    assert [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"][0]["login"]["password"] == V2
    d["badpass"], d["auth"] = False, "unauthenticated"
    json.dump(d, open(db, "w"))
    sync()
    rep = json.load(open(os.path.join(store, "sync", "sync-state.json")))
    assert rep["syncer"]["status"] == "error" and rep["syncer"]["error_class"] == "auth", rep
    d["auth"] = "locked"
    json.dump(d, open(db, "w"))
    sync()                                       # recovers on its own
    assert [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"][0]["login"]["password"] == V1
    assert json.load(open(os.path.join(store, "sync", "sync-state.json")))["syncer"]["status"] in ("ok", "error")

    # 8b) (1) WRONG ACCOUNT: bw logged in as someone else is never unlocked or written to.
    d["userEmail"] = "someone-else@example.test"
    json.dump(d, open(db, "w"))
    n_bw = len(bwlog())
    ss(["rotate", "ALPHA_ONE"], V2.encode())
    sync()
    after = bwlog()[n_bw:]
    assert [c["argv"][0] for c in after] == ["status"], "touched bw beyond status as the wrong account: %r" % after
    rep = json.load(open(os.path.join(store, "sync", "sync-state.json")))
    assert rep["syncer"]["status"] == "error" and rep["syncer"]["error_class"] == "auth", rep
    # ...and with the expected email UNSET it fails closed too.
    d["userEmail"] = "fleet-sync@example.test"
    json.dump(d, open(db, "w"))
    n_bw = len(bwlog())
    noemail = {k: v for k, v in env.items() if k != "BW_EXPECTED_EMAIL"}
    subprocess.run([sys.executable, os.path.join(HERE, "secretsync.py")], env=noemail, capture_output=True)
    assert [c["argv"][0] for c in bwlog()[n_bw:]] == ["status"]
    sync()                                       # right account again: the pending rotate lands
    assert [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"][0]["login"]["password"] == V2

    # 8c) (5) A MALFORMED bw REPLY marks the item failed, the run CONTINUES, and the report still goes out.
    ss(["rotate", "ALPHA_ONE"], V1.encode())
    d["malformed"] = True
    json.dump(d, open(db, "w"))
    sync()                                       # must not crash (rc 0 asserted) ...
    rep = json.load(open(os.path.join(store, "sync", "sync-state.json")))
    assert rep["items"]["ALPHA_ONE"]["status"] == "failed" and rep["items"]["ALPHA_ONE"]["error_class"] == "bw-error", rep
    assert rep["syncer"]["status"] == "error", "... and fabric was told"
    assert rep["syncer"]["last_run"] is not None
    assert all(l["result"] != "crash" for l in map(json.loads, open(os.path.join(state, "sync.log"))))
    d["malformed"] = False
    json.dump(d, open(db, "w"))
    st = json.load(open(os.path.join(state, "state.json")))
    st["items"]["ALPHA_ONE"]["failed_at"] = 1    # past the back-off: it recovers by itself
    json.dump(st, open(os.path.join(state, "state.json"), "w"))
    sync()
    assert [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"][0]["login"]["password"] == V1

    # 8d) (follow-up 1) --setup applies the account guard right after the login.
    d["userEmail"], d["auth"] = "someone-else@example.test", "unauthenticated"
    json.dump(d, open(db, "w"))
    r = subprocess.run([sys.executable, os.path.join(HERE, "secretsync.py"), "--setup"], env=env, capture_output=True)
    assert r.returncode == 1 and b"setup failed" in r.stderr and b"someone-else" not in r.stdout + r.stderr
    d["userEmail"], d["auth"] = "fleet-sync@example.test", "unauthenticated"
    json.dump(d, open(db, "w"))
    r = subprocess.run([sys.executable, os.path.join(HERE, "secretsync.py"), "--setup"], env=env, capture_output=True)
    assert r.returncode == 0 and b"logged in" in r.stdout, r.stderr
    assert all(not c["leak"] for c in bwlog())
    d["auth"] = "locked"
    json.dump(d, open(db, "w"))
    sync()

    # 8e) (follow-up 3) LOCK CONTENTION: another run holds the lock -> exit 0, zero ssh, zero bw.
    import fcntl
    ss(["rotate", "ALPHA_ONE"], V2.encode())                    # work is pending, so a run WOULD act
    n_bw, n_ssh = len(bwlog()), len(open(scalls).read().splitlines())
    lockfd = os.open(os.path.join(state, ".lock"), os.O_RDWR | os.O_CREAT, 0o640)
    fcntl.flock(lockfd, fcntl.LOCK_EX)
    try:
        sync()
    finally:
        fcntl.flock(lockfd, fcntl.LOCK_UN)
        os.close(lockfd)
    assert len(bwlog()) == n_bw and len(open(scalls).read().splitlines()) == n_ssh, "a contended run did work"
    sync()                                                      # lock released: it proceeds
    assert [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == "ALPHA_ONE"][0]["login"]["password"] == V2

    # 9) FABRIC UNREACHABLE: exit 0, logged as a class, no bw.
    n_bw = len(bwlog())
    bad = dict(env, SECRETSYNC_SSH="/bin/false")
    r = subprocess.run([sys.executable, os.path.join(HERE, "secretsync.py")], env=bad, capture_output=True)
    assert r.returncode == 0 and len(bwlog()) == n_bw
    assert '"result": "manifest-failed", "error_class": "network"' in open(os.path.join(state, "sync.log")).read()

    # 10) WEEKLY VERIFY reports drift as failed, reads no passwords, and is the only reason an idle run calls bw.
    st = json.load(open(os.path.join(state, "state.json")))
    st["last_verify"] = 1
    json.dump(st, open(os.path.join(state, "state.json"), "w"))
    for it in wallet():
        if it["name"] == "[RETIRED] BETA_TWO":
            it["name"] = "BETA_TWO"                            # someone un-retitled it in the web vault
    d = json.load(open(db))
    d["items"] = [dict(i, name="BETA_TWO") if i["name"] == "[RETIRED] BETA_TWO" else i for i in d["items"]]
    json.dump(d, open(db, "w"))
    n_bw = len(bwlog())
    sync()
    assert len(bwlog()) > n_bw
    assert json.load(open(os.path.join(state, "state.json")))["items"]["BETA_TWO"]["status"] == "failed"
    assert not any(c["argv"][0] in ("get",) for c in bwlog()[n_bw:]), "verify fetched an item"

    # 10b) (follow-up 8) A verify() that RAISES still records last_verify, so it is not retried every minute.
    st = json.load(open(os.path.join(state, "state.json")))
    st["last_verify"] = 1
    json.dump(st, open(os.path.join(state, "state.json"), "w"))
    d = json.load(open(db))
    d["malformed"] = True
    json.dump(d, open(db, "w"))
    sync()
    assert json.load(open(os.path.join(state, "state.json")))["last_verify"] > 1000000000, "last_verify not set"
    d["malformed"] = False
    json.dump(d, open(db, "w"))
    n_bw = len(bwlog())
    sync()
    assert len(bwlog()) == n_bw, "a failed verify re-ran on the next minute"

    # 10c) (follow-up 7) secrets NAMED after bw verbs sync like any other, and nothing is deleted.
    reg("DELETE", V1)
    reg("SHARE", V2)
    sync()
    for nm, v in (("DELETE", V1), ("SHARE", V2)):
        got = [i for i in wallet() if (i.get("fields") or [{}])[0].get("value") == nm]
        assert len(got) == 1 and got[0]["login"]["password"] == v, nm
    assert inv()["DELETE"]["sync"]["status"] == "synced" and inv()["SHARE"]["sync"]["status"] == "synced"
    assert not any(c["argv"][0] in ("delete", "share", "move", "restore") for c in bwlog())

    # 11) NOTHING SECRET ANYWHERE BUT THE CIPHERTEXT AND THE FAKE WALLET.
    log_lines = [json.loads(l) for l in open(os.path.join(state, "sync.log"))]
    assert all(set(l) <= {"ts", "name", "version", "result", "error_class"} for l in log_lines), log_lines
    assert all(l.get("error_class") in (None,) + SY.CLASSES for l in log_lines)
    blob = b""
    for base in (state, store, cockpit):
        for dp, _, fs in os.walk(base):
            for f in fs:
                if not f.endswith(".age") and f != ".lock":
                    blob += open(os.path.join(dp, f), "rb").read()
    blob += open(calls, "rb").read() + open(scalls, "rb").read()
    for v in (V1, V2, V3):
        assert v.encode() not in blob, "a value leaked outside ciphertext and wallet"
    assert all(not c["leak"] for c in bwlog()), "a value reached bw argv or env"
