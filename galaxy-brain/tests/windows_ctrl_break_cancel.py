#!/usr/bin/env python3
"""Native Windows smoke test for hidden process-group cancellation.

Run from any directory with a Windows Python that has a console:

    py -3 tests/windows_ctrl_break_cancel.py

The leader is spawned with galaxybrain.proc.group_spawn_kwargs().  It starts a second
long-running Python process in the same process group.  One CTRL_BREAK_EVENT must reach both
members, make the grandchild exit cleanly, and then let the leader exit cleanly.
"""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from galaxybrain import proc  # noqa: E402


LEADER_EXIT = 73
GRANDCHILD_EXIT = 74
READY_TIMEOUT_S = 15
EXIT_TIMEOUT_S = 15


def wait_for_files(paths, timeout_s):
    deadline = time.monotonic() + timeout_s
    missing = list(paths)
    while missing and time.monotonic() < deadline:
        missing = [path for path in paths if not path.exists()]
        if missing:
            time.sleep(0.05)
    if missing:
        raise RuntimeError("timed out waiting for: %s" % ", ".join(map(str, missing)))


def run_group_member(role, state_dir):
    """Run until CTRL_BREAK; the leader also proves its grandchild terminated."""
    state = Path(state_dir)
    cancelled = [False]
    grandchild = None

    def on_break(_signum, _frame):
        cancelled[0] = True

    signal.signal(signal.SIGBREAK, on_break)
    if role == "leader":
        grandchild = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()),
             "--group-member", "grandchild", str(state)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        (state / "grandchild.pid").write_text(str(grandchild.pid), encoding="ascii")

    (state / (role + ".ready")).write_text("ready\n", encoding="ascii")
    while not cancelled[0]:
        time.sleep(0.05)

    if grandchild is not None:
        grandchild_code = grandchild.wait(timeout=EXIT_TIMEOUT_S)
        if grandchild_code != GRANDCHILD_EXIT:
            raise RuntimeError("grandchild exited %d, expected %d" %
                               (grandchild_code, GRANDCHILD_EXIT))
    (state / (role + ".stopped")).write_text("CTRL_BREAK\n", encoding="ascii")
    return LEADER_EXIT if role == "leader" else GRANDCHILD_EXIT


def run_test():
    if os.name != "nt":
        print("SKIP: this smoke test requires native Windows")
        return 0

    kwargs = proc.group_spawn_kwargs("win32")
    if kwargs["creationflags"] != proc.CREATE_NEW_PROCESS_GROUP:
        raise AssertionError("CREATE_NEW_PROCESS_GROUP was not preserved")
    startupinfo = kwargs.get("startupinfo")
    if not isinstance(startupinfo, subprocess.STARTUPINFO):
        raise AssertionError("group_spawn_kwargs did not return native STARTUPINFO")
    if startupinfo.dwFlags != subprocess.STARTF_USESHOWWINDOW:
        raise AssertionError("STARTF_USESHOWWINDOW was not set")
    if startupinfo.wShowWindow != subprocess.SW_HIDE:
        raise AssertionError("wShowWindow was not set to SW_HIDE")
    if kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW:
        raise AssertionError("CREATE_NO_WINDOW would break CTRL_BREAK delivery")

    with tempfile.TemporaryDirectory(prefix="gb-ctrl-break-") as tmp:
        state = Path(tmp)
        child = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()),
             "--group-member", "leader", str(state)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            **kwargs
        )
        try:
            wait_for_files(
                [state / "leader.ready", state / "grandchild.ready"],
                READY_TIMEOUT_S,
            )
            os.kill(child.pid, signal.CTRL_BREAK_EVENT)
            leader_code = child.wait(timeout=EXIT_TIMEOUT_S)
            if leader_code != LEADER_EXIT:
                raise AssertionError("leader exited %d, expected %d" %
                                     (leader_code, LEADER_EXIT))
            wait_for_files(
                [state / "leader.stopped", state / "grandchild.stopped"],
                EXIT_TIMEOUT_S,
            )
        finally:
            if child.poll() is None:
                subprocess.run(
                    ["taskkill.exe", "/T", "/F", "/PID", str(child.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )

    print("PASS: CTRL_BREAK terminated the hidden Windows process group")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--group-member":
        raise SystemExit(run_group_member(sys.argv[2], sys.argv[3]))
    raise SystemExit(run_test())
