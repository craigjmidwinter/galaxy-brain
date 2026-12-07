#!/usr/bin/env python3
"""tools/keystrokes.py's two-machine rig must never use a fixed port, and must refuse to start on one that already answers.

The rig used to hard-code gbd's port 8787, which is where a real fleet's own gbd lives: A died with EADDRINUSE and B polled the LIVE gbd (a 401 every
time), and the check failed with no useful message. Now every gbd and stemd gets a free port per run, the four are distinct, a caller that sets its own
(check_macos_rows.sh) keeps them, and a chosen port that already answers stops the rig before it creates anything or starts a process.
usage: keystrokes_ports_test.py            exit 0 / 1
"""
import os
import socket
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import keystrokes as k  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


def listener(addr="127.0.0.1"):
    s = socket.socket()
    s.bind((addr, 0))
    s.listen(1)
    return s, str(s.getsockname()[1])


FIXED = {"8787", "7431", "17431", "17432"}
check("there is no fixed gbd or stemd port left in the module", not hasattr(k, "GBD_PORT") and not hasattr(k, "PORT"))
for _ in range(5):
    k.GBD_PORTS = k.STEMD_PORTS = None
    busy = k.choose_ports()
    ports = list(k.GBD_PORTS.values()) + list(k.STEMD_PORTS.values())
    ok = busy is None and len(set(ports)) == 4 and not (set(ports) & FIXED)
    check("a run picks four distinct free ports, none of them a fixed default: %s" % ports, ok, busy)

mine = {"A": "41001", "B": "41002"}
mine2 = {"A": "41003", "B": "41004"}
k.GBD_PORTS, k.STEMD_PORTS = dict(mine), dict(mine2)
k.choose_ports()
check("a caller's own ports are kept (check_macos_rows.sh sets both dicts)", k.GBD_PORTS == mine and k.STEMD_PORTS == mine2)

sock, port = listener()
try:
    check("port_answers sees a listening socket", k.port_answers("127.0.0.1", port))
    msg = k.refuse_busy([("gbd A", "127.0.0.1", port)])
    check("refuse_busy names the busy port", msg is not None and port in msg and "will not start" in msg, msg)
    check("refuse_busy is quiet for a free port", k.refuse_busy([("gbd A", "127.0.0.1", k.free_port())]) is None)

    # the whole rig: a chosen port already answers, so build_remote returns at once, creates nothing, starts nothing
    k.GBD_PORTS, k.STEMD_PORTS = {"A": port, "B": k.free_port(k.B_ADDR)}, {"A": k.free_port(), "B": k.free_port(k.B_ADDR)}
    run = os.path.join(tempfile.mkdtemp(prefix="ks-ports-"), "run")
    started = []
    real_popen, real_run = k.subprocess.Popen, k.subprocess.run      # a regression must FAIL here, not start a rig
    k.subprocess.Popen = lambda *a, **kw: started.append(("Popen", a[:1])) or (_ for _ in ()).throw(RuntimeError("would start a process"))
    k.subprocess.run = lambda *a, **kw: started.append(("run", a[:1])) or (_ for _ in ()).throw(RuntimeError("would run a command"))
    try:
        procs, notes = k.build_remote(run)
    except RuntimeError:
        procs, notes = None, "STARTED SOMETHING"
    finally:
        k.subprocess.Popen, k.subprocess.run = real_popen, real_run
    check("build_remote refuses when a chosen port answers: nothing started, nothing created",
          procs == [] and notes is None and not started and not os.path.exists(run), (procs, notes, started, os.path.exists(run)))
finally:
    sock.close()

# a port that WAS busy and is free again is accepted
k.GBD_PORTS, k.STEMD_PORTS = {"A": port, "B": k.free_port(k.B_ADDR)}, {"A": k.free_port(), "B": k.free_port(k.B_ADDR)}
check("the same port once released passes", k.choose_ports() is None)

print("keystrokes_ports_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
