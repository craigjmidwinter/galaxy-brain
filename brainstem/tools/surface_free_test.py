#!/usr/bin/env python3
"""surface_free_test.py: D-10, the no-surface test. An operator is whole with nothing configured for any surface.

One script, one scratch state home, no operator surface configured at all: no board-feed push, no artifact push, no
surface read token, no LAN token, no keys_url, no surface environment variable. Then the whole loop, end to end, on a
throwaway stemd bound to loopback:

  1. mint     `stem-ask` mints a decision card for the operator; it is open on GET /api/requests.
  2. sign     `stem-answer-sign` answers it with a TEST key enrolled in the scratch answer-keys.json: the public
              RFC 8032 TEST 1 seed from fixtures/n5/answer-signing-vectors.json, never a real key. 200, and the ask
              is no longer open.
  3. verify   `stem-ask --verify` exits 0 on that answer, and non-zero on a second ask closed unsigned (--resolve).
  4. wake     the session that asked is woken: stemd's ask-wake hook queues `[ask:<id> resolved] ...` to the asker's
              pane. WHAT IS OBSERVED, exactly: an `ask-woke` line for (this ask, the asker) and the `queued` line with
              the same message id, session and text, from stemd's own send queue. "Woken" here means ACCEPTED INTO THE
              ASKER'S SEND QUEUE, the same queue every typed message goes through. The keystrokes are not observed:
              the asker's pane is a fake tmux window whose pane cannot be read, so the queue holds the message rather
              than type it (no real terminal in CI). Typing a queued message into a free composer is the send queue's
              own end-to-end selftest (stemd, "END TO END THROUGH THE FAKE TMUX"), not re-proven here.
              TODAY STEP 4 NEEDS SETUP that M-03 makes default: ask-wake.json {"enabled": true} and the asker running
              `stem-wait <id>`. Both sit behind ONE line in run(), the call to m03_setup(); M-03 deletes that line,
              and D-10 then passing with no extra setup is M-03's acceptance.
  5. sweep    with stemd stopped first (so every line the bus gains is the sweep's own) and no tmux server, one
              `stem-sweep` pass appends exactly its `sweep-tick` heartbeat, with zero skill findings and zero bus
              splits, and nothing else: no finding. And no surface file appeared in the state home during the run.

The last line is `PASS surface-free 5/5` (exit 0), or `FAIL surface-free N/5` (exit 1) after a `FAIL step ...` line
naming what was wrong. POSIX only: on Windows it prints a named SKIP and exits 0, because stem-answer-sign signs
through /dev/fd and refuses there. Where the openssl on PATH cannot sign Ed25519 and is not OpenSSL 3 (LibreSSL on a
stock Mac), it prints a named SKIP too; on a real OpenSSL 3 that refusal is a failure, never a skip.

No network: every request goes to 127.0.0.1 on a port the kernel picked. Nothing touches a real state home, a real
HOME or a real tmux server: every child gets a scratch HOME, CC_COCKPIT_STATE, TMPDIR and TMUX_TMPDIR, the fake tmux
from _stem.fake_tmux, and a built environment (PATH, the locale, STEM_TRANSPORT when set, and nothing inherited
beyond that). Runs on both control transports: run-tests.sh runs it, and CI runs run-tests.sh again with
STEM_TRANSPORT=tcp.

usage: surface_free_test.py        exit 0 / 1
"""
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                        # brainstem/
BIN = os.path.join(ROOT, "bin")
VECTORS = os.path.join(ROOT, "fixtures", "n5", "answer-signing-vectors.json")
sys.path.insert(0, BIN)
import _stem as C  # noqa: E402
import _stem_answersig_testkit as TK  # noqa: E402

STEPS = 5
ASKER = "asker"                     # the session that mints the ask and waits on it
#: Set by m03_setup(). While it is set, the step-4 and final result lines say ask-wake was switched on for this
#: test's own scratch state (Q49: "printed in the result"). M-03 deletes m03_setup, so a plain PASS means M-03.
M03_SETUP_NOTE = ""
WAKE_WAIT = 30.0                    # seconds for stemd's ask-wake loop (it runs every 2 s)

