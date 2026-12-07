#!/usr/bin/env python3
"""tools/sessions_win_job.py: WINDOWS.md row 9 (gb session / sessions / attach on psmux), as a job a maintainer runs.

    python galaxy-brain\\tools\\sessions_win_job.py                       psmux on PATH
    python galaxy-brain\\tools\\sessions_win_job.py --tmux C:\\path\\psmux.exe
    python3 galaxy-brain/tools/sessions_win_job.py --tmux tmux           a dry run on Linux or macOS

tests/test_sessions_fake_tmux.py proves what gb does with a FAKE tmux on every OS, the Windows cell
included. This is the other half: the same module against a REAL psmux, so the row can say what psmux
actually answers. It exercises galaxybrain.sessions itself (create, probe, list, capture, stream,
attach hint, end), and prints one line per check: PASS, FAIL, or MEASURED (a result that is reported,
not required, because it is a known open defect).

EVERYTHING IS SCRATCH and nothing can reach a real session (the house rules, a maintainer 2026-11-28):
  * a PRIVATE server: the module's own `-L <label>` (GB_TMUX_SOCKET) on a unique label, with GB_STATE,
    FABRIC_STATE, GB_BUS and FABRIC_BUS in a scratch directory and TMUX/TMUX_PANE unset;
  * THE ISOLATION IS PROBED, not assumed: right after the first session exists, the job asks the
    DEFAULT server (no -L) for its sessions. If ours is listed, the flag was ignored: the job kills
    only the session it created, by exact name, never kill-server on the default socket, and exits 3;
  * every session name starts with `gbjob`; the job kills only those, and only through the private
    label; at the end it kill-servers the PRIVATE label only.

Checks (R = required):
  R create: one session, it exists (has-session on the exact name), the record is written
  R exact target: with `gbjob1x` alive and `gbjob1` gone, has-session on `=gbjob1` is FALSE (does this psmux
    honour tmux's exact-match `=` form? the module relies on it so that a name never prefix-matches)
  R probe: list-panes answers a pane id, the name and a creation stamp
  R list: sessions list shows it live
  R screen: capture-pane returns the marker the pane printed
  M stream: bytes in the pipe-pane ring buffer (row 35: psmux stream_end is 0 today; reported as MEASURED,
    PASS if bytes arrive, never a failure)
  M attached: does `list-sessions -F "#{session_name} #{session_attached}"` answer a 0/1 for the detached
    session, with a space and with a tab between the two? (row 34's proposal: `eye pick` could take its local
    state `attached`/`running` from this on Windows, where the process-tree observer does not run; reported as
    MEASURED, PASS only if both spellings answer `gbjob1x 0`, never a failure)
  R attach hint: the literal `ssh -t <runner> tmux [-L label] attach -t <name>`
  R end: the session is gone from the server, the record is closed, and ending it again is quiet
  R identity: end refuses a reused name (a different session under the same name keeps living)

Exit 0 when every R check passes. 1: a required check failed. 2: could not set up, nothing measured.
3: the server was not private, nothing was left running.
"""
import argparse
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
MARK = "gbjob-marker-%d" % random.randint(100000, 999999)


