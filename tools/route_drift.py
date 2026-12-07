#!/usr/bin/env python3
"""route_drift.py: stemd's served routes against the route table in brainstem/docs/API.md (rubric C1/C3).

    python3 tools/route_drift.py            exit 1 if either side has a (method, path) the other lacks
    python3 tools/route_drift.py --selftest the check, proven against planted faults

Nothing is started. The served routes are read from stemd's SOURCE (the literals and the named route
regexes in Handler.do_GET and do_POST, by stemd's own `served_routes`), and the documented ones from the
table between the `routes:begin` and `routes:end` markers of API.md (stemd's own `documented_routes`).
`stemd --selftest` makes the same comparison inside a much longer run; this is the cheap copy CI runs on
its own, and it names the drift in both directions:

    undocumented  stemd serves it, API.md does not list it
    stale         API.md lists it, stemd does not serve it
"""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEMD = os.path.join(ROOT, "brainstem", "bin", "stemd")
API = os.path.join(ROOT, "brainstem", "docs", "API.md")


def load_stemd():
    sys.path.insert(0, os.path.dirname(STEMD))
    loader = importlib.machinery.SourceFileLoader("stemd_for_route_drift", STEMD)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)          # defines functions; the daemon starts only under __main__
    return mod


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def drift(stemd, src=None, doc=None):
    """(undocumented, stale) as sorted lists of (METHOD, path)."""
    src = read(STEMD) if src is None else src
    doc = read(API) if doc is None else doc
    served, documented = stemd.served_routes(src), stemd.documented_routes(doc)
    return sorted(served - documented), sorted(documented - served)


def report(und, stale):
    for m, p in und:
        print("undocumented: stemd serves %s %s, API.md does not list it" % (m, p))
    for m, p in stale:
        print("stale: API.md lists %s %s, stemd does not serve it" % (m, p))


def selftest(stemd):
    src, doc = read(STEMD), read(API)
    und, stale = drift(stemd, src, doc)
    assert not und and not stale, "the real tree is not clean: %r %r" % (und, stale)
    served = stemd.served_routes(src)
    assert len(served) >= 20, "suspiciously few served routes: %d" % len(served)

    # fault 1: API.md lists a route stemd does not serve
    row = "| `GET /api/ghost-route` | LAN | stable |\n"
    marker = "<!-- routes:end"
    und, stale = drift(stemd, src, doc.replace(marker, row + marker, 1))
    assert stale == [("GET", "/api/ghost-route")] and not und, (und, stale)

    # fault 2: a real route is missing from API.md
    victim = "| `GET /api/ledger` | LAN | stable |\n"
    assert victim in doc
    und, stale = drift(stemd, src, doc.replace(victim, "", 1))
    assert und == [("GET", "/api/ledger")] and not stale, (und, stale)

    # fault 3: stemd serves a route the docs do not know (a literal renamed inside do_GET)
    at = src.index("def do_GET")
    assert '"/api/ledger"' in src[at:]
    renamed = src[:at] + src[at:].replace('"/api/ledger"', '"/api/ledger-renamed"', 1)
    und, stale = drift(stemd, renamed, doc)
    assert ("GET", "/api/ledger-renamed") in und and ("GET", "/api/ledger") in stale, (und, stale)

    # fault 4: the same path under the other method is a different route
    und, stale = drift(stemd, src, doc.replace("`GET /api/ledger`", "`POST /api/ledger`", 1))
    assert ("GET", "/api/ledger") in und and ("POST", "/api/ledger") in stale, (und, stale)
    print("route_drift selftest: ok (%d routes; 4 planted faults caught, both directions)" % len(served))


def main(argv):
    stemd = load_stemd()
    if argv == ["--selftest"]:
        selftest(stemd)
        return 0
    if argv:
        sys.stderr.write(__doc__)
        return 2
    und, stale = drift(stemd)
    n = len(stemd.served_routes(read(STEMD)))
    if und or stale:
        report(und, stale)
        print("route_drift: FAIL (%d undocumented, %d stale of %d served)" % (len(und), len(stale), n))
        return 1
    print("route_drift: ok (%d routes served, all in API.md, none stale)" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
