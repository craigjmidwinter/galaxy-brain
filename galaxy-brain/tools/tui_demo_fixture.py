#!/usr/bin/env python3
"""Seed a SANDBOXED fabric state + bus for capturing/exercising the TUI — never the live bus.

Why this exists (2026-08-18): the TUI capture/verify loop was run against the DEFAULT bus
(`~/.cockpit/events.jsonl`), and a leaky test in that loop posted `vmbox` fixture jobs onto the
live queue — the exact discipline breach the `FABRIC_STATE` sandbox rule (CONTRACT §0.2) exists
to prevent. The fix is to always point captures at a throwaway state seeded with deterministic,
varied fixture events. This gives richer, reproducible rows AND leaves the live bus untouched.

Usage:
    python3 tools/tui_demo_fixture.py /tmp/fabtui-demo      # writes <dir>/events.jsonl + <dir>/runners
    FABRIC_STATE=/tmp/fabtui-demo FABRIC_BUS=/tmp/fabtui-demo/events.jsonl python3 bin/fab jobs

The rows are deterministic in shape (fixed fleet, fixed job mix) and realistic in AGE (offsets
from the current time), so a capture looks live without ever being live.
"""
from __future__ import annotations

import json
import os
import sys
import time

G = 1024 ** 3


def _job(now, off, state, jid, assignee, artifact, dur, msg, ref, requester="conductor"):
    ev = {"ts": now - off, "state": state, "session": "job/%s" % jid, "window": "", "msg": msg,
          "cwd": "", "ntype": "", "source": "runner/%s" % (assignee or "conductor"), "mid": "",
          "last_msg": "", "origin": assignee}
    job = {"requester": requester, "ref": ref}
    if assignee:
        job["assignee"] = {"name": assignee, "fingerprint": "SHA256:demo"}
    if artifact:
        job["artifact"] = artifact
    if dur is not None:
        job["duration_s"] = dur
    ev["job"] = job
    return ev


def _runner(now, off, state, runner, labels, auth, bind, jobs, load, disk):
    fab = {"runner": runner, "labels": labels, "bind": bind, "jobs_running": jobs, "load1": load,
           "disk_free_bytes": disk,
           "agent_auth": {"present": auth != "absent", "state": auth, "source": "credentials-file"}}
    return {"ts": now - off, "state": state, "session": "runner/%s" % runner, "window": "",
            "msg": "", "cwd": "", "ntype": "", "source": "runner/%s" % runner, "mid": "",
            "last_msg": "", "origin": runner, "fab": fab}


def seed(outdir, now=None):
    now = int(time.time()) if now is None else int(now)
    events = [
        _runner(now, 30, "runner-online", "build-vm", {"os": "linux", "cpu": "8"}, "verified-ok", "10.0.0.11", 1, 0.42, int(9.2 * G)),
        _runner(now, 12, "runner-health", "build-vm", {"os": "linux", "cpu": "8"}, "verified-ok", "10.0.0.11", 1, 0.42, int(9.2 * G)),
        _runner(now, 40, "runner-online", "render-box", {"os": "linux", "gpu": "true"}, "verified-ok", "10.0.0.12", 2, 1.73, int(48.6 * G)),
        _runner(now, 15, "runner-health", "render-box", {"os": "linux", "gpu": "true"}, "verified-ok", "10.0.0.12", 2, 1.73, int(48.6 * G)),
        _runner(now, 60, "runner-online", "mac-studio", {"os": "darwin"}, "unverifiable", "10.0.0.9", 0, 0.88, int(211 * G)),
        _runner(now, 20, "runner-health", "mac-studio", {"os": "darwin"}, "unverifiable", "10.0.0.9", 0, 0.88, int(211 * G)),
        _runner(now, 9000, "runner-health", "windows-desk", {"os": "windows", "cpu": "24"}, "verified-ok", "10.0.0.30", 0, 0.05, int(880 * G)),
    ]
    refs = ["7c8f2ad3f1b9", "a4d21e90cc77", "3fb1029ade44", "c8463fc84950", "91aa0b7712de",
            "5540ee1c9a02", "b6083a44f019", "e37ecb229100", "1dcb55aa7731", "65e40e001122",
            "907b50aa33cd", "cdc68f120933", "8134a5cc0011"]
    jobs = [
        (300, "done", "render-4021", "render-box", "render.mp4", 182, "done on render-box in 3m"),
        (280, "done", "build-8837", "build-vm", "dist.tar.gz", 47, "done on build-vm in 47s"),
        (250, "failed", "suite-1122", "build-vm", "report.txt", 12, "3 tests failed - see logs"),
        (120, "running", "transcode-5567", "render-box", "out.mp4", None, "encoding 1080p, 62%"),
        (240, "done", "lint-2093", "build-vm", "lint.json", 8, "done on build-vm in 8s"),
        (200, "done", "deploy-7781", "mac-studio", "", 22, "done on mac-studio in 22s"),
        (190, "failed", "crosscheck-4410", "build-vm", "report.md", 5, "dual mismatch at move 24"),
        (80, "running", "bench-9902", "render-box", "metrics.json", None, "warming up the engine"),
        (150, "done", "docs-1180", "build-vm", "site.zip", 61, "done on build-vm in 1m"),
        (130, "done", "thumbs-6650", "render-box", "thumbs/", 14, "done on render-box in 14s"),
        (100, "done", "package-8890", "mac-studio", "app.dmg", 124, "done on mac-studio in 2m"),
        (45, "queued", "export-3345", None, "export.mov", None, "queued, awaiting a matching runner"),
        (30, "queued", "audit-5540", None, "audit.json", None, "queued, awaiting a matching runner"),
    ]
    for i, (off, state, jid, asg, art, dur, msg) in enumerate(jobs):
        events.append(_job(now, off + 5, "job-queued", jid, asg, art, None, "queued for %s" % (asg or "?"), refs[i]))
        events.append(_job(now, off, "job-%s" % state, jid, asg, art, dur, msg, refs[i]))
    events.sort(key=lambda e: e["ts"])

    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "events.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(json.dumps(e) for e in events) + "\n")
    inv = ("SHA256:demo1 build-vm os=linux,cpu=8,host=10.0.0.11\n"
           "SHA256:demo2 render-box os=linux,gpu=true,host=10.0.0.12\n"
           "SHA256:demo3 mac-studio os=darwin,host=10.0.0.9\n"
           "SHA256:demo4 windows-desk os=windows,cpu=24,host=10.0.0.30\n")
    rp = os.path.join(outdir, "runners")
    with open(rp, "w", encoding="utf-8") as f:
        f.write(inv)
    os.chmod(rp, 0o600)
    return len(events), len(jobs)


if __name__ == "__main__":
    outdir = sys.argv[1] if len(sys.argv) > 1 else "/tmp/fabtui-demo"
    n, j = seed(outdir)
    print("seeded %d events (%d jobs, 4 runners) into %s" % (n, j, outdir))
    print("capture with:  FABRIC_STATE=%s FABRIC_BUS=%s/events.jsonl python3 bin/fab jobs"
          % (outdir, outdir))