def sh(argv, env, timeout=30):
    return subprocess.run(argv, env=env, capture_output=True, timeout=timeout)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tmux", default=None, help="psmux or tmux (default: psmux, then tmux, on PATH)")
    a = ap.parse_args(argv)
    tmux = a.tmux or shutil.which("psmux") or shutil.which("tmux")
    tmux = shutil.which(tmux) if tmux and not os.path.isabs(tmux) else tmux
    if not tmux or not os.path.exists(tmux):
        print("sessions_win_job: no psmux or tmux found; nothing measured")
        return 2
    base = os.environ.get("GBJOB_TMP") or ("C:\\Windows\\Temp" if os.name == "nt" and os.path.isdir("C:\\Windows\\Temp")
                                           else "/tmp")
    work = tempfile.mkdtemp(prefix="gbjob.", dir=base)
    label = "gbjob-%d-%d" % (os.getpid(), random.randint(1000, 9999))
    for k in ("TMUX", "TMUX_PANE", "GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE", "GB_TMUX",
              "FABRIC_TMUX", "GB_TMUX_SOCKET", "FABRIC_TMUX_SOCKET", "GB_SESSION_BACKEND"):
        os.environ.pop(k, None)
    state = os.path.join(work, "state")
    os.makedirs(state)
    os.environ.update(GB_STATE=state, FABRIC_STATE=state, GB_BUS=os.path.join(work, "bus.jsonl"),
                      FABRIC_BUS=os.path.join(work, "bus.jsonl"), GB_TMUX=tmux, GB_TMUX_SOCKET=label,
                      TMUX_TMPDIR=os.path.join(work, "tmuxdir"), PYTHONIOENCODING="utf-8")
    os.makedirs(os.environ["TMUX_TMPDIR"], exist_ok=True)
    from galaxybrain import sessions      # imported AFTER the environment is private
    results = []                          # (status, required, name, detail)
    made = []
    state_flags = {"private": True}       # False once the probe says -L was ignored

    def rec(status, required, name, detail=""):
        results.append((status, required, name, detail))
        print("%-8s %s%s" % (status, name, (": " + detail) if detail else ""))

    def private(*args):
        return sh([tmux, "-L", label] + list(args), os.environ)

    def end_all():
        for n in made:                    # only what this job created, by exact name
            private("kill-session", "-t", "=" + n)
        if state_flags["private"]:
            private("kill-server")        # the PRIVATE label only. NEVER when -L was ignored: that
                                          # would be kill-server on the default socket

    code = 2
    try:
        # prints the marker every half second: a pipe attached a moment after the pane starts misses the first
        # lines (CONTRACT section 11, "the buffer begins at about now"), so one print could be lost to that gap
        # ONE line, single quotes only: psmux runs a pane's command through PowerShell, where a newline in the
        # command line is not safe and Windows PowerShell 5.1 drops embedded double quotes to a native program
        cmd = [sys.executable, "-c",
               "import time; [(print('%s', flush=True), time.sleep(0.5)) for _ in range(600)]" % MARK]
        spec = {"kind": "pinned", "command": cmd, "cwd": work}
        try:
            r1 = sessions.create("gbjob-runner", "gbjob1x", spec)
            made.append("gbjob1x")
        except Exception as exc:                 # noqa: BLE001 - report whatever the backend said
            print("sessions_win_job: could not create a session on the private server: %s" % exc)
            return 2
        # THE ISOLATION PROBE
        env_default = dict(os.environ)
        env_default.pop("GB_TMUX_SOCKET", None)
        seen = sh([tmux, "list-sessions", "-F", "#{session_name}"], env_default).stdout.decode("utf-8", "replace").split()
        if "gbjob1x" in seen:
            print("sessions_win_job: THE SERVER IS NOT PRIVATE: %s ignored -L (the default server lists gbjob1x)"
                  % os.path.basename(tmux))
            state_flags["private"] = False
            private("kill-session", "-t", "=gbjob1x")           # only what we created, by exact name
            made.clear()
            code = 3
            return code
        print("isolation: the default server does not list our session (private: ok)")
        has = private("has-session", "-t", "=gbjob1x").returncode == 0
        rec("PASS" if has and r1.get("name") == "gbjob1x" else "FAIL", True, "create",
            "exists=%s record=%s" % (has, bool(r1)))
        # exact target: gbjob1 does not exist, only gbjob1x does
        gone = private("has-session", "-t", "=gbjob1").returncode != 0
        pref = private("has-session", "-t", "gbjob1").returncode == 0
        rec("PASS" if gone else "FAIL", True, "exact target",
            "has-session =gbjob1 is %s (psmux %s the exact-match form); a bare gbjob1 %s the longer name"
            % ("false" if gone else "TRUE", "honours" if gone else "IGNORES", "prefix-matches" if pref else "does not match"))
        probe = sessions._probe_session("gbjob1x")
        ok = bool(probe) and str(probe.get("pane", "")).startswith("%") and str(probe.get("created", "")).isdigit()
        rec("PASS" if ok else "FAIL", True, "probe", repr(probe))
        listed = [s for s in sessions.list_sessions() if s.get("name") == "gbjob1x"]
        rec("PASS" if listed and listed[0].get("live") else "FAIL", True, "list",
            "live=%s" % (listed[0].get("live") if listed else None))
        # ROW 34: does psmux expand #{session_attached}? The session is detached (nobody attached), so a tmux
        # that supports the format says 0. A format psmux does not know comes back unexpanded or empty.
        spelled = {}
        for label_, sep in (("space", " "), ("tab", "\t")):
            res = private("list-sessions", "-F", "#{session_name}" + sep + "#{session_attached}")
            lines = res.stdout.decode("utf-8", "replace").splitlines()
            spelled[label_] = (res.returncode, [l for l in lines if l.startswith("gbjob1x")] or lines[:2])
        want = {"space": ["gbjob1x 0"], "tab": ["gbjob1x\t0"]}
        ok_att = all(spelled[k][0] == 0 and [x.rstrip() for x in spelled[k][1]] == want[k] for k in want)
        rec("PASS" if ok_att else "MEASURED", False, "attached",
            "; ".join("%s: rc=%s %r" % (k, spelled[k][0], spelled[k][1]) for k in ("space", "tab")))
        shot, deadline = "", time.time() + 15
        while time.time() < deadline and MARK not in shot:
            try:
                shot = str(sessions.capture_screen("gbjob1x"))
            except Exception as exc:             # noqa: BLE001
                shot = "error: %s" % exc
            if MARK not in shot:
                time.sleep(0.5)
        rec("PASS" if MARK in shot else "FAIL", True, "screen", "marker seen" if MARK in shot else shot[:160])
        text, off = "", 0
        for _ in range(20):
            try:
                text, off = sessions.read_stream("gbjob1x", 0)
            except Exception as exc:             # noqa: BLE001
                text = "error: %s" % exc
            if MARK in str(text):
                break
            time.sleep(0.5)
        rec("PASS" if MARK in str(text) else "MEASURED", False, "stream",
            "%d bytes in the ring, marker %s (row 35: psmux stream_end was 0)" % (
                sessions.stream_bounds("gbjob1x")[1] - sessions.stream_bounds("gbjob1x")[0],
                "seen" if MARK in str(text) else "NOT seen"))
        hint = sessions.attach_hint("gbjob-runner", "gbjob1x")
        want = "ssh -t gbjob-runner tmux -L %s attach -t gbjob1x" % label
        rec("PASS" if hint == want else "FAIL", True, "attach hint", hint)
        # identity: a different session under the recorded name must not be killed by end()
        private("kill-session", "-t", "=gbjob1x")
        time.sleep(1.5)       # the creation stamp is whole seconds: a same-second reuse is not distinguishable
        # one quoted shell-command string, as sessions itself builds it: psmux joins separate arguments into one
        # PowerShell line, where ';' splits statements and a python path with spaces breaks
        private("new-session", "-d", "-s", "gbjob1x",
                sessions._session_command([cmd[0], "-c", "import time; time.sleep(300)"]))
        time.sleep(0.5)
        try:
            sessions.end("gbjob1x", "identity check")
            refused = False
        except Exception:                        # noqa: BLE001 - a refusal is the expected answer
            refused = True
        still = private("has-session", "-t", "=gbjob1x").returncode == 0
        rec("PASS" if refused and still else "FAIL", True, "identity",
            "end refused=%s, the other session still lives=%s" % (refused, still))
        private("kill-session", "-t", "=gbjob1x")
        # a clean end of a fresh session, then again
        sessions.create("gbjob-runner", "gbjob2", spec)
        made.append("gbjob2")
        sessions.end("gbjob2", "done")
        gone2 = private("has-session", "-t", "=gbjob2").returncode != 0
        closed = bool((sessions.get_session("gbjob2") or {}).get("ended_at"))
        try:
            sessions.end("gbjob2", "again")
            quiet = True
        except Exception:                        # noqa: BLE001
            quiet = False
        rec("PASS" if gone2 and closed and quiet else "FAIL", True, "end",
            "gone=%s closed=%s second end quiet=%s" % (gone2, closed, quiet))
        failed = [r for r in results if r[1] and r[0] != "PASS"]
        print("sessions on %s: %d required checks, %d failed%s" % (
            os.path.basename(tmux), sum(1 for r in results if r[1]), len(failed),
            "; measured: " + ", ".join("%s=%s" % (r[2], r[0]) for r in results if not r[1])))
        code = 1 if failed else 0
        return code
    finally:
        end_all()
        if os.environ.get("GBJOB_KEEP") == "1":
            print("sessions_win_job: scratch kept at %s" % work)
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