# WHAT "NOTHING CONFIGURED FOR ANY SURFACE" MEANS, file by file. Each is either a way gb pushes to, or reads back
# from, an operator surface outside it, or a credential only a surface client holds. Every one must be ABSENT from
# the scratch state home before stemd starts, and still absent when the run ends (a surface file stemd or the sweep
# created on its own would be coupling too). Named here as plain strings, not imported from the modules that use
# them, so the check outlives D-05, D-06 and D-07 removing those modules: absent stays the rule.
SURFACE_STATE = (
    ("board-feed.json", "the board-feed push config: stemd PUTs a board snapshot to an outside page (D-06)"),
    ("board-feed-token", "the board-feed push's own token (D-06)"),
    ("board-feed-state.json", "the board-feed push's progress, written only if the push ever ran (D-06)"),
    ("artifact-push-last.json", "the artifact push's baseline (D-05)"),
    ("overview-flags.json", "a file a surface writes and the event digest reads back (D-07)"),
    ("reports", "stem-report's output, made for a surface (D-05)"),
    ("lan-token", "opens stemd beyond loopback, to a client on another host"),
    ("board-read-token", "a read token only a surface client holds (/api/board, /api/asks)"),
    ("requests-read-token", "a read token only a surface client holds (/api/requests)"),
    ("decided-read-token", "a read token only a surface client holds (/api/decided)"),
    ("secret-inventory-read-token", "a read token only a surface client holds (/api/secret-inventory)"),
    ("sweep.env", "the sweep's own config file: nothing is configured for it either"),
)
SURFACE_HOME = (
    (os.path.join(".config", "fleet", "artifact-push.json"), "the artifact push's project list (D-05)"),
)
# A child's environment is BUILT, so none of these can be inherited; the check proves the build.
SURFACE_ENV = re.compile(r"OVERVIEW|ARTIFACT_PUSH|BOARD_FEED|NOTIFY_LINK", re.I)
# THE LOOP'S OWN FILES, and nothing else, are in the state home before stemd starts. These are gb's own answer
# loop (plan section 2, rows 5 and 19), not a surface: who the operator is, which key may sign, and the respond
# route's token, which gb's own signer (stem-answer-sign) uses.
LOOP_STATE = {
    "operator.json": "who the operator is: the answer's `for` and its resolver",
    "answer-keys.json": "the one key that may sign an answer: the TEST key, and no keys_url",
    "answer-seed.pem": "the TEST key's seed for stem-answer-sign (RFC 8032 TEST 1: public, test-only)",
    "requests-respond-token": "the sha256 of the respond route's token",
    "answer-token": "that token, for stem-answer-sign",
}


class Fail(Exception):
    def __init__(self, step, why):
        Exception.__init__(self, why)
        self.step, self.why = step, why


def require(ok, step, why):
    if not ok:
        raise Fail(step, why)


def put(path, data):
    """Owner-only (0600), created fresh: the readers refuse anything else for a trust file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def pem(seed):
    """A PKCS#8 Ed25519 private key around `seed`, the shape stem-answer-sign hands openssl."""
    return (b"-----BEGIN PRIVATE KEY-----\n"
            + base64.encodebytes(bytes.fromhex("302e020100300506032b657004220420") + seed)
            + b"-----END PRIVATE KEY-----\n")


