#!/usr/bin/env python3
"""keystrokes.py: measure the CLI's steps and keystrokes for the operator's five everyday tasks.

    python3 tools/keystrokes.py RUNDIR [--json]
    python3 tools/keystrokes.py RUNDIR --dialog-latency N [--json]
    python3 tools/keystrokes.py RUNDIR --remote-dialog-latency N [--window SECONDS] [--legacy on|off]
                                [--bearer-label on|off] [--json]

The second form times, N times, how long a session that paints a permission prompt takes to read
as waiting: from the instant the fake agent repaints its pane with brainstem's recorded dialog
fixture to the first `stem-status` that shows the session as `dialog`. It also watches the bus
for a line about the session for BUS_WINDOW seconds after the paint.

The third form is H3's REMOTE half: the same permission prompt, painted on machine B, timed until
machine A shows the session as waiting. A and B are two state directories on two loopback
addresses (the timed_a3b rig: gbd on 127.0.0.1 and 127.0.0.2, A mirroring B, a stemd each). A asks B
for a gb session whose pane paints the recorded dialog fixture; from the paint, three views on A are
polled for REMOTE_WINDOW seconds: `stem-status` on A, A's `/api/federation` row for the session,
and A's bus. B's own `stem-status` is the control (the classifier does read the pane on B).

RUNDIR must be a short path (a tmux socket lives in it, and a unix socket path is capped at about
108 bytes), must not exist yet, and is deleted at the end. `$XDG_RUNTIME_DIR/keystrokes` is a good
choice.

WHAT IT BUILDS, and why it cannot touch a real fleet:

  * an INNER tmux server (TMUX_TMPDIR=RUNDIR) with three fake agents. Each is a process named
    `claude` printing one of brainstem's recorded pane fixtures, so the classifier reads them as
    `prompt-idle`, `stalled` (a working footer that never repaints) and `dialog`;
  * a scratch stemd on 127.0.0.1 and a free port picked per run with CC_COCKPIT_STATE, GB_STATE and HOME all inside RUNDIR;
  * a HOST tmux server whose one pane is a real tmux CLIENT of the inner server. Every keystroke
    is sent to that client one character at a time, the way a person types, and the result is
    read back from the screen or the bus.

Every process starts from `env -i`, so nothing inherits the operator's TMUX, HOME or state.

A count is the number of keys actually sent: one per character, plus one for Enter.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "brainstem", "fixtures", "panes")


def free_port(addr="127.0.0.1"):
    """A port nothing holds right now, from the kernel (bind to 0), as a string. Every daemon this rig starts gets one per run:
    a FIXED port belongs to whatever else runs on the machine, and 8787 (gbd's default) and 7431/17431 (stemd's) are exactly where a
    real fleet's own daemons live."""
    sock = socket.socket()
    try:
        sock.bind((addr, 0))
        return str(sock.getsockname()[1])
    finally:
        sock.close()


def port_answers(addr, port, timeout=0.5):
    """True when addr:port is TAKEN: something accepts a connection there, or a connect gets no answer (a listener whose backlog is
    full looks like that), or the port cannot be bound the way a daemon binds it (SO_REUSEADDR, as http.server does)."""
    try:
        socket.create_connection((addr, int(port)), timeout).close()
        return True
    except socket.timeout:
        return True
    except (OSError, ValueError):
        pass
    probe = socket.socket()
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((addr, int(port)))
        return False
    except (OSError, ValueError):
        return True
    finally:
        probe.close()


def refuse_busy(plan):
    """The first (label, addr, port) in `plan` that already ANSWERS, or None. The rig will not start on a port something is listening
    on: its daemon would die with EADDRINUSE and its poll would talk to the OTHER process (a live gbd answers 401 to every request)."""
    for label, addr, port in plan:
        if port_answers(addr, port):
            return "%s port %s on %s already answers: something else is listening there, so the rig will not start" % (label, port, addr)
    return None
AGENTS = (("alpha", "prompt-idle-orchard"), ("beta", "working-tool-call"),
          ("gamma", "dialog-trust-folder"))
_LABELS = {}


