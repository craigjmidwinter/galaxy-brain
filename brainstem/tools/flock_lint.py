#!/usr/bin/env python3
"""flock_lint.py: brainstem's file locks are portable, and stay that way.

R18 (Windows run at gb a4c0683) died at `import fcntl`: a bare import of a POSIX-only module at the top of
_stem_secret, _stem_ops, _stem_pin, stem-grant and stem-import, so on Windows those could not load.
brainstem/bin/_stem_flock.py is now the one place that touches fcntl or msvcrt. This tool keeps it so:

  python3 tools/flock_lint.py              the lint over brainstem/bin: an import of fcntl or msvcrt anywhere
                                           outside _stem_flock.py, unless it is guarded by `except ImportError`,
                                           fails (path:line). Runs on every OS, in CI.
  python3 tools/flock_lint.py --selftest   the fault test for the lint (each shape of import is caught, a guarded
                                           one is not) AND the helper's behaviour:
                                             - two PROCESSES contend: the second waits, a non-blocking attempt
                                               raises BlockingIOError, a timeout expires, and it gets the lock the
                                               moment the first lets go (the real path on this OS: flock here,
                                               msvcrt.locking on the Windows cell);
                                             - the Windows branch, driven on any OS with a fake msvcrt: it seeks
                                               to 0 before it locks and unlocks, retries a busy lock, raises
                                               BlockingIOError for non-blocking and timeout, and puts the file
                                               position back.

Standard library only.
"""
import ast
import os
import subprocess
import sys
import tempfile
import textwrap
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))      # brainstem/
BIN = os.path.join(ROOT, "bin")
HELPER = "_stem_flock.py"
MODULES = ("fcntl", "msvcrt")


def py_files(d):
    for name in sorted(os.listdir(d)):
        p = os.path.join(d, name)
        if not os.path.isfile(p) or os.path.islink(p) or name == HELPER:
            continue
        if name.endswith(".py"):
            yield p
            continue
        try:
            with open(p, "rb") as f:
                first = f.readline(200)
        except OSError:
            continue
        if first.startswith(b"#!") and b"python" in first:
            yield p


def _guarded(parents):
    """True when an import sits in a `try:` body whose handlers catch ImportError."""
    for node in parents:
        if isinstance(node, ast.Try):
            for h in node.handlers:
                names = []
                t = h.type
                if t is None:
                    return True                      # a bare except
                for e in (t.elts if isinstance(t, ast.Tuple) else [t]):
                    names.append(getattr(e, "id", getattr(e, "attr", "")))
                if any(n in ("ImportError", "ModuleNotFoundError", "Exception", "BaseException") for n in names):
                    return True
    return False


def findings(d):
    out = []
    for p in py_files(d):
        try:
            with open(p, encoding="utf-8") as f:
                tree = ast.parse(f.read(), p)
        except (OSError, SyntaxError, UnicodeError):
            continue

        def visit(node, parents):
            if isinstance(node, ast.Import):
                hit = [a.name for a in node.names if a.name.split(".")[0] in MODULES]
            elif isinstance(node, ast.ImportFrom):
                hit = [node.module] if node.module and node.module.split(".")[0] in MODULES else []
            else:
                hit = []
            if hit and not _guarded(parents):
                out.append("%s:%d: import %s (use _stem_flock: C.lock_ex / unlock)"
                           % (os.path.relpath(p, ROOT), node.lineno, ", ".join(hit)))
            for child in ast.iter_child_nodes(node):
                visit(child, parents + [node])
        visit(tree, [])
    return out


def check():
    found = findings(BIN)
    for line in found:
        print("FAIL  " + line)
    print("flock_lint: %s" % ("%d bare import(s)" % len(found) if found else "ok (no unguarded fcntl/msvcrt import in bin/)"))
    return 1 if found else 0


# ----- the fault test and the helper's behaviour -------------------------------------

