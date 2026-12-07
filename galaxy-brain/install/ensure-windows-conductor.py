"""Ensure the native Windows conductor exists without disturbing a live pane."""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from galaxybrain import sessions  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--runner", default=os.environ.get("GB_RUNNER_NAME") or
                    os.environ.get("COMPUTERNAME", "windows").lower())
    ap.add_argument("--name", default="conductor")
    ap.add_argument("--cwd", default=os.path.expanduser("~"))
    ap.add_argument("--codex", default=os.path.expanduser(r"~\.local\bin\codex.cmd"))
    # The conductor is unattended: nobody sits at it to answer an approval prompt,
    # so a sandboxed, approval-gated codex stalls on its first tool call. The operator's
    # standing choice is YOLO (2026-09-15); --approvals restores the gated default.
    ap.add_argument("--approvals", action="store_true",
                    help="run codex with its default approvals and sandbox instead of YOLO")
    ap.add_argument("--quiet-if-live", action="store_true")
    args = ap.parse_args(argv)

    os.environ["GB_SESSION_BACKEND"] = "tmux"
    for rec in sessions.list_sessions():
        if rec.get("name") == args.name and rec.get("live"):
            if not args.quiet_if_live:
                print("conductor already live: pane %s session %s" %
                      (rec.get("pane_id", "?"), rec.get("name", "?")))
            return 0

    command = [args.codex]
    if not args.approvals:
        command.append("--dangerously-bypass-approvals-and-sandbox")
    command.append("--no-alt-screen")
    spec = {
        "kind": "pinned",
        "command": command,
        "cwd": args.cwd,
        "labels": {"role": "conductor"},
        "needs": [],
        "harness": "codex",
    }
    rec = sessions.create(args.runner, args.name, spec)
    print("conductor started: pane %s session %s" %
          (rec.get("pane_id", "?"), rec.get("name", "?")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
