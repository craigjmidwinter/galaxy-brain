#!/usr/bin/env python3
"""List sessions and open asks from stemd, over its stable routes only (docs/API.md).

Off this machine, set STEMD_TOKEN to the LAN token: it is sent as `Authorization: Bearer` and never printed."""
import json, os, urllib.request

BASE = os.environ.get("STEMD_URL", "http://127.0.0.1:7431")
TOKEN = os.environ.get("STEMD_TOKEN", "")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would copy the Authorization header to wherever a 3xx points: never follow one."""
    def redirect_request(self, *args, **kwargs):
        return None

def get(path):
    req = urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + TOKEN} if TOKEN else {})
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(req, timeout=5) as r:   # a 3xx raises HTTPError
        return json.load(r)

for agent in get("/api/fleet")["agents"]:
    print("session", agent["session"], agent["pane"])
for req in get("/api/requests")["requests"]:
    print("ask", req["id"], req["text"])
# Answering needs a signed body and the respond token: see answer_ask.py in this directory.
