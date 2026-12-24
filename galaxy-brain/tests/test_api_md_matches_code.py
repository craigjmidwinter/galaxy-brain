"""docs/API.md's mechanically checkable claims against galaxybrain/api.py (and transport.py for the two bus headers).

Not every sentence of a 1,400-line page can be a test; these are the ones that are data on both sides, so a drift is a failure here and not a surprise to a client author:

  * the routes: every path the page gives a `### GET ...` heading is in ROUTES, and every ROUTES path has one;
  * the `X-Fabric-*` response headers: the table's set is exactly the set the server sends, and the page's "eleven" is the table's size;
  * the health body: the field table is the payload health_payload builds, and the anonymous body is its four keys;
  * the runner-role 403: the routes the page says a runner credential may call are RUNNER_PATHS, and the anonymous route is ANONYMOUS_PATHS;
  * the counts: the legacy-token route list and the route total, as the page states them;
  * the limits: keepalive, stream poll, ring sizes, job-body and inline-argv caps, screen rate limits, against their constants;
  * the status codes: every code in the "Status code summary" table is produced by api.py, and every code the page says no route returns is not;
  * the counts written elsewhere: CONTRACT §16.24's header count and api.py's own docstring/comment route counts, which went stale
    while the page was right (W3 finding, 2026-12-06).
"""
import os
import re
import unittest

from galaxybrain import api, screen, sessions, spec, transport

HERE = os.path.dirname(os.path.abspath(__file__))
DOC = os.path.join(os.path.dirname(HERE), "docs", "API.md")
SRC = os.path.join(os.path.dirname(HERE), "galaxybrain", "api.py")


def doc():
    with open(DOC, encoding="utf-8") as f:
        return f.read()


def sent_headers():
    """The `X-Fabric-*` headers api.py sends: its string literals plus the two bus headers it takes from transport."""
    with open(SRC, encoding="utf-8") as f:
        src = f.read()
    sent = set(re.findall(r'"(X-Fabric-[A-Za-z-]+)"', src))
    if "transport.OFFSET_HEADER" in src:
        sent.add(transport.OFFSET_HEADER)
    if "transport.GENERATION_HEADER" in src:
        sent.add(transport.GENERATION_HEADER)
    return sent


def section(text, start, end=None):
    i = text.index(start)
    j = text.index(end, i + len(start)) if end else len(text)
    return text[i:j]


