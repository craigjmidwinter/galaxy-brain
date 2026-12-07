# M7 acceptance probe (a maintainer's ruling, 2026-09-28: the predicted-hash shape).
# Writes EXACTLY b"agents=<n> <sorted,sessions>\n" (binary, LF) to fleetcount.txt, so the
# bus's artifact_sha256 pins the count, the names, their order and the line ending.
# Exit 0 only if the sessions equal EXPECTED; 1 on any difference (the artifact is
# still written, so the ACTUAL hash lands on the bus: a mismatch is evidence of HOW
# the fleet differed, not a dead end); 255 if stemd could not be read at all.
# Metadata only. CRLF would hash differently (a text-mode diagnostic on Windows).
import json, sys, time, urllib.request
EXPECTED = ["conductor-yolo", "eye"]
def fleet():
    try:
        with urllib.request.urlopen('http://127.0.0.1:7431/api/fleet', timeout=5) as r:
            return json.loads(r.read().decode('utf-8', 'replace'))
    except Exception:
        return None
f = None
for _ in range(6):
    f = fleet()
    if isinstance(f, dict) and f.get('surveys'):
        break
    time.sleep(5)
if not isinstance(f, dict):
    open('fleetcount.txt', 'wb').write(b"unreachable\n")
    sys.exit(255)
names = sorted(a.get('session') or '' for a in f.get('agents', []))
line = ("agents=%d %s\n" % (len(names), ",".join(names))).encode('utf-8')
open('fleetcount.txt', 'wb').write(line)
sys.exit(0 if names == sorted(EXPECTED) else 1)
