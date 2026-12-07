#!/usr/bin/env python3
"""A server whose window and pane ids repeat per session (psmux) does not merge its sessions in `survey`.

The real Windows run of row 19 (a maintainer): four psmux sessions each had window `@1` and pane `%1`; stem keyed windows by
`#{window_id}` and targeted them with `-t @1`, which psmux resolves in ONE session, so every session read the same
pane text ("working") and "shared a window" with the other three. This test is a model of that server: two or three
sessions, each with `@1`/`%1`, where a BARE id resolves in the first session (the caller's) and a qualified
`=session:index[.pane]` resolves in the named one. It drives the real `_stem.survey` through it.

  * the fix: each session reads its OWN pane, no "shares a window" note, the freeze probe marks only the session that
    really froze, and every capture of a colliding id is a qualified target;
  * the control: with the collision test switched off (the old behaviour) the same server makes both rows read the
    first session's pane, so this test reproduces the report and would have failed before;
  * on a server with unique ids (tmux) every target is the plain id, exactly as before.

usage: psmux_ids_test.py            exit 0 / 1
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bin"))
import _stem as C  # noqa: E402

PANES = os.path.join(os.path.dirname(HERE), "fixtures", "panes")


def text(name):
    with open(os.path.join(PANES, name + ".txt"), encoding="utf-8") as f:
        return f.read()


class Server:
    """sessions: [(name, window_id, pane_id, pane_text)]; one window (index 1, named agent) and one pane (index 0)."""

    def __init__(self, sessions, qualified_only=False):
        self.s = sessions
        self.captured = []

    def resolve(self, target):
        if target.startswith("="):
            sess, _, rest = target[1:].partition(":")
            return next((r for r in self.s if r[0] == sess), None)
        return next((r for r in self.s if target in (r[1], r[2])), None)    # a bare id: the first session with it

    def tmux(self, args, timeout=10):
        if args[:2] == ["list-windows", "-a"]:
            return 0, "".join("%s|1|%s|agent||0\n" % (n, w) for n, w, p, t in self.s)
        if args[:2] == ["list-panes", "-a"]:
            # PANE_FMT order: id session window home cmd harness mindseye claim role pid account created cc_role
            # then the trailing window_index and pane_index
            return 0, "".join("|".join([p, n, w, "", "claude", "", "", "", "", "101", "max", "1700000000", "", "1",
                                        "0"]) + "\n" for n, w, p, t in self.s)
        if args[0] == "capture-pane":
            target = args[args.index("-t") + 1]
            self.captured.append(target)
            row = self.resolve(target)
            return (0, row[3]) if row else (1, "")
        if args[0] == "display-message":
            return 0, "0\n"
        return 1, ""


def run(server, probe=False, **patch):
    saved = (C.tmux, C.ids_collide)
    C.tmux = server.tmux
    for k, v in patch.items():
        setattr(C, k, v)
    try:
        return C.survey(probe=probe, gap=0, rounds=1, sleep=lambda s: None)
    finally:
        C.tmux, C.ids_collide = saved


def main():
    bad = []

    def check(ok, what):
        if not ok:
            bad.append(what)
            print("FAIL  " + what)

    idle, dialog, working = text("prompt-idle-orchard"), text("dialog-trust-folder"), text("working-tool-call")
    # two sessions, both @1 / %1
    srv = Server([("alpha", "@1", "%1", idle), ("beta", "@1", "%1", dialog)])
    rows = {r["session"]: r for r in run(srv)}
    check(rows["alpha"]["pane"] == "prompt-idle" and rows["beta"]["pane"] == "dialog",
          "each session reads its OWN pane: %r" % {k: v["pane"] for k, v in rows.items()})
    check(not any("shares a window" in r["note"] for r in rows.values()), "no session shares a window with another")
    check(all(t.startswith("=") for t in srv.captured), "every capture of a repeating id is qualified: %r" % srv.captured)

    # control: the old behaviour (ids taken at face value) reproduces the report
    srv = Server([("alpha", "@1", "%1", idle), ("beta", "@1", "%1", dialog)])
    old = {r["session"]: r["pane"] for r in run(srv, ids_collide=lambda w, p: False)}
    check(old["alpha"] == old["beta"], "control: without the fix both sessions read the same pane, as reported: %r" % old)

    # three sessions, the freeze probe: only the session whose pane never repaints is stalled
    srv = Server([("alpha", "@1", "%1", idle), ("beta", "@1", "%1", dialog), ("gamma", "@1", "%1", working)])
    rows = {r["session"]: r for r in run(srv, probe=True)}
    check(rows["gamma"]["pane"] == "stalled" and rows["alpha"]["pane"] == "prompt-idle"
          and rows["beta"]["pane"] == "dialog", "freeze probe marks only gamma: %r" % {k: v["pane"] for k, v in rows.items()})

    # tmux: unique ids, so nothing is qualified and every target is the plain id, exactly as before
    srv = Server([("alpha", "@1", "%1", idle), ("beta", "@2", "%2", dialog)])
    rows = {r["session"]: r["pane"] for r in run(srv)}
    check(rows == {"alpha": "prompt-idle", "beta": "dialog"} and sorted(srv.captured) == ["%1", "%2"],
          "unique ids: plain targets %r, rows %r" % (srv.captured, rows))
    check(C.ids_collide([{"session": "a", "id": "@1"}, {"session": "a", "id": "@1"}], []) is False,
          "one session repeating an id is not a collision")
    if bad:
        print("psmux_ids_test: %d failure(s)" % len(bad))
        return 1
    print("psmux_ids_test: ok (repeating @1/%1 across sessions: own pane each, qualified targets, no shared window; "
          "control reproduces the report; unique ids unchanged)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