def shim(run, kind):
    """The directory of a `tmux` shim for one of this rig's servers, created on first use.

    THE FLEET RULE (2026-11-28): tests and tools start tmux only on a private server,
    `tmux -L <unique> -f /dev/null`, and never kill-server anything else. The things this rig runs
    (stemd, stem-status, eye, gb) call a bare `tmux`, which cannot take a -L, so each server of the rig
    (`inner`, `host`, `tmuxA`, `tmuxB`) is reached through a `tmux` shim first on that command's PATH.
    The label is unique per process and kind, so two rigs never share a server either."""
    key = (run, kind)
    if key not in _LABELS:
        _LABELS[key] = "ks-%s-%d-%s" % (kind, os.getpid(), os.urandom(4).hex())
        real = shutil.which("tmux") or "tmux"
        d = os.path.join(run, "shim-" + kind)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "tmux"), "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nexec "%s" -L %s -f /dev/null "$@"\n' % (real, _LABELS[key]))
        os.chmod(os.path.join(d, "tmux"), 0o755)
    return os.path.join(run, "shim-" + kind)


def env_for(run, kind="inner"):
    return {
        # this Python's own directory before /usr/bin: the tools start with `#!/usr/bin/env python3`, and on
        # macOS /usr/bin/python3 is the developer-tools stub (it may prompt to install instead of running)
        "PATH": os.pathsep.join([shim(run, kind), os.path.join(ROOT, "brainstem", "bin"),
                                 os.path.join(ROOT, "galaxy-brain", "bin"),
                                 os.path.join(ROOT, "minds-eye", "bin"), os.path.dirname(sys.executable),
                                 "/usr/bin", "/bin"]),
        "TMUX_TMPDIR": run, "HOME": os.path.join(run, "home"),
        "USERPROFILE": os.path.join(run, "home"),       # Windows' ~ is USERPROFILE, not HOME
        "CC_COCKPIT_STATE": os.path.join(run, "state"), "GB_STATE": os.path.join(run, "gb"),
        "FABRIC_STATE": os.path.join(run, "gb"), "GB_BUS": os.path.join(run, "state", "events.jsonl"),
        "FABRIC_BUS": os.path.join(run, "state", "events.jsonl"), "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
    }


def inner(run, *argv, **kw):
    return subprocess.run(list(argv), env=env_for(run), capture_output=True, text=True, **kw)


