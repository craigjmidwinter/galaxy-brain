#!/usr/bin/env python3
"""A minimal live front-end: follow stemd's GET /events (Server-Sent Events, docs/API.md) and print
one line per bus event: its state, its session, and the first 60 characters of its text.

    STEMD_URL=http://127.0.0.1:7431 [STEMD_TOKEN=<the LAN token>] python3 live_feed.py

Off this machine stemd needs the LAN token (`stemd --lan-token` prints it on the machine that runs
stemd). It is read from STEMD_TOKEN and sent only as `Authorization: Bearer`; never on the command line
and never printed. It reconnects with Last-Event-ID (the `id` of the last event it printed), so a
dropped stream resumes with no gap and no repeat, backing off 1, 2, 4 ... 30 s while stemd is away.
A refusal (401, 403) is final: retrying cannot fix a wrong token. A redirect is never followed
(it would carry the token to another host) and is final too. Exit: 1 refused, 130 on Ctrl-C.
"""
import json, os, socket, sys, time, urllib.error, urllib.request

BASE = os.environ.get("STEMD_URL", "http://127.0.0.1:7431").rstrip("/")
TOKEN = os.environ.get("STEMD_TOKEN", "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would copy the Authorization header to wherever a 3xx points: never follow one."""
    def redirect_request(self, *args, **kwargs):
        return None


def follow(last_id):
    """Read one connection to its end. Returns the id of the last event seen."""
    headers = {"Accept": "text/event-stream"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    if last_id is not None:
        headers["Last-Event-ID"] = last_id
    req = urllib.request.Request(BASE + "/events", headers=headers)
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(req, timeout=45) as stream:   # stemd sends a keepalive every 15 s
        print("following %s/events" % BASE, file=sys.stderr, flush=True)
        frame = {}
        for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line and not line.startswith(":"):              # ":" lines are comments (open, keepalive)
                key, _, value = line.partition(":")
                frame[key] = value[1:] if value.startswith(" ") else value
                continue
            if frame.get("event") == "resync":                 # too far behind: stemd restarted near the end
                print("resync", frame.get("data", ""), flush=True)
            elif "data" in frame:
                ev = json.loads(frame["data"])
                text = " ".join(str(ev.get("msg") or ev.get("last_msg") or "").split())[:60]
                print(ev.get("state", "?"), ev.get("session", "-"), text, flush=True)
            last_id = frame.get("id", last_id)
            frame = {}
    return last_id


def main():
    last_id, delay = None, 1
    while True:
        try:
            last_id = follow(last_id)
            delay = 1                                          # a clean end: reconnect at once
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                print("refused: %d (set STEMD_TOKEN to the LAN token)" % e.code, file=sys.stderr)
                return 1
            if 300 <= e.code < 400:                            # stemd never redirects: not following keeps the token here
                print("refused to follow a %d redirect (the token is not sent on)" % e.code, file=sys.stderr)
                return 1
            print("stemd answered %d; retrying in %ds" % (e.code, delay), file=sys.stderr)
        except (OSError, socket.timeout, ValueError) as e:    # down, reset, timed out, or a torn frame
            print("disconnected (%s); retrying in %ds" % (type(e).__name__, delay), file=sys.stderr)
        else:
            continue
        time.sleep(delay)
        delay = min(delay * 2, 30)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
