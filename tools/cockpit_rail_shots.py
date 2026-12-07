#!/usr/bin/env python3
"""cockpit_rail_shots.py: the cockpit rail's order, photographed on a NEUTRAL fixture (no real session, host or person).

    python3 tools/cockpit_rail_shots.py [OUTDIR]       default: brainstem/docs/img

Serves brainstem/web/ on a loopback port, answers every /api route the page reads from a fixture built here (so no stemd runs),
and writes cockpit-rail-desktop.png (Parked closed, the default), cockpit-rail-desktop-parked-open.png and cockpit-rail-phone.png. Needs `playwright` and its chromium (pip install playwright;
playwright install chromium): a documentation tool, not part of CI. The fixture is the order's whole story: two pinned lanes,
two that need you (a dialog, an open ask), two working, three idle by recency, and a Parked group (a snoozed lane, and an idle
one over 24 h); the Parked group is shown closed (the default) and the phone shot is the same page at 390 px.
"""
import functools
import http.server
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(os.path.dirname(HERE), "brainstem", "web")


def fixture(now):
    def row(name, pane, ago, **kw):
        r = {"id": name, "session": name, "window": "@1", "cc_state": "", "activity": now - ago, "pane": pane, "note": "",
             "why": "", "harness": "claude", "viewer": False, "seen_at": now, "pane_id": "%1", "pane_pid": "1", "created": "",
             "quiet_for": None, "last_turn": now - ago, "snoozed": None, "pinned": False}
        r.update(kw)
        return r
    agents = [
        row("release-lane", "working", 20, pinned=True), row("docs-lane", "prompt-idle", 2 * 3600, pinned=True),
        row("api-lane", "dialog", 600), row("infra-lane", "prompt-idle", 3 * 3600),
        row("build-lane", "working", 45), row("test-lane", "working", 7 * 60),
        row("ui-lane", "prompt-idle", 3 * 3600 + 120), row("data-lane", "prompt-idle", 20 * 3600),
        row("ops-lane", "prompt-idle", 5400),
        row("legacy-lane", "prompt-idle", 2 * 86400, snoozed={"project": "legacy", "since": now - 2 * 86400}), row("scratch-lane", "prompt-idle", 3 * 86400),
        row("conductor", "working", 5),
    ]
    empty = ["api-lane", "docs-lane", "data-lane", "scratch-lane", "ui-lane", "legacy-lane", "infra-lane"]
    plans = [{"session": a["session"], "goal": "", "on_deck": [] if a["session"] in empty else ["a task"], "notes": "",
              "autonomy": "watch"} for a in agents]
    return {
        "/api/fleet": {"agents": agents, "stale": 1.0, "surveys": 9},
        "/api/plans": {"plans": plans},
        "/api/bus": {"unconsumed": 0, "behind": 0, "watching": True, "watch_every": 10},
        "/api/work": {"work": []},
        "/api/asks": {"available": True, "asks": [{"id": "20990101-aaaaaa", "project": "infra-lane", "state": "ask-opened",
                                                   "text": "Approve the example change?", "opened": now - 600}]},
        "/api/board": {"available": True, "pins": [], "decisions": [], "answers": []},
        "/api/federation": {"self": "this machine", "runners": []},
        "/api/queue": {"queue": []},
    }


def main(argv):
    out = os.path.abspath(argv[0] if argv else os.path.join(os.path.dirname(HERE), "brainstem", "docs", "img"))
    os.makedirs(out, exist_ok=True)
    from playwright.sync_api import sync_playwright
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=WEB)
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    fx = fixture(int(time.time()))

    def route(r):
        path = r.request.url[len(base):].split("?")[0]
        if path == "/events":
            return r.fulfill(status=200, headers={"content-type": "text/event-stream"}, body=": open\n\n")
        body = fx.get(path, {})
        return r.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(body))
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        for name, vp, mobile in (("desktop", {"width": 1280, "height": 860}, False), ("phone", {"width": 390, "height": 844}, True)):
            ctx = br.new_context(viewport=vp, device_scale_factor=2 if mobile else 1, is_mobile=mobile, has_touch=mobile)
            page = ctx.new_page()
            page.route(base + "/api/**", route)
            page.route(base + "/events", route)
            page.goto(base + "/ui/index.html")
            page.wait_for_selector(".srow", state="attached", timeout=15000)
            page.wait_for_timeout(500)
            if mobile:                                      # on a phone the rail is the Fleet tab
                page.click('button[data-tab="fleet"]')
                page.wait_for_timeout(300)
            dest = os.path.join(out, "cockpit-rail-%s.png" % name)
            page.screenshot(path=dest)
            print("wrote", dest, "rows:", " > ".join(t.strip() for t in page.eval_on_selector_all(".srow .nm", "e => e.map(x => x.textContent)")))
            if not mobile:                                  # the same rail with the Parked group opened
                page.click("button.quiet-n:has-text('parked')")
                page.wait_for_timeout(300)
                dest = os.path.join(out, "cockpit-rail-desktop-parked-open.png")
                page.screenshot(path=dest)
                print("wrote", dest)
            ctx.close()
        br.close()
    srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
