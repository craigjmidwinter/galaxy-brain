#!/usr/bin/env python3
"""_stem.session_target: the one resolver every sender and reader goes through (katra: option C), tested on a model of
a server whose window and pane ids REPEAT per session (psmux) and on one whose ids are unique (tmux).

The model: a bare id (`@1`, `%1`) resolves in the FIRST session that has it (psmux resolves a bare id in the caller's
session); a qualified `=SESSION:INDEX[.PANE]` resolves in the named session. It records every capture-pane and
send-keys with the target it was given AND the session that received it, so "landed in the right session" is read off
the model, not assumed.

  * tmux (ids unique): the target IS the raw id, exactly agent_target's answer, for every session;
  * psmux (ids repeat): the target is `=SESSION:INDEX.PANE`, the raw id is still returned for events, a capture through
    it reads the NAMED session's pane and a key pressed through it lands in the NAMED session only;
  * the CONTROL: the same press through the raw id lands in the wrong session, which is the bug this resolver exists for;
  * a missing session, no server, or an older fixture with no indexes degrade to None / the raw id, never a guess.

usage: session_target_test.py            exit 0 / 1
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bin"))
os.environ["CC_COCKPIT_STATE"] = tempfile.mkdtemp(prefix="session-target-test-")
import _stem as C  # noqa: E402


class Server:
    """sessions: [(name, window_id, pane_id, text)], each with one window (index 1) and one pane (index 0)."""

    def __init__(self, sessions, indexes=True):
        self.s, self.indexes = sessions, indexes
        self.log = []                  # (verb, target, received_by_session)

    def resolve(self, target):
        if target.startswith("="):
            sess = target[1:].partition(":")[0]
            return next((r for r in self.s if r[0] == sess), None)
        return next((r for r in self.s if target in (r[1], r[2])), None)       # a bare id: the first session with it

    def tmux(self, args, timeout=10):
        if args[:2] == ["list-windows", "-a"]:
            return 0, "".join("%s|1|%s|agent||0\n" % (n, w) for n, w, p, t in self.s)
        if args[:2] == ["list-panes", "-a"]:
            tail = ["1", "0"] if self.indexes else []
            return 0, "".join("|".join([p, n, w, "", "claude", "", "", "", "", "101", "max", "1700000000", ""] + tail)
                              + "\n" for n, w, p, t in self.s)
        if args[0] in ("capture-pane", "send-keys"):
            target = args[args.index("-t") + 1]
            row = self.resolve(target)
            self.log.append((args[0], target, row[0] if row else None))
            if not row:
                return 1, ""
            return (0, row[3]) if args[0] == "capture-pane" else (0, "")
        return 0, ""


def with_server(srv, fn):
    saved = C.tmux
    C.tmux = srv.tmux
    try:
        return fn()
    finally:
        C.tmux = saved


def main():
    bad = []

    def check(ok, what):
        if not ok:
            bad.append(what)
            print("FAIL  " + what)

    # tmux: unique ids. The target is the raw id for every session: nothing changes.
    srv = Server([("alpha", "@1", "%1", "ALPHA PANE"), ("beta", "@2", "%2", "BETA PANE")])
    got = with_server(srv, lambda: {n: C.session_target(n) for n in ("alpha", "beta")})
    plain = with_server(srv, lambda: {n: C.agent_target(n) for n in ("alpha", "beta")})
    check(all(got[n] == (plain[n], plain[n]) for n in got) and plain["alpha"] and plain["beta"],
          "unique ids: session_target is (agent_target, agent_target): %r vs %r" % (got, plain))

    # psmux: ids repeat. Qualified target, raw id kept, capture and key land in the NAMED session.
    srv = Server([("alpha", "@1", "%1", "ALPHA PANE"), ("beta", "@1", "%1", "BETA PANE")])
    t_alpha = with_server(srv, lambda: C.session_target("alpha"))
    t_beta = with_server(srv, lambda: C.session_target("beta"))
    check(t_alpha == ("=alpha:1.0", "%1") and t_beta == ("=beta:1.0", "%1"),
          "repeating ids: qualified target, raw id kept: %r %r" % (t_alpha, t_beta))
    check(with_server(srv, lambda: C.capture(t_beta[0], 5)) == ["BETA PANE"], "a capture through the target reads beta's pane")
    check(with_server(srv, lambda: C.capture(t_alpha[0], 5)) == ["ALPHA PANE"], "...and alpha's through alpha's")
    srv.log.clear()
    ok, _why = with_server(srv, lambda: C.press_key(t_beta[0], "1"))
    check(ok and srv.log == [("send-keys", "=beta:1.0", "beta")], "a key pressed through the target lands in beta ONLY: %r" % srv.log)
    # THE CONTROL: the same press through the RAW id lands in the wrong session
    srv.log.clear()
    with_server(srv, lambda: C.press_key(t_beta[0].replace("=beta:1.0", "%1"), "1"))
    check(srv.log == [("send-keys", "%1", "alpha")],
          "control: the raw id %%1 meant for beta lands in alpha, the bug the resolver exists for: %r" % srv.log)

    # degrade, never guess
    check(with_server(srv, lambda: C.session_target("nosuch")) == (None, None), "an unknown session is (None, None)")
    check(C.session_target("alpha", wins=[], panes=[]) == (None, None), "no server is (None, None)")
    old = Server([("alpha", "@1", "%1", "A"), ("beta", "@1", "%1", "B")], indexes=False)
    t = with_server(old, lambda: C.session_target("beta"))
    check(t == ("%1", "%1"), "an older fixture with no indexes keeps the raw id, never a guessed index: %r" % (t,))
    # the shared reads are used, not repeated
    srv2 = Server([("alpha", "@1", "%1", "A"), ("beta", "@1", "%1", "B")])
    wins, panes = with_server(srv2, lambda: (C.list_windows(), C.list_panes()))
    n_before = len(srv2.log)
    t = C.session_target("beta", wins, panes)       # no tmux patched: must not call tmux at all
    check(t == ("=beta:1.0", "%1") and len(srv2.log) == n_before, "given wins and panes, no tmux is run: %r" % (t,))
    coll_w = [{"session": "a", "id": "@1"}, {"session": "b", "id": "@1"}]
    uniq_w = [{"session": "a", "id": "@1"}, {"session": "b", "id": "@2"}]
    # session_scope: a session sees only its own rows where ids repeat, the very same lists everywhere else
    w_s, p_s = C.session_scope("b", coll_w, [{"session": "a", "id": "%1", "window": "@1"},
                                              {"session": "b", "id": "%1", "window": "@1"}])
    check([w["session"] for w in w_s] == ["b"] and [p["session"] for p in p_s] == ["b"], "session_scope keeps only its own rows")
    check(C.session_scope("b", uniq_w, [])[0] is uniq_w, "session_scope returns the same list object on unique ids")
    # window_qualified / proven_target: strict on the forms. A real psmux was seen to route =S:I and =S:I.P right (typed
    # keys too) and a bare id wrong; nothing else counts.
    forms = {"=alpha:1": (True, True), "=alpha:12": (True, True), "=alpha:1.0": (False, True), "=alpha:1.12": (False, True),
             "=a-b_c:3": (True, True), "@4": (False, False), "%1": (False, False), "": (False, False),
             "=alpha": (False, False), "=alpha:": (False, False), "=alpha:x": (False, False), "=alpha:1.": (False, False),
             "alpha:1": (False, False), "=alpha:1.0.0": (False, False), "=alpha:1\n": (False, False), None: (False, False)}
    for form, (win, proven) in forms.items():
        check(C.window_qualified(form) is win and C.proven_target(form) is proven,
              "forms: %r should be window=%s proven=%s" % (form, win, proven))
    # WHICH CASE FALLS BACK TO THE WINDOW FORM (brainstem's note on the lifts): session_target returns the PANE form
    # =S:I.P whenever agent_target can NAME the agent pane (a pane whose foreground reads as claude). It returns the
    # WINDOW form =S:I only when it cannot (an agent run under a shell: no pane reads as claude), and a window form
    # types into the window's ACTIVE pane, so ambiguous_window() says when that window has more than one pane.
    class Rows(Server):
        def __init__(self, cmd, extra_panes=0):
            Server.__init__(self, [("alpha", "@1", "%1", "A"), ("beta", "@1", "%1", "B")])
            self.cmd, self.extra = cmd, extra_panes

        def tmux(self, args, timeout=10):
            if args[:2] == ["list-panes", "-a"]:
                rows = []
                for n, w, p_, t in self.s:
                    rows.append("|".join([p_, n, w, "", self.cmd, "", "", "", "", "101", "max", "1700000000", "", "1", "0"]))
                    for k_ in range(self.extra if n == "alpha" else 0):
                        rows.append("|".join(["%%%d" % (7 + k_), n, w, "", self.cmd, "", "", "", "", "102", "max",
                                              "1700000000", "", "1", str(k_ + 1)]))
                return 0, "\n".join(rows) + "\n"
            return Server.tmux(self, args, timeout)
    named = Rows("claude")
    t_named = with_server(named, lambda: C.session_target("alpha"))
    check(t_named[0] == "=alpha:1.0" and C.window_qualified(t_named[0]) is False and C.proven_target(t_named[0]),
          "the agent pane is NAMED (claude in a pane): the PANE form =alpha:1.0, %r" % (t_named,))
    shell = Rows("bash")
    t_shell = with_server(shell, lambda: C.session_target("alpha"))
    pn = with_server(shell, lambda: C.list_panes())
    check(t_shell[0] == "=alpha:1" and C.window_qualified(t_shell[0]),
          "NO pane reads as claude (an agent under a shell): the fallback is the WINDOW form =alpha:1, %r" % (t_shell,))
    check(C.ambiguous_window(t_shell[0], "alpha", pn) is False, "a one-pane window is not ambiguous")
    multi = Rows("bash", extra_panes=1)
    t_multi = with_server(multi, lambda: C.session_target("alpha"))
    pm = with_server(multi, lambda: C.list_panes())
    check(t_multi[0] == "=alpha:1" and C.ambiguous_window(t_multi[0], "alpha", pm) is True,
          "the fallback window form of a window with TWO panes is ambiguous: a sender must not type there: %r" % (t_multi,))
    check(C.ambiguous_window("=alpha:1.0", "alpha", pm) is False and C.ambiguous_window("%1", "alpha", pm) is False,
          "ambiguous_window is only about the window form")
    if bad:
        print("session_target_test: %d failure(s)" % len(bad))
        return 1
    print("session_target_test: ok (unique ids unchanged; repeating ids resolve to =SESSION:INDEX.PANE and land in the "
          "named session; the raw id is shown to land in the wrong one)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
