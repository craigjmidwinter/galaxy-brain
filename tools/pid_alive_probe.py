#!/usr/bin/env python3
"""pid_alive_probe.py: does stem-accounts' pid_alive tell the truth on THIS OS? (WINDOWS.md row 28.)

    python3 tools/pid_alive_probe.py

REAL processes only, no fakes: a child python that sleeps, the F3 wait in `execute()` driven by it, a pid that
cannot exist, and (on Windows) pid 4, the System process, which a normal user may not open. It starts nothing but
its own children and ends only them. No tmux, no daemon, no network, no files outside the temp dir Python gives it.
Exit 0 only when every PASS line passed; INFO lines record what this OS did and never fail.

On POSIX pid_alive is os.kill(pid, 0); on Windows it is OpenProcess + GetExitCodeProcess (never os.kill: on
Windows that would terminate the process it was only meant to look at). The Windows ctypes path had only ever run
against a fake kernel32; this is its first real run.
"""
import os
import subprocess
import sys
import time

# UTF-8 on stdout and stderr on every OS (the job clears PYTHONUTF8; a Windows pipe defaults to cp1252).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "brainstem", "bin"))
import _stem_accounts as A  # noqa: E402

results = []


def step(name, ok, detail=""):
    results.append(bool(ok))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + detail) if detail and not ok else ""))


def info(text):
    print("INFO  " + text)


def main():
    info("os.name=%s python=%s pid_alive via %s" % (os.name, sys.version.split()[0],
                                                    "OpenProcess" if os.name == "nt" else "os.kill(pid, 0)"))
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        step("a running child is alive", A.pid_alive(child.pid), "pid %d" % child.pid)
        step("this very process is alive", A.pid_alive(os.getpid()))
        child.terminate()
        child.wait(timeout=30)
        step("the child is not alive once it has exited and been reaped", not A.pid_alive(child.pid),
             "pid %d exit %r" % (child.pid, child.returncode))
        info("terminated child exit code: %r" % child.returncode)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    step("a pid that cannot exist is not alive", not A.pid_alive(2 ** 31 - 4))
    step("pid 0, -1 and junk are not alive", not (A.pid_alive(0) or A.pid_alive(-1) or A.pid_alive("x")))

    # the exit code that looks like STILL_ACTIVE: a child that really EXITS with 259 must read as dead. On Windows
    # GetExitCodeProcess alone cannot tell it from a running process; WaitForSingleObject(h, 0) can.
    odd = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(259)"])
    odd.wait(timeout=30)
    step("a child that exited with code 259 (= STILL_ACTIVE) is not alive", not A.pid_alive(odd.pid),
         "exit code %r" % odd.returncode)

    if os.name == "nt":
        sys_alive = A.pid_alive(4)
        step("pid 4 (System) is alive: access denied counts as alive", sys_alive)

    # F3 for real: execute() must not relaunch until the old process has actually gone.
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])   # goes by itself, in 3 s
    seen = {}
    st = {"held": {}}
    move = {"session": "probe", "to": "b", "from": "a"}

    def stop(sess, pid):
        pass                             # "asks the old claude to exit": it takes its 3 s, so a wrong alive() shows

    def relaunch(sess, account):
        seen["dead_at_relaunch"] = victim.poll() is not None
        return "ok", "relaunched"

    def alive(pid):
        victim.poll()                    # we are the parent: reap it, as the pane's shell does for the real claude
        return A.pid_alive(pid)

    try:
        status, detail = A.execute(move, st, victim.pid, stop, alive, relaunch, wait=30.0, step=0.2)
    finally:
        if victim.poll() is None:
            victim.kill()
        victim.wait()
    step("execute() waited for the old process: relaunch ran only after it had exited",
         status == "moved" and seen.get("dead_at_relaunch") is True, "status=%r seen=%r" % (status, seen))
    ok = bool(results) and all(results)
    print("pid_alive_probe: %s (%d steps)" % ("PASS" if ok else "FAIL", len(results)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