def _lint_faults():
    d = tempfile.mkdtemp(prefix="flock-lint-")
    cases = {
        "top.py": "import fcntl\n",
        "fn.py": "def f():\n    import fcntl\n    return fcntl\n",
        "frm.py": "from fcntl import flock\n",
        "msv": "#!/usr/bin/env python3\nimport msvcrt\n",
        "guard.py": "try:\n    import fcntl\nexcept ImportError:\n    fcntl = None\n",
        "guard2.py": "try:\n    import msvcrt\nexcept (ImportError, OSError):\n    msvcrt = None\n",
        "clean.py": "import os\n",
        "notpy": "import fcntl is just text in a non-python file\n",
        HELPER: "import fcntl\nimport msvcrt\n",
    }
    for name, text in cases.items():
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    got = sorted(line.split(":")[0].split(os.sep)[-1] for line in
                 (x for x in findings(d)))
    assert got == ["fn.py", "frm.py", "msv", "top.py"], got
    print("lint fault test: top-level, in-function, from-import and msvcrt are caught; a guarded import, "
          "a clean file and the helper itself are not")


def _holder(path, seconds):
    code = textwrap.dedent("""
        import sys, time
        sys.path.insert(0, %r)
        import _stem_flock as FL
        f = open(%r, "a")
        FL.lock_ex(f)
        print("held", flush=True)
        time.sleep(%r)
    """) % (BIN, path, seconds)
    p = subprocess.Popen([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE)
    assert p.stdout.readline().strip() == b"held", "the child did not take the lock"
    return p


def _contention():
    sys.path.insert(0, BIN)
    import _stem_flock as FL
    d = tempfile.mkdtemp(prefix="flock-")
    path = os.path.join(d, "x.lock")
    p = _holder(path, 1.5)
    try:
        f = open(path, "a")
        try:
            FL.lock_ex(f, block=False)
            raise AssertionError("a non-blocking lock was granted while another process held it")
        except BlockingIOError:
            pass
        except OSError as e:
            raise AssertionError("expected BlockingIOError, got %r" % (e,))
        t0 = time.monotonic()
        try:
            FL.lock_ex(f, timeout=0.3)
            raise AssertionError("a timed lock was granted while another process held it")
        except BlockingIOError:
            pass
        assert 0.25 <= time.monotonic() - t0 < 1.4, "the timeout did not wait"
        t0 = time.monotonic()
        FL.lock_ex(f)                                # blocks until the child exits
        waited = time.monotonic() - t0
        assert 0.4 <= waited < 8, "the second process did not wait for the first (%.2fs)" % waited
        FL.unlock(f)
        FL.lock_ex(f, block=False)                   # free again
        FL.unlock(f)
        f.close()
    finally:
        p.kill()
        p.wait()
    print("contention: the second process waited %.1fs, non-blocking and timed attempts were refused with "
          "BlockingIOError, the lock was free after release (%s)" % (waited, "msvcrt" if os.name == "nt" else "flock"))


class _FakeMsvcrt(object):
    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self, busy):
        self.busy, self.calls = busy, []

    def locking(self, fd, mode, nbytes):
        self.calls.append((mode, nbytes, os.lseek(fd, 0, os.SEEK_CUR)))
        if mode == self.LK_NBLCK and self.busy > 0:
            self.busy -= 1
            raise OSError(13, "locked")