def host(run, *argv):
    return subprocess.run([os.path.join(shim(run, "host"), "tmux")] + list(argv), capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin", "TMUX_TMPDIR": os.path.join(run, "host")}).stdout


def screen(run):
    return [line for line in host(run, "capture-pane", "-p", "-t", "host").splitlines() if line.strip()]


def type_line(run, text):
    """Type `text` and Enter into the client, one key at a time. Returns the keys sent."""
    for ch in text:
        host(run, "send-keys", "-t", "host", "-l", ch)
    host(run, "send-keys", "-t", "host", "Enter")
    return len(text) + 1


def bus(run):
    try:
        with open(os.path.join(run, "state", "events.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    except FileNotFoundError:
        return []


def wait(pred, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.5)
    return False


def build(run):
    os.makedirs(os.path.join(run, "host"), mode=0o700)
    for d in ("home", "state", "gb", "bin"):
        os.makedirs(os.path.join(run, d))
    fake = os.path.join(run, "bin", "claude")
    with open(fake, "w") as f:
        f.write('#!/bin/sh\ncat "$1"\nexec sleep 100000\n')
    os.chmod(fake, 0o755)
    for name, fixture in AGENTS:
        inner(run, "tmux", "new-session", "-d", "-s", name, "-x", "160", "-y", "50",
              "%s %s" % (fake, os.path.join(FIXTURES, fixture + ".txt")))
    log = open(os.path.join(run, "stemd.log"), "w")
    port = free_port()                    # per run, never a fixed one (a live stemd may hold it)
    busy = refuse_busy([("stemd", "127.0.0.1", port)])
    if busy:
        sys.stderr.write("keystrokes: %s\n" % busy)
        return None, False
    stemd = subprocess.Popen(["stemd", "--port", port], env=env_for(run), stdout=log, stderr=log)
    client = "env -i %s tmux new-session -s op" % " ".join(
        "%s=%s" % kv for kv in sorted(env_for(run).items()))
    subprocess.run([os.path.join(shim(run, "host"), "tmux"), "new-session", "-d", "-s", "host", "-x", "200",
                    "-y", "55", client],
                   env={"PATH": "/usr/bin:/bin", "TMUX_TMPDIR": os.path.join(run, "host")})
    # a stall is "no output for a while": give the frozen working pane time to read as one
    # ...as stemd measures it: before stemd answers, stem-status reads tmux directly, which is
    # not the measurement the operator gets
    def stalled_via_stemd():
        text = inner(run, "stem-status").stdout
        return "via stemd" in text and any(l.split()[:1] == ["beta"] and "stalled" in l.split()
                                           for l in text.splitlines())
    ok = wait(stalled_via_stemd, 90)
    return stemd, ok


def teardown(run, stemd):
    if stemd is not None:                 # None: the rig refused to start (its port was already answering)
        stemd.terminate()
        try:
            stemd.wait(10)
        except subprocess.TimeoutExpired:
            stemd.kill()
            stemd.wait()
    host(run, "kill-server")
    inner(run, "tmux", "kill-server")
    shutil.rmtree(run, ignore_errors=True)


def measure(run):
    out = []

    def row(task, commands, keys, verified, evidence):
        rec = {"task": task, "commands": commands, "steps": len(commands), "keys": keys,
               "verified": bool(verified), "evidence": evidence}
        if not verified:
            rec["screen"] = screen(run)[-15:]     # what the client showed instead
        out.append(rec)

    def clear():
        type_line(run, "clear")
        time.sleep(0.5)

    clear()
    k = type_line(run, "stem-status")
    ok = wait(lambda: any("alpha" in l and "prompt-idle" in l for l in screen(run)))
    row("see every session", ["stem-status"], k, ok, "a row per session with its class")

    clear()
    k = type_line(run, "stem-status")
    ok = wait(lambda: any("beta" in l and "stalled" in l for l in screen(run)))
    row("spot a stall", ["stem-status"], k, ok, "beta: stalled, no output for ...")

    ask = inner(run, "stem-ask", "alpha", "merge the parser branch now?").stdout.strip()
    ask_id = ask[len("[ask:"):-1]
    clear()
    k1 = type_line(run, "stem-ask --list")
    ok1 = wait(lambda: any(ask_id in l for l in screen(run)))
    clear()
    k2 = type_line(run, "stem-ask --resolve %s --why yes" % ask_id)
    ok2 = wait(lambda: any(e.get("state") == "ask-resolved" and (e.get("ask") or {}).get("id") == ask_id
                           for e in bus(run)))
    row("answer an ask", ["stem-ask --list", "stem-ask --resolve <id> --why yes"], k1 + k2, ok1 and ok2,
        "ask-resolved on the bus")

    clear()
    k = type_line(run, "stem-peek alpha -n 5")
    ok = wait(lambda: len(screen(run)) > 2)
    row("read one session", ["stem-peek alpha -n 5"], k, ok, "the last lines of alpha's pane")

    clear()
    text = "run the tests"
    k = type_line(run, 'stem-send alpha "%s"' % text)
    ok = wait(lambda: any(e.get("state") == "sent" and e.get("session") == "alpha" for e in bus(run)), 60)
    row("send an instruction", ['stem-send alpha "<text>"'], k, ok,
        "sent on the bus (the text here is %d characters)" % len(text))

    clear()
    k = type_line(run, "tmux switch-client -t =alpha")
    ok = wait(lambda: "alpha" in inner(run, "tmux", "list-clients", "-F", "#{session_name}").stdout)
    row("hop to a session", ["tmux switch-client -t =alpha"], k, ok, "the client now shows alpha")
    return out


BUS_WINDOW = 15.0
POLL = 0.1


def dialog_latency(run, runs):
    """[{run, status_s, bus_s}] for `runs` fresh sessions. Each one paints an idle pane, then,
    after a pause, clears and paints the dialog fixture and stamps the time it did so."""
    idle = os.path.join(FIXTURES, "prompt-idle-orchard.txt")
    dialog = os.path.join(FIXTURES, "dialog-trust-folder.txt")
    agent = os.path.join(run, "bin", "claude-dialog")
    with open(agent, "w") as f:
        f.write('#!/bin/sh\n# idle first, then the permission prompt, stamped when painted\n'
                'cat "%s"; sleep 4; printf "\\033[2J\\033[H"; cat "%s"\n'
                'python3 -c "import time; print(repr(time.time()))" > "$1"\n'
                'exec sleep 100000\n' % (idle, dialog))
    os.chmod(agent, 0o755)
    out = []
    for i in range(runs):
        name, mark = "dlg%d" % i, os.path.join(run, "dlg%d.t" % i)
        before = len(bus(run))
        # the process must be named claude for the classifier, as a real agent is
        link = os.path.join(run, "bin", "d%d" % i, "claude")
        os.makedirs(os.path.dirname(link))
        os.symlink(agent, link)
        inner(run, "tmux", "new-session", "-d", "-s", name, "-x", "160", "-y", "50",
              "%s %s" % (link, mark))
        if not wait(lambda: os.path.exists(mark) and os.path.getsize(mark) > 0, 30):
            out.append({"run": i, "status_s": None, "bus_s": None})
            continue
        with open(mark) as f:
            t0 = float(f.read().strip())
        status_s, last = None, ""
        end = t0 + 30
        while time.time() < end:
            rows = inner(run, "stem-status").stdout.splitlines()
            mine = [r for r in rows if r.split()[:1] == [name]]
            last = mine[0] if mine else "(no row)"
            if mine and "dialog" in mine[0].split():
                status_s = round(time.time() - t0, 2)
                break
            time.sleep(POLL)
        bus_s = None
        while time.time() < t0 + BUS_WINDOW:
            new = [e for e in bus(run)[before:] if e.get("session") == name and e.get("ts", 0) >= int(t0)]
            if new:
                bus_s = {"seconds": round(time.time() - t0, 2), "state": new[0].get("state")}
                break
            time.sleep(POLL)
        rec = {"run": i, "status_s": status_s, "bus_s": bus_s}
        if status_s is None:
            rec["last_row"] = last                # what stem-status showed instead
        out.append(rec)
        inner(run, "tmux", "kill-session", "-t", name)
    return out


REMOTE_WINDOW = 30.0
WINDOW = {"s": REMOTE_WINDOW}        # --window overrides it
# The remote rig's two switches (--legacy, --bearer-label), both default ON: "our fleet config". With both
# off the pairing is what README step 4 writes for a fresh install: per-node credentials only, no legacy
# shared token on B, and the runners line without a bearer= label.
CONFIG = {"legacy": True, "bearer_label": True}
REMOTE_POLL = 0.5
A_ADDR, B_ADDR = "127.0.0.1", "127.0.0.2"
# A's and B's gbd and stemd ports: None means build_remote picks free ones for THIS run (never a fixed port: 8787 is where a real
# fleet's gbd lives, and with it the rig's A died with EADDRINUSE while B polled the live one, a 401 every time). A caller that must choose
# its own (tools/check_macos_rows.sh puts B on A's address, so it needs two distinct gbd ports) sets both dicts before build_remote.
GBD_PORTS = None
STEMD_PORTS = None


def choose_ports():
    """Fill GBD_PORTS and STEMD_PORTS with four distinct free ports unless the caller already set them; and refuse (a message, or None)
    when any chosen port already answers."""
    global GBD_PORTS, STEMD_PORTS
    if GBD_PORTS is None or STEMD_PORTS is None:
        taken = set()

        def pick(addr):
            while True:
                p = free_port(addr)
                if p not in taken:
                    taken.add(p)
                    return p
        GBD_PORTS = {"A": pick(A_ADDR), "B": pick(B_ADDR)}
        STEMD_PORTS = {"A": pick(A_ADDR), "B": pick(B_ADDR)}
    return refuse_busy([("gbd A", A_ADDR, GBD_PORTS["A"]), ("gbd B", B_ADDR, GBD_PORTS["B"]),
                        ("stemd A", A_ADDR, STEMD_PORTS["A"]), ("stemd B", B_ADDR, STEMD_PORTS["B"])])


def env_m(run, m):
    """The environment of machine `m` (A or B): its own state, its own tmux server."""
    e = env_for(run, "tmux" + m)
    st = os.path.join(run, m)
    e.update(CC_COCKPIT_STATE=st, GB_STATE=st, FABRIC_STATE=st, TMUX_TMPDIR=os.path.join(run, "tmux" + m),
             GB_BUS=os.path.join(st, "events.jsonl"), FABRIC_BUS=os.path.join(st, "events.jsonl"))
    return e


def on(run, m, *argv):
    return subprocess.run(list(argv), env=env_m(run, m), capture_output=True, text=True)


def bus_m(run, m):
    try:
        with open(os.path.join(run, m, "events.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    except FileNotFoundError:
        return []


def build_remote(run):
    """Two machines on loopback, A the conductor and B a runner. Returns (procs, setup notes) or
    (procs, None) when a step failed. The notes name the prerequisites the setup needed beyond
    `gb peer-token`, because they are findings."""
    busy = choose_ports()
    if busy:
        sys.stderr.write("keystrokes: %s\n" % busy)
        return [], None
    for d in ("home", "bin", "A", "B", "tmuxA", "tmuxB"):
        os.makedirs(os.path.join(run, d), mode=0o700)
    procs, notes = [], []

    def gb(m, *a):
        return on(run, m, "gb", *a)
    for m in "AB":
        gb(m, "identity")
    fp = {m: [l.split()[1] for l in gb(m, "identity").stdout.splitlines() if l.startswith("fingerprint")][0]
          for m in "AB"}
    for m in "AB":
        with open(os.path.join(run, m, "trusted-networks"), "w") as f:
            f.write("127.0.0.0/8\n")
    gb("A", "admit", fp["B"], "bnode", "--yes")
    gb("B", "admit", fp["A"], "anode", "--yes")
    # `bearer=lan-http` on the runners line is what lets A's stemd send a bearer to B at all
    runners = os.path.join(run, "A", "runners")
    label = ",port=%s,bearer=lan-http" % GBD_PORTS["B"] if CONFIG["bearer_label"] else ""
    with open(runners, "w") as f:
        f.write("%s bnode os=linux,host=%s%s\n" % (fp["B"], B_ADDR, label))
    os.chmod(runners, 0o600)
    notes.append("A's runners line %s" % ("carries bearer=lan-http" if CONFIG["bearer_label"] else
                                        "is README step 4's: no bearer= label"))
    gb("B", "conductor", "set", "--name", "anode", "--host", A_ADDR, "--port", GBD_PORTS["A"],
       "--fingerprint", fp["A"])
    hb = gb("B", "peer-token", "create", "--for", "anode").stdout.split("sha256:")[1].split()[0]
    gb("A", "peer-token", "accept", "bnode", "sha256:" + hb, "--role", "runner")
    ha = gb("A", "peer-token", "create", "--for", "bnode").stdout.split("sha256:")[1].split()[0]
    gb("B", "peer-token", "accept", "anode", "sha256:" + ha, "--role", "conductor")
    if CONFIG["legacy"]:
        # OUR FLEET CONFIG (legacy on), scratch loopback only. Before #4b, A's stemd presented A's shared
        # `token` to B's gbd, and with the legacy switch off (a fresh install) B answered 401. This
        # branch gives B the shared token and the switch so the old numbers stay reproducible. It is
        # not a setup step for a user.
        shutil.copy(os.path.join(run, "A", "token"), os.path.join(run, "B", "token"))
        os.chmod(os.path.join(run, "B", "token"), 0o600)
        gb("B", "peer-token", "legacy", "on")
        notes.append("our fleet config (legacy on): the legacy shared token is on at B")
    else:
        notes.append("fresh install: legacy OFF (no shared token on B, switch off), per-node credentials only")
    logs = {}
    for m, host_, extra in (("A", A_ADDR, []), ("B", B_ADDR, ["--name", "bnode"])):
        logs[m] = open(os.path.join(run, "gbd-%s.log" % m), "w")
        procs.append(subprocess.Popen(["gbd", "--bind", host_, "--port", GBD_PORTS[m], "--foreground"] + extra,
                                      env=env_m(run, m), stdout=logs[m], stderr=logs[m]))
    for m in "AB":
        logs["d" + m] = open(os.path.join(run, "stemd-%s.log" % m), "w")
        procs.append(subprocess.Popen(["stemd", "--port", STEMD_PORTS[m]], env=env_m(run, m),
                                      stdout=logs["d" + m], stderr=logs["d" + m]))
    import urllib.request

    def up(url):
        try:
            return urllib.request.urlopen(url, timeout=2).status == 200
        except Exception:
            return False
    ok = (wait(lambda: up("http://%s:%s/api/health" % (A_ADDR, GBD_PORTS["A"])), 30) and
          wait(lambda: up("http://%s:%s/api/health" % (B_ADDR, GBD_PORTS["B"])), 30) and
          wait(lambda: up("http://%s:%s/api/federation" % (A_ADDR, STEMD_PORTS["A"])), 30))
    return procs, (notes if ok else None)


def federation_row(run, name):
    import urllib.request
    try:
        with urllib.request.urlopen("http://%s:%s/api/federation" % (A_ADDR, STEMD_PORTS["A"]), timeout=3) as r:
            body = json.loads(r.read().decode())
    except Exception as exc:
        return None, "federation unreadable: %s" % exc
    for runner in body.get("runners", []):
        if not runner.get("reachable"):
            return None, "runner %s not reachable: %s" % (runner.get("runner"), runner.get("error"))
        for sess in runner.get("sessions", []):
            if sess.get("session") == name:
                return sess, ""
    return None, "no row for the session"


def remote_dialog_latency(run, runs):
    """[{run, ...}]: for each fresh session on B, the seconds from the dialog paint until each view
    on A first shows something, and what it showed. None means nothing within REMOTE_WINDOW."""
    idle = os.path.join(FIXTURES, "prompt-idle-orchard.txt")
    dialog = os.path.join(FIXTURES, "dialog-trust-folder.txt")
    agent = os.path.join(run, "bin", "claude-dialog")
    with open(agent, "w") as f:
        f.write('#!/bin/sh\ncat "%s"; sleep 4; printf "\\033[2J\\033[H"; cat "%s"\n'
                'python3 -c "import time; print(repr(time.time()))" > "$1"\n'
                'exec sleep 100000\n' % (idle, dialog))
    os.chmod(agent, 0o755)
    out = []
    for i in range(runs):
        name, mark = "rdlg%d" % i, os.path.join(run, "rdlg%d.t" % i)
        link = os.path.join(run, "bin", "r%d" % i, "claude")
        os.makedirs(os.path.dirname(link))
        os.symlink(agent, link)
        a_before, b_before = len(bus_m(run, "A")), len(bus_m(run, "B"))
        req = on(run, "A", "gb", "session", "request", name, "--select", "os=linux", "--",
                 link, mark)
        if req.returncode != 0 or not wait(lambda: os.path.exists(mark) and os.path.getsize(mark) > 0, 40):
            out.append({"run": i, "error": "session never painted (%s)" % (req.stderr or req.stdout)[-120:]})
            continue
        with open(mark) as f:
            t0 = float(f.read().strip())
        seen = {"b_status": None, "a_status": None, "fed_row": None, "fed_state": None,
                "a_bus": None, "b_bus": None}
        shown = {}
        end = t0 + WINDOW["s"]
        while time.time() < end and not all(seen[k] is not None for k in ("b_status", "fed_state", "a_bus")):
            t = round(time.time() - t0, 2)
            rows = on(run, "B", "stem-status").stdout.splitlines()
            mine = [r for r in rows if r.split()[:1] == [name]]
            if seen["b_status"] is None and mine and "dialog" in mine[0].split():
                seen["b_status"] = t
            rows = on(run, "A", "stem-status").stdout.splitlines()
            mine = [r for r in rows if r.split()[:1] == [name]]
            if seen["a_status"] is None and mine:
                seen["a_status"] = t
                shown["a_status"] = mine[0].strip()
            sess, why = federation_row(run, name)
            shown.setdefault("fed_why", why)
            if sess is not None:
                if seen["fed_row"] is None:
                    seen["fed_row"] = t
                if seen["fed_state"] is None and sess.get("state"):
                    seen["fed_state"] = t
                    shown["fed_state"] = "%s: %s" % (sess.get("state"), str(sess.get("msg"))[:90])
            for key, m, before in (("a_bus", "A", a_before), ("b_bus", "B", b_before)):
                new = [e for e in bus_m(run, m)[before:] if name in str(e.get("session", ""))
                       and e.get("ts", 0) >= int(t0) and e.get("state") not in ("session-started", "session-requested")]
                if seen[key] is None and new:
                    seen[key] = t
                    shown[key] = json.dumps({k: v for k, v in new[0].items()
                                             if k in ("state", "msg", "ntype", "source")})[:200]
            time.sleep(REMOTE_POLL)
        rec = dict(run=i, **seen)
        rec["shown"] = shown
        out.append(rec)
        on(run, "B", "tmux", "kill-session", "-t", name)
    return out


def teardown_remote(run, procs):
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    for m in "AB":
        on(run, m, "tmux", "kill-server")
    shutil.rmtree(run, ignore_errors=True)


def summarise(rows, key):
    t = sorted(r[key] for r in rows if r.get(key) is not None)
    return {"seen": len(t), "of": len(rows), "min_s": t[0] if t else None,
            "median_s": t[len(t) // 2] if t else None, "max_s": t[-1] if t else None}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    runs, remote = None, None
    for flag, key in (("--legacy", "legacy"), ("--bearer-label", "bearer_label")):
        if flag in argv:
            i = argv.index(flag)
            if argv[i + 1] not in ("on", "off"):
                sys.stderr.write("keystrokes: %s takes on or off\n" % flag)
                return 2
            CONFIG[key] = argv[i + 1] == "on"
            del argv[i:i + 2]
    if "--window" in argv:
        i = argv.index("--window")
        WINDOW["s"] = float(argv[i + 1])
        del argv[i:i + 2]
    if "--remote-dialog-latency" in argv:
        i = argv.index("--remote-dialog-latency")
        remote = int(argv[i + 1])
        del argv[i:i + 2]
    if "--dialog-latency" in argv:
        i = argv.index("--dialog-latency")
        runs = int(argv[i + 1])
        del argv[i:i + 2]
    if len(argv) != 1:
        sys.stderr.write(__doc__)
        return 2
    run = os.path.abspath(argv[0])
    if os.path.exists(run):
        sys.stderr.write("keystrokes: %s exists; give a path that does not\n" % run)
        return 2
    if len(os.path.join(run, "host", "tmux-0000", "default")) > 100:
        sys.stderr.write("keystrokes: %s is too long for a tmux socket path\n" % run)
        return 2
    if remote is not None:
        procs, notes = build_remote(run)
        try:
            if notes is None:
                sys.stderr.write("keystrokes: the two-machine rig did not come up (see %s)\n" % run)
                return 1
            rows = remote_dialog_latency(run, remote)
        finally:
            teardown_remote(run, procs)
        keys = ("b_status", "a_status", "fed_row", "fed_state", "a_bus", "b_bus")
        summary = {k: summarise(rows, k) for k in keys}
        if as_json:
            print(json.dumps({"setup_needed": notes, "window_s": WINDOW["s"], "summary": summary,
                              "runs": rows}, indent=1))
        else:
            print("setup beyond `gb peer-token`:")
            for n in notes:
                print("  - " + n)
            for r in rows:
                print("run %s: %s" % (r["run"], r.get("error") or ", ".join(
                    "%s=%s" % (k, r[k]) for k in keys) + "  shown=" + json.dumps(r["shown"])))
            for k in keys:
                print("%-10s %s" % (k, json.dumps(summary[k])))
            print("window %.0f s; None means NOT shown within the window" % WINDOW["s"])
        return 0
    stemd, ok = build(run)
    try:
        if not ok:
            sys.stderr.write("keystrokes: the rig never showed a stalled session\n")
            return 1
        rows = measure(run) if runs is None else dialog_latency(run, runs)
    finally:
        teardown(run, stemd)
    if runs is not None:
        times = sorted(r["status_s"] for r in rows if r["status_s"] is not None)
        summary = {"runs": runs, "seen": len(times),
                   "min_s": times[0] if times else None, "max_s": times[-1] if times else None,
                   "median_s": times[len(times) // 2] if times else None,
                   "bus_lines_within_%ds" % BUS_WINDOW: sum(1 for r in rows if r["bus_s"])}
        if as_json:
            print(json.dumps({"summary": summary, "runs": rows}, indent=1))
        else:
            for r in rows:
                print("run %d: stem-status shows dialog after %s s; bus: %s" % (
                    r["run"], r["status_s"], r["bus_s"] or "nothing within %ds" % BUS_WINDOW))
            print(json.dumps(summary))
        return 0 if len(times) == runs else 1
    if as_json:
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            print("%-22s %d step(s) %3d keys  %s  %s" % (r["task"], r["steps"], r["keys"],
                  "ok " if r["verified"] else "NOT VERIFIED", " ; ".join(r["commands"])))
    return 0 if all(r["verified"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
