#!/usr/bin/env python3
"""Does a gb session's output reach its ring? One session, in scratch, on a PRIVATE tmux server.

Windows row 35: on psmux every session reported `stream_end` 0. This creates one session whose
command prints a marker, waits, and prints key=value lines: the backend, the ring's size, whether
the marker is in the ring, whether /screen's capture sees it. Then it ends the session.

Scratch only, by construction: before galaxybrain is imported, GB_STATE, the bus, HOME and USERPROFILE point
into a new temporary directory, and GB_TMUX_SOCKET names a server only this run uses (`-L`), so
the default server and any live daemon are never touched. Nothing here runs kill-server.

usage: python tools/ring_check.py        (from the repository root; exit 0 = the ring has the marker)
"""
import os
import shutil
import sys
import tempfile
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
SCRATCH = tempfile.mkdtemp(prefix="gb-ring-")
for key in ("GB_STATE", "FABRIC_STATE"):
    os.environ[key] = os.path.join(SCRATCH, "gb")
for key in ("GB_BUS", "FABRIC_BUS"):
    os.environ[key] = os.path.join(SCRATCH, "bus.jsonl")
os.environ["HOME"] = os.environ["USERPROFILE"] = SCRATCH
os.environ["GB_TMUX_SOCKET"] = "gb-ring-" + uuid.uuid4().hex[:8]
os.environ.pop("TMUX", None)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "galaxy-brain"))

from galaxybrain import sessions  # noqa: E402

MARK = "RING-MARK-" + uuid.uuid4().hex[:8]
NAME = "ring-check-" + uuid.uuid4().hex[:6]


def say(key, value):
    print("%s=%s" % (key, value), flush=True)


def main():
    say("platform", sys.platform)
    say("backend", sessions.backend_name() or "none")
    say("tmux_socket", sessions.tmux_socket())
    if not sessions.backend_name():
        say("verdict", "SKIP no tmux/psmux on PATH")
        return 2
    say("pipe_command_shape", sessions._pipe_command("RING").split(" ", 1)[0])
    printer = ("import time;[(print('%s',i,flush=True),time.sleep(0.5)) for i in range(120)]" % MARK)
    sessions.create("local", NAME, {"command": [sys.executable, "-c", printer]})
    ok = False
    try:
        path = sessions.stream_path(NAME)
        deadline = time.time() + 20
        data = b""
        while time.time() < deadline:
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                data = b""
            if MARK.encode() in data:
                break
            time.sleep(0.5)
        _text, end = sessions.read_stream(NAME, 0)
        ok = MARK.encode() in data
        say("ring_bytes", len(data))
        say("stream_end", end)
        say("marker_in_ring", ok)
        try:
            say("marker_on_screen", MARK in sessions.capture_screen(NAME)["text"])
        except Exception as exc:  # the verdict is the ring; /screen is reported alongside it
            say("screen_error", "%s: %s" % (type(exc).__name__, exc))
    finally:
        try:
            sessions.end(NAME, "ring-check")
            say("ended", True)
        except Exception as exc:
            say("end_error", "%s: %s" % (type(exc).__name__, exc))
        shutil.rmtree(SCRATCH, ignore_errors=True)
    say("verdict", "PASS" if ok else "FAIL the marker never reached the ring")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