def _windows_branch():
    sys.path.insert(0, BIN)
    import _stem_flock as FL
    keep = (FL.fcntl, FL.msvcrt)
    d = tempfile.mkdtemp(prefix="flock-nt-")
    try:
        FL.fcntl = None
        with open(os.path.join(d, "a.lock"), "a+") as f:
            f.write("0123456789")
            f.flush()
            at = f.tell()
            fake = FL.msvcrt = _FakeMsvcrt(busy=3)
            FL.lock_ex(f)                            # retries a busy lock, then holds
            assert [c[0] for c in fake.calls] == [2, 2, 2, 2], fake.calls
            assert all(c[1] == 1 and c[2] == 0 for c in fake.calls), "must lock 1 byte at offset 0"
            assert os.lseek(f.fileno(), 0, os.SEEK_CUR) == at, "the file position was not restored"
            FL.unlock(f)
            assert fake.calls[-1] == (0, 1, 0), "unlock must seek to 0 first"
            assert os.lseek(f.fileno(), 0, os.SEEK_CUR) == at
            FL.msvcrt = _FakeMsvcrt(busy=99)
            for kw in ({"block": False}, {"timeout": 0.15}):
                try:
                    FL.lock_ex(f, **kw)
                    raise AssertionError("a busy lock was granted for %r" % (kw,))
                except BlockingIOError:
                    pass
            FL.msvcrt = _FakeMsvcrt(busy=0)
            FL.lock_sh(f)                            # no shared mode on Windows: exclusive, never weaker
            assert FL.msvcrt.calls[0][0] == 2
            FL.msvcrt = _FakeMsvcrt(busy=0)
            FL.unlock(f)                             # unlocking a range never held is not an error
    finally:
        FL.fcntl, FL.msvcrt = keep
    print("windows branch (fake msvcrt, on %s): 1 byte at offset 0, seek before lock and unlock, retry, "
          "BlockingIOError, position restored" % sys.platform)


def _no_lock_platform():
    """Neither module: one warning on stderr per process, the call still returns, and unlock is quiet."""
    sys.path.insert(0, BIN)
    import io
    import _stem_flock as FL
    keep = (FL.fcntl, FL.msvcrt, FL._warned, sys.stderr)
    d = tempfile.mkdtemp(prefix="flock-none-")
    try:
        FL.fcntl = FL.msvcrt = None
        FL._warned = False
        sys.stderr = buf = io.StringIO()
        with open(os.path.join(d, "n.lock"), "a") as f:
            FL.lock_ex(f)
            FL.lock_sh(f)
            FL.lock_ex(f, block=False)
            FL.unlock(f)
        out = buf.getvalue()
    finally:
        FL.fcntl, FL.msvcrt, FL._warned, sys.stderr = keep
    assert out.count("no file locking on this platform") == 1, "expected ONE warning, got %r" % out
    assert "NOT cross-process" in out
    print("no fcntl and no msvcrt: one stderr warning per process, the calls still return")


def _race_model():
    """WHY the lock matters, as a deterministic model of Windows semantics (an append is seek-to-end then
    write, per handle): two handles that both seek before either writes put their lines at the SAME offset,
    so the second overwrites the first. With the thread lock and the file lock around seek+write that
    interleaving cannot happen."""
    d = tempfile.mkdtemp(prefix="flock-race-")
    path = os.path.join(d, "bus.jsonl")
    open(path, "wb").close()
    a, b = os.open(path, os.O_RDWR), os.open(path, os.O_RDWR)
    try:
        pa = os.lseek(a, 0, os.SEEK_END)          # handle A seeks to the end ...
        pb = os.lseek(b, 0, os.SEEK_END)          # ... and so does B, before A has written
        os.write(a, b'{"n": 1}\n')
        os.write(b, b'{"n": 2}\n')               # B writes at its stale offset: A's line is gone
        with open(path, "rb") as f:
            lines = f.read().splitlines()
    finally:
        os.close(a)
        os.close(b)
    assert pa == pb == 0 and lines == [b'{"n": 2}'], "the model of the Windows race did not lose a line: %r" % lines
    print("race model: two handles that seek before either writes lose a line (%d of 2 survive): the hazard "
          "append_bytes locks against" % len(lines))