class ApiMdMatchesCode(unittest.TestCase):

    def test_every_routed_path_has_a_heading_and_every_heading_is_routed(self):
        headings = set(re.findall(r"(?m)^#{2,4} `GET (/[^` ]*)`", doc()))
        # the health route's heading is "## 5. `GET /api/health`" (numbered), so read both shapes
        headings |= set(re.findall(r"(?m)^#{2,4} \d+\. `GET (/[^` ]*)`", doc()))
        routed = {r.path for r in api.ROUTES}
        self.assertEqual(sorted(routed), sorted(headings), "API.md headings and api.ROUTES differ")

    def test_the_x_fabric_headers_table_is_what_the_server_sends(self):
        table = section(doc(), "### The eleven `X-Fabric-*` headers", "CONTRACT §16.24")
        documented = set(re.findall(r"(?m)^\| `(X-Fabric-[A-Za-z-]+)` \|", table))
        sent = sent_headers()
        self.assertEqual(sorted(sent), sorted(documented), "the headers api.py sends and the page's table differ")
        self.assertEqual(11, len(documented), "the heading says eleven")
        self.assertIn("The eleven `X-Fabric-*` headers", doc())

    def test_the_health_body_table_is_the_payload_the_server_builds(self):
        text = doc()
        table = section(text, "### Body, field by field", "### Real capture")
        documented = set(re.findall(r"(?m)^\| `([a-z_]+)` \|", table))
        with open(SRC, encoding="utf-8") as f:
            src = f.read()
        body = section(src, "def health_payload(ctx):", "return payload")
        built = set(re.findall(r'(?m)^        "([a-z_]+)":', body))
        self.assertEqual(sorted(built), sorted(documented), "the health body api.py builds and the page's field table differ")
        # the anonymous body: exactly the four keys §3 says, and the constant the code gates on
        self.assertEqual(["methods", "ok", "routes", "version"], sorted(api.anonymous_health_payload()))
        self.assertEqual({"ok", "version", "methods", "routes"}, set(api.ANONYMOUS_HEALTH_KEYS))
        self.assertIn("carries **only** `ok`, `version`, `methods` and `routes`", text)

    def test_the_runner_and_anonymous_route_claims(self):
        text = doc()
        row = next(l for l in text.splitlines() if l.startswith("| `403` |"))
        for path in api.RUNNER_PATHS:
            self.assertIn(path.split("<")[0].rstrip("/"), row,
                          "the 403 row does not name %s, which RUNNER_PATHS lets a runner credential call" % path)
        self.assertEqual(("/api/health",), api.ANONYMOUS_PATHS)

    def test_the_legacy_token_and_route_counts(self):
        text = doc()
        legacy = [r.path for r in api.ROUTES if r.legacy]
        self.assertEqual(9, len(legacy))
        self.assertIn("on the nine routes on the legacy list", text)
        self.assertNotIn("job-bodies", " ".join(legacy))
        self.assertEqual(11, len(api.ROUTES))
        self.assertIn("the runner's eleven\nGETs", text)

    def test_the_limits_the_page_states_are_the_code_constants(self):
        text = doc()
        self.assertEqual(15, api.KEEPALIVE_S)
        self.assertIn("Every 15 s of silence yields `: keepalive`", text)
        self.assertEqual(0.25, api.STREAM_POLL_S)
        self.assertIn("polled every 0.25 s", text)
        self.assertEqual((256 * 1024, 192 * 1024), (sessions.RING_BYTES, sessions.RING_KEEP_BYTES))
        self.assertIn("256 KiB high-water, trimmed to 192 KiB", text)
        self.assertEqual(1 << 20, spec.JOB_BODY_MAX_BYTES)
        self.assertIn("at most 1 MiB. The runner reads\n  at most 1 MiB + 1", text)
        self.assertEqual(4096, spec.ARGV_INLINE_MAX)
        self.assertIn("over 4096 bytes of canonical JSON", text)
        self.assertEqual((256 * 1024, 1.0, 10, 2), (screen.SCREEN_MAX_BYTES, screen.PER_CLIENT_S, screen.GLOBAL_PER_S, screen.MAX_INFLIGHT))
        self.assertIn("`text` is at most 256 KiB JSON-encoded", text)
        self.assertIn("One capture per caller per session per second, at most 10 captures a\n  second across the daemon and at most 2 in flight", text)

    def test_the_status_codes(self):
        text = doc()
        table = section(text, "## 10. Status code summary", "No route returns")
        documented = set(re.findall(r"(?m)^\| `(\d{3})` \|", table))
        with open(SRC, encoding="utf-8") as f:
            src = f.read()
        produced = set(re.findall(r"\b([2345]\d\d)\b", src))
        self.assertEqual([], sorted(c for c in documented if c not in produced),
                         "a documented status code api.py never mentions")
        never = re.findall(r"`(\d{3})`", section(text, "No route returns", "---"))
        self.assertEqual([], sorted(c for c in never if c in produced and c != "429"),
                         "the page says no route returns this code, and api.py mentions it")


    def test_the_counts_outside_the_page(self):
        words = {8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}
        with open(os.path.join(os.path.dirname(HERE), "docs", "CONTRACT.md"), encoding="utf-8") as f:
            contract = f.read()
        item = section(contract, "24. **Response body schemas", "25. ")
        # derived from what api.py sends, never a literal: a twelfth header must fail here too (Daisy F1)
        self.assertIn("the *%s* `X-Fabric-*` headers" % words[len(sent_headers())], item, "CONTRACT §16.24's header count")
        with open(SRC, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("HTTP surface — %s routes" % words[len(api.ROUTES)], src.splitlines()[0])
        self.assertIn("#: The %s paths CONTRACT §10.1 fixes." % words[len(api.CONTRACT_PATHS)], src)
        stated = re.findall(r"\b(eight|nine|ten|eleven|twelve) (?:routes|paths)\b", src)
        self.assertEqual({words[len(api.ROUTES)]}, set(stated), "a route count in api.py that is not len(ROUTES)")


if __name__ == "__main__":
    unittest.main()
