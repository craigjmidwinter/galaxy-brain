#!/usr/bin/env python3
"""brainstem/docs/API.md's claims that are data on both sides, against stemd (and tools/stability.py for the stability labels).

`tools/route_drift.py` already holds the route index against the routes stemd serves. This holds the rest of what a front-end author relies on:

  * the ports (7431, 7432), the narrow-token file names and their 60-a-minute limit, the 64 KiB body limit, the session lifetimes and cookie names;
  * the auth column: the routes the page calls loopback only are the ones stemd gates on the socket peer;
  * the gate status codes the page lists are codes stemd sends;
  * the `GET /api/health` body: the top-level keys the page lists are the keys `handle("health")` returns, with a queue attached;
  * the stability labels: every route the surface gate (tools/stability.py UNSTABLE_ROUTES) marks unstable, the page labels UNSTABLE
    (the page may label MORE routes unstable than the gate does; that gap is reported by the hand-off, not asserted here).
usage: api_md_stemd_test.py            exit 0 / 1
"""
import importlib.machinery
import importlib.util
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BRAINSTEM = os.path.dirname(HERE)
ROOT = os.path.dirname(BRAINSTEM)
os.environ["CC_COCKPIT_STATE"] = tempfile.mkdtemp(prefix="api-md-stemd-test-")
sys.path.insert(0, os.path.join(BRAINSTEM, "bin"))
loader = importlib.machinery.SourceFileLoader("stemd", os.path.join(BRAINSTEM, "bin", "stemd"))
spec = importlib.util.spec_from_loader("stemd", loader)
stemd = importlib.util.module_from_spec(spec)
sys.modules["stemd"] = stemd
loader.exec_module(stemd)

with open(os.path.join(BRAINSTEM, "docs", "API.md"), encoding="utf-8") as f:
    DOC = f.read()
with open(os.path.join(BRAINSTEM, "bin", "stemd"), encoding="utf-8") as f:
    SRC = f.read()

fails = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ports
check("the HTTP port the page names is stemd's", stemd.HTTP_PORT == 7431 and "**:7431**" in DOC, stemd.HTTP_PORT)
check("the https port the page names is stemd's", stemd.HTTPS_PORT == 7432 and "**:7432**" in DOC, stemd.HTTPS_PORT)

# narrow tokens
doc_tokens = set(re.findall(r"`((?:[a-z]+-)+token)`", DOC[DOC.index("a **narrow token**"):DOC.index("Otherwise **401**")]))
code_tokens = {stemd.BOARD_READ_TOKEN_FILE} | set(stemd.NARROW_TOKENS)
check("the narrow-token file names on the page are exactly stemd's", doc_tokens == code_tokens, (sorted(doc_tokens), sorted(code_tokens)))
check("the narrow-token limit is 60 a minute, as the page says", stemd.NARROW_RATE == 60 and "limited to\n     60 requests a minute" in DOC, stemd.NARROW_RATE)

# bodies and sessions
check("a body over 64 KiB is refused: the limit on the page is MAX_BODY", stemd.MAX_BODY == 64 * 1024 and "a body over 64 KiB is **413**" in DOC.replace("\n   ", " "))
check("browser sessions: 7 days absolute, 24 h idle, as the page says",
      stemd.SESSION_MAX_AGE == 7 * 24 * 3600 and stemd.SESSION_IDLE == 24 * 3600 and "7 days absolute, 24 h idle" in DOC.replace("\n     ", " "))
check("the cookie names on the page are stemd's",
      all(("`%s`" % c) in DOC for c in (stemd.SESSION_COOKIE, stemd.SESSION_COOKIE_TLS, stemd.LEGACY_COOKIE)),
      (stemd.SESSION_COOKIE, stemd.SESSION_COOKIE_TLS, stemd.LEGACY_COOKIE))

# the auth column
loopback_only = sorted(re.findall(r"(?m)^\| `POST (/api/[a-z]+)` \| loopback only", DOC))
gated = re.search(r'if path in \("(/api/press)", "(/api/type)"\) and not self\._from_loopback\(\)', SRC)
check("the routes the page calls loopback only are the pair stemd refuses off the socket peer",
      gated is not None and loopback_only == sorted(gated.groups()), (loopback_only, gated and gated.groups()))

# gate status codes
gate_section = DOC[DOC.index("## Gates on every request"):DOC.index("Every response body is JSON")]
for code in sorted(set(re.findall(r"\*\*(\d{3})\*\*", gate_section))):
    check("the gate code %s the page lists is a status stemd sends" % code, re.search(r"\b%s\b" % code, SRC) is not None)

# the health body, top level
block = DOC[DOC.index("Response **200**:"):]
block = block[block.index("```") + 3:]
block = block[:block.index("```")]
body = block.strip()
depth, cur, items = 0, "", []
for ch in body[1:-1]:                                  # the one {...}; split it at its top-level commas
    if ch in "{[(":
        depth += 1
    if ch in "}])":
        depth -= 1
    if ch == "," and depth == 0:
        items.append(cur)
        cur = ""
    else:
        cur += ch
items.append(cur)
documented = [re.match(r"\s*([a-z_]+)", it).group(1) for it in items if it.strip()]
fleet = stemd.Fleet()
queues = stemd.Queues(fleet, gap=0, boot=0, tag="apimd")
served = set(stemd.handle("health", {}, fleet, queues=queues))
check("the page's body reads as a list of top-level keys", len(documented) >= 25 and len(set(documented)) == len(documented), documented)
check("every top-level health key the server returns is on the page", not (served - set(documented)), sorted(served - set(documented)))
check("every top-level health key the page lists is one the server returns (a queue attached)", not (set(documented) - served), sorted(set(documented) - served))

# the stability labels against the surface gate
sys.path.insert(0, os.path.join(ROOT, "tools"))
import stability  # noqa: E402
rows = re.findall(r"(?m)^\| `(GET|POST) ([^`]+)` \| [^|]+ \| ([^|]+) \|", DOC)
labelled = {(m, p): c for m, p, c in rows}
check("the index has the rows this check reads", len(labelled) >= 30, len(labelled))
missing = [(m, p) for (m, p), c in labelled.items() if stability.is_unstable(p.replace("<x>", "x")) and "UNSTABLE" not in c]
check("every route the surface gate marks unstable is labelled UNSTABLE on the page", not missing, missing)
nonunstable = [(m, p) for (m, p), c in labelled.items() if "UNSTABLE" not in c and not c.strip().startswith("stable")]
check("every other route is labelled stable", not nonunstable, nonunstable)

print("api_md_stemd_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