def _append_concurrency():
    """THREADS and PROCESSES appending to one log through C.append_bytes / C.append_event: every line arrives
    once, whole and valid, none lost. Real appends on this OS (O_APPEND here, seek+write on the Windows cell)."""
    import json
    import threading
    d = tempfile.mkdtemp(prefix="flock-append-")
    os.environ["CC_COCKPIT_STATE"] = d
    sys.path.insert(0, BIN)
    import _stem as C
    threads, per_thread, procs, per_proc = 8, 60, 3, 80
    errors = []

    def worker(k):
        for i in range(per_thread):
            if not C.append_event({"session": "t%d" % k, "state": "working", "msg": "x" * (20 + i % 40),
                                   "seq": i, "who": "thread%d" % k}):
                errors.append((k, i))
    code = ("import sys, json; sys.path.insert(0, %r); import _stem as C\n"
            "k = sys.argv[1]\n"
            "for i in range(%d):\n"
            "    assert C.append_event({'session': 'p'+k, 'state': 'working', 'msg': 'y' * (30 + i %% 50), "
            "'seq': i, 'who': 'proc'+k})\n" % (BIN, per_proc))
    env = dict(os.environ, CC_COCKPIT_STATE=d)
    ps = [subprocess.Popen([sys.executable, "-I", "-c", code, str(k)], env=env) for k in range(procs)]
    ts = [threading.Thread(target=worker, args=(k,)) for k in range(threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    for p in ps:
        assert p.wait(120) == 0, "an appending process failed"
    assert not errors, "append_event reported failure: %r" % errors[:3]
    with open(C.events_path(), "rb") as f:
        raw = f.read()
    assert b"\r" not in raw, "a CR reached the bus (LF on every OS)"
    rows = [json.loads(l) for l in raw.splitlines()]          # every line whole and valid, or this raises
    want = threads * per_thread + procs * per_proc
    seen = {}
    for r in rows:
        seen[(r["who"], r["seq"])] = seen.get((r["who"], r["seq"]), 0) + 1
    assert len(rows) == want, "%d of %d lines arrived" % (len(rows), want)
    assert all(v == 1 for v in seen.values()) and len(seen) == want, "a line was duplicated or lost"
    assert os.path.exists(C.events_path() + ".lock"), "the lock file gbd's bus_lock shares was not used"
    # the board uses the same path; and a held lock is waited for, then refused after the timeout
    assert C.append_board({"op": "pin", "id": "x"}) and open(C.board_path(), "rb").read().endswith(b"\n")
    # a lock held by someone else is WAITED for, then the append is refused (False), never hung and never
    # written unlocked; once it is released the append works (a second open file description, so this
    # conflicts on flock and on msvcrt alike)
    import _stem_flock as FL
    held = os.open(C.events_path() + ".lock", os.O_RDWR | os.O_CREAT)
    FL.lock_ex(held)
    keep = C.APPEND_LOCK_TIMEOUT_S
    before = os.path.getsize(C.events_path())
    import io
    err, keep_err = io.StringIO(), sys.stderr
    try:
        C.APPEND_LOCK_TIMEOUT_S = 0.3
        sys.stderr = err
        t0 = time.monotonic()
        refused = C.append_event({"session": "blocked", "state": "working", "msg": "SECRET-LINE-TEXT"})
        waited = time.monotonic() - t0
    finally:
        sys.stderr = keep_err
        C.APPEND_LOCK_TIMEOUT_S = keep
    said = err.getvalue()
    assert said.count("\n") == 1 and "was held" in said and "NOT appended" in said, "expected ONE stderr line: %r" % said
    assert "SECRET-LINE-TEXT" not in said, "the stderr line must not carry the bus line's content"
    assert refused is False and 0.25 <= waited < 3, "a held bus lock must refuse after the timeout (%r, %.2fs)" % (refused, waited)
    assert os.path.getsize(C.events_path()) == before, "a line was written without the lock"
    FL.unlock(held)
    os.close(held)
    assert C.append_event({"session": "after", "state": "working"}), "the append did not work once the lock was free"
    print("append concurrency: %d threads x %d + %d processes x %d appends: %d lines, all whole, none lost or "
          "duplicated, LF only" % (threads, per_thread, procs, per_proc, want))


def selftest():
    _lint_faults()
    _no_lock_platform()
    _race_model()
    _append_concurrency()
    _windows_branch()
    _contention()
    print("flock_lint selftest: ok")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(check())