def tool(env, name, *args, timeout=90):
    """(rc, stdout, stderr) of bin/<name>, isolated (-I), in `env` only, run from the scratch HOME: never from a
    checkout, whose own skill directories the sweep's skill detector would otherwise read as this run's."""
    p = subprocess.run([sys.executable, "-I", os.path.join(BIN, name)] + list(args), env=env, cwd=env["HOME"],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def bus(state, offset=0):
    """The bus as dicts, from byte `offset`; a line that does not parse is skipped."""
    try:
        with open(os.path.join(state, "events.jsonl"), "rb") as f:
            f.seek(offset)
            raw = f.read()
    except OSError:
        return []
    out = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def bus_size(state):
    try:
        return os.path.getsize(os.path.join(state, "events.jsonl"))
    except OSError:
        return 0


def get_json(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=3) as r:
        return json.loads(r.read().decode("utf-8"))


def open_ids(base):
    return [i.get("id") for i in get_json(base + "/api/requests").get("requests", [])]


def free_port():
    """A port the kernel picked, never one derived from anything a live daemon might hold; refused if it answers."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    try:
        socket.create_connection(("127.0.0.1", port), 0.5).close()
    except OSError:
        return port
    raise Fail(0, "port %d already answers; not starting a stemd on it" % port)


def child_env(state, home, tmpd, socks, fake_env):
    """The whole environment every child sees. Built, not inherited: PATH (for openssl and the fake tmux's python3),
    the locale, STEM_TRANSPORT when the run forces one, and the scratch homes. Nothing else."""
    env = {"PATH": os.environ.get("PATH") or os.defpath, "TMPDIR": tmpd, "TMUX_TMPDIR": socks,
           "CC_COCKPIT_STATE": state}
    for k in ("LANG", "LC_ALL", "STEM_TRANSPORT"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    env.update(C.scratch_home(home))
    for k in ("COCKPIT_TMUX", "COCKPIT_FAKE_DIR", "COCKPIT_FAKE_FAIL", "COCKPIT_FAKE_FAIL_CMD",
              "COCKPIT_FAKE_FAIL_AFTER"):
        env[k] = fake_env[k]
    return env


def surface_problems(state, home, env):
    """Every surface the scratch run has configured, as reasons. [] is "nothing configured"."""
    bad = []
    for name, why in SURFACE_STATE:
        if os.path.lexists(os.path.join(state, name)):
            bad.append("%s is in the state home: %s" % (name, why))
    for rel, why in SURFACE_HOME:
        if os.path.lexists(os.path.join(home, rel)):
            bad.append("~/%s exists: %s" % (rel, why))
    for k in sorted(env):
        if SURFACE_ENV.search(k):
            bad.append("$%s is set" % k)
    try:
        with open(os.path.join(state, "answer-keys.json"), encoding="utf-8") as f:
            if "keys_url" in json.load(f):
                bad.append("answer-keys.json names a keys_url: the daily check against a key document a surface "
                           "publishes")
    except (OSError, ValueError):
        bad.append("answer-keys.json does not read")
    return bad


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def m03_setup(env, state, aid):
    """THE SETUP M-03 MAKES DEFAULT, and the only setup this test does that is not the loop's own config. Today the
    ask-wake hook ships off (_stem_askwake: enabled only by <state>/ask-wake.json) and a wake needs the waiter to
    register itself with `stem-wait`. M-03 turns the hook on by default and has `stem-ask` register the wait for
    the session that minted it; then the single call to this function in run() is deleted (this function with it),
    and step 4 must still pass."""
    print("NOTE step 4 uses M03_SETUP until M-03 lands: ask-wake.json {\"enabled\": true}, and `stem-wait %s` "
          "run as the asker" % aid)
    put(os.path.join(state, "ask-wake.json"), json.dumps({"enabled": True}))
    global M03_SETUP_NOTE
    M03_SETUP_NOTE = " (M03_SETUP: ask-wake switched on for this test's scratch state until M-03)"
    rc, out, err = tool(env, "stem-wait", aid)
    require(rc == 0, 4, "stem-wait exited %d: %s" % (rc, (err or out).strip()[:200]))
    require("hook is off" not in out, 4, "stem-wait says the wake hook is off: %s" % out.strip()[:200])


def openssl_cannot_sign(env):
    """"" when stem-answer-sign's own --check says the seed is usable, else its reason (never a value)."""
    rc, out, err = tool(env, "stem-answer-sign", "--check")
    lines = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
    return "" if lines.get("seed") == "ok" else (lines.get("seed") or "stem-answer-sign --check: %s"
                                                  % (err or out).strip()[:200])


def is_openssl3():
    if shutil.which("openssl") is None:
        return False
    p = subprocess.run(["openssl", "version"], capture_output=True, timeout=20)
    return p.stdout.startswith(b"OpenSSL 3")


def run(root):
    """The five steps. Returns the number passed; raises Fail on the first that does not."""
    state, home, fake = (os.path.join(root, n) for n in ("state", "home", "tmux"))
    tmpd, socks = os.path.join(root, "tmp"), os.path.join(root, "sock")
    for d in (state, home, tmpd, socks):
        os.makedirs(d)
        os.chmod(d, 0o700)              # stemd's tcp control files need a directory only this user can write
    # THE ASKER'S PANE: one fake tmux window, its pane deliberately unreadable (see step 4 in the docstring).
    fake_env = C.fake_tmux(fake, windows=[(ASKER, 1, "@7", "agent", "", 1700000000)])
    env = child_env(state, home, tmpd, socks, fake_env)

    # --- the loop's own config, and nothing else ---------------------------------------------------------------
    with open(VECTORS, encoding="utf-8") as f:
        seed = bytes.fromhex(json.load(f)["key"]["seed_hex"])      # RFC 8032 TEST 1: public, test-only
    token = secrets.token_urlsafe(32)
    put(os.path.join(state, "operator.json"), json.dumps(dict(TK.OPERATOR, version=1)))
    put(os.path.join(state, "answer-keys.json"), json.dumps({"version": 1, "keys": TK.test_pin(seed)}))
    put(os.path.join(state, "answer-seed.pem"), pem(seed))
    put(os.path.join(state, "requests-respond-token"), "sha256:%s\n" % hashlib.sha256(token.encode()).hexdigest())
    put(os.path.join(state, "answer-token"), token + "\n")
    if "overview_actor" in TK.OPERATOR:
        print("NOTE operator.json carries overview_actor: today's reader refuses a file without it; D-02 drops it")

    # --- nothing configured for any surface --------------------------------------------------------------------
    held = sorted(os.listdir(state))
    require(held == sorted(LOOP_STATE), 0, "the state home holds %s, not exactly the loop's own %s"
            % (held, sorted(LOOP_STATE)))
    bad = surface_problems(state, home, env)
    require(not bad, 0, "a surface is configured: " + "; ".join(bad))
    print("nothing configured: the state home holds only %s; none of the %d surface files (%s), no ~/%s, no "
          "surface environment variable, no keys_url"
          % (", ".join(sorted(LOOP_STATE)), len(SURFACE_STATE), ", ".join(n for n, _ in SURFACE_STATE),
             SURFACE_HOME[0][0]))

    why = openssl_cannot_sign(env)
    if why:
        if not is_openssl3():
            print("SKIPPED surface-free: this openssl cannot sign for stem-answer-sign (%s)" % why)
            return None
        raise Fail(0, "stem-answer-sign cannot use the test seed on a real OpenSSL 3: %s" % why)

    # --- a throwaway stemd, loopback only ----------------------------------------------------------------------
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    run.log = os.path.join(root, "stemd.log")       # outside the state home, so it is not a file stemd holds
    run.log_fh = open(run.log, "wb")
    proc = subprocess.Popen([sys.executable, "-I", os.path.join(BIN, "stemd"), "--port", str(port)],
                            env=env, cwd=home, stdout=run.log_fh, stderr=subprocess.STDOUT)
    run.proc = proc
    health = None
    for _ in range(75):
        if proc.poll() is not None:
            raise Fail(0, "stemd exited %s before answering /api/health" % proc.returncode)
        try:
            health = get_json(base + "/api/health")
            break
        except (OSError, ValueError):
            time.sleep(0.2)
    require(health is not None, 0, "stemd did not answer /api/health within 15 s")
    require(str(health.get("operator")).startswith("ok") and str(health.get("answer_keys")).startswith("ok"), 0,
            "answering is not configured: operator %r, answer_keys %r"
            % (health.get("operator"), health.get("answer_keys")))
    env["STEMD_URL"] = base
    asker = dict(env, KATRA_AUTHOR=ASKER)           # what stem-open exports into a session it creates
    run.passed = 0

    # --- 1. mint ------------------------------------------------------------------------------------------------
    rc, out, err = tool(asker, "stem-ask", ASKER, "Ship the release?", "--for", TK.OPERATOR["name"],
                        "--option", "yes", "--option", "no")
    m = re.search(r"\[ask:([A-Za-z0-9._:-]+)\]", out)
    require(rc == 0 and m, 1, "stem-ask minted nothing (rc %d): %s" % (rc, (err or out).strip()[:200]))
    aid = m.group(1)
    require(aid in open_ids(base), 1, "[ask:%s] is not open on GET /api/requests" % aid)
    run.passed += 1
    print("PASS 1/5 mint: [ask:%s], open on GET /api/requests" % aid)

    m03_setup(asker, state, aid)    # M-03 DELETES THIS LINE: ask-wake on by default, stem-ask registers the wait

    # --- 2. sign ------------------------------------------------------------------------------------------------
    rc, out, err = tool(env, "stem-answer-sign", aid, "0")
    said = out + err
    require(token not in said, 2, "stem-answer-sign printed the respond token")
    require(rc == 0 and " -> 200 " in out, 2, "stem-answer-sign was not accepted (rc %d): %s"
            % (rc, said.strip()[-1500:]))
    require(aid not in open_ids(base), 2, "[ask:%s] is still open after a 200" % aid)
    run.passed += 1
    print("PASS 2/5 sign: stem-answer-sign with the enrolled test key -> 200, the ask is closed")

    # --- 3. verify ----------------------------------------------------------------------------------------------
    rc, out, err = tool(env, "stem-ask", "--verify", aid)
    require(rc == 0, 3, "stem-ask --verify exited %d: %s" % (rc, (out or err).strip()[:200]))
    # the negative control: a second ask closed UNSIGNED (--resolve) must not verify, so a 0 above means
    # the signature was checked, not merely that the ask is closed
    rc, out, err = tool(asker, "stem-ask", ASKER, "Hold the release?", "--for", TK.OPERATOR["name"],
                        "--option", "yes", "--option", "no")
    m = re.search(r"\[ask:([A-Za-z0-9._:-]+)\]", out)
    require(rc == 0 and m, 3, "the control ask was not minted (rc %d): %s" % (rc, (err or out).strip()[:200]))
    ctl = m.group(1)
    rc, out, err = tool(env, "stem-ask", "--resolve", ctl, "--why", "negative control: closed unsigned")
    require(rc == 0, 3, "the control ask did not resolve (rc %d): %s" % (rc, (err or out).strip()[:200]))
    rc, out, err = tool(env, "stem-ask", "--verify", ctl)
    require(rc != 0, 3, "stem-ask --verify exited 0 on an ask closed unsigned ([ask:%s])" % ctl)
    run.passed += 1
    print("PASS 3/5 verify: stem-ask --verify %s exits 0; an ask closed unsigned ([ask:%s]) exits %d" % (aid, ctl, rc))

    # --- 4. wake ------------------------------------------------------------------------------------------------
    deadline = time.time() + WAKE_WAIT
    while True:
        evs = bus(state)
        woke = [e for e in evs if e.get("state") == "ask-woke" and (e.get("ask") or {}).get("id") == aid]
        if woke or time.time() > deadline or proc.poll() is not None:
            break
        time.sleep(0.5)
    require(woke, 4, "no ask-woke for [ask:%s] within %ds (stemd %s)"
            % (aid, WAKE_WAIT, "running" if proc.poll() is None else "exited %s" % proc.returncode))
    require(len(woke) == 1 and woke[0].get("session") == ASKER and woke[0].get("mid"), 4,
            "ask-woke is not exactly one wake of %s: %s" % (ASKER, [(e.get("session"), e.get("mid")) for e in woke]))
    mid = woke[0]["mid"]
    queued = [e for e in evs if e.get("state") == "queued" and e.get("mid") == mid]
    want = "[ask:%s resolved]" % aid
    require(len(queued) == 1, 4, "%d queued lines carry the wake's message id %s" % (len(queued), mid))
    q = queued[0]
    require(q.get("session") == ASKER and q.get("source") == "stemd"
            and str(q.get("msg", "")).startswith("ask-wake") and str(q.get("last_msg", "")).startswith(want), 4,
            "the queued wake is not stemd's ask-wake to %s with %r: session %r, source %r, msg %r"
            % (ASKER, want, q.get("session"), q.get("source"), str(q.get("msg", ""))[:60]))
    typed = sum(1 for a in C.fake_log(fake) if a[:1] == ["send-keys"])
    run.passed += 1
    print("PASS 4/5 wake: stemd queued %r... to %s's pane (ask-woke + queued, mid %s); woken means accepted into the "
          "asker's send queue, the keystrokes are not observed here (%d send-keys: the fake pane is unreadable, so "
          "the queue holds)%s" % (want, ASKER, mid, typed, M03_SETUP_NOTE))

    # --- 5. sweep -----------------------------------------------------------------------------------------------
    stop(proc)                      # every line the bus gains from here is the sweep's own
    offset = bus_size(state)
    sweep_env = dict(env, COCKPIT_FAKE_FAIL="1")    # no tmux server: the sweep's fleet-free half runs
    sweep_env.pop("STEMD_URL", None)
    rc, out, err = tool(sweep_env, "stem-sweep", "--no-notify", timeout=180)
    for line in out.splitlines():
        print("    sweep: " + line[:200])
    require(rc == 0, 5, "stem-sweep exited %d: %s" % (rc, err.strip()[:200]))
    new = bus(state, offset)
    ticks = [e for e in new if e.get("state") == "sweep-tick" and e.get("source") == "sweep"]
    findings = [e for e in new if e not in ticks]
    require(not findings, 5, "the sweep wrote %d finding(s): %s"
            % (len(findings), ", ".join("%s/%s" % (e.get("state"), e.get("source")) for e in findings)))
    require(len(ticks) == 1, 5, "the sweep wrote %d sweep-tick lines, not one" % len(ticks))
    counts = ticks[0].get("sweep") or {}
    require(counts.get("skill_findings") == 0 and counts.get("bus_splits") == 0, 5,
            "the sweep-tick counts findings: %s" % json.dumps(counts, sort_keys=True))
    bad = surface_problems(state, home, env)
    require(not bad, 5, "a surface file appeared during the run: " + "; ".join(bad))
    run.passed += 1
    print("PASS 5/5 sweep: one stem-sweep pass wrote only its sweep-tick (0 skill findings, 0 bus splits), no "
          "finding; no surface file appeared during the run")
    return run.passed


run.proc = None
run.log = None
run.log_fh = None
run.passed = 0


def main():
    if os.name == "nt":
        print("SKIPPED surface-free on Windows: stem-answer-sign signs through /dev/fd and refuses there")
        return 0
    root = tempfile.mkdtemp(prefix="surface-free-")
    os.chmod(root, 0o700)
    run.passed = 0
    try:
        got = run(root)
        if got is None:
            return 0
        passed = got
    except Fail as e:
        print("FAIL step %d: %s" % (e.step, e.why))
        if run.log and os.path.exists(run.log):
            with open(run.log, encoding="utf-8", errors="replace") as f:
                tail = f.read().splitlines()[-15:]
            for line in tail:
                print("    stemd: " + line[:200])
        print("FAIL surface-free %d/%d" % (run.passed, STEPS))
        return 1
    finally:
        stop(run.proc)
        if run.log_fh is not None:
            run.log_fh.close()
        shutil.rmtree(root, ignore_errors=True)
    if passed != STEPS:
        print("FAIL surface-free %d/%d" % (passed, STEPS))
        return 1
    print("PASS surface-free %d/%d%s" % (passed, STEPS, M03_SETUP_NOTE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
