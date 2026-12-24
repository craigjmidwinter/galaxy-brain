#!/usr/bin/env python3
"""route_drift.py: stemd's served routes against the route table in brainstem/docs/API.md (rubric C1/C3).

    python3 tools/route_drift.py            exit 1 if either side has a (method, path) the other lacks
    python3 tools/route_drift.py --selftest the check, proven against planted faults

Nothing is started. The served routes are read from stemd's SOURCE (the literals and the named route
regexes in Handler.do_GET and do_POST, by stemd's own `served_routes`, plus every route an eye door
may serve, from `eye_routes`), and the documented ones from the
table between the `routes:begin` and `routes:end` markers of API.md (stemd's own `documented_routes`).
`stemd --selftest` makes the same comparison inside a much longer run; this is the cheap copy CI runs on
its own, and it names the drift in both directions:

    undocumented  stemd serves it, API.md does not list it
    stale         API.md lists it, stemd does not serve it

It also holds brainstem/docs/OPERATOR-SURFACE.md, the client interface page (operator-surface story
D-01), to two rules:

    unserved      the page names a route stemd does not serve. A route is any backticked `/api/...`,
                  `/health` or `/events`, with or without a method in front; with a method the
                  (METHOD, path) pair must be served, without one the path under any method
    product       the page names the hosted surface ("overview", any case) anywhere: the page ships
                  publicly, and public docs never name the hosted offering (D-01 grade, R-1)
"""
import importlib.machinery
import importlib.util
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEMD = os.path.join(ROOT, "brainstem", "bin", "stemd")
API = os.path.join(ROOT, "brainstem", "docs", "API.md")
SURFACE = os.path.join(ROOT, "brainstem", "docs", "OPERATOR-SURFACE.md")
_NAMED = re.compile(r"`(?:(GET|POST|PUT|PATCH|DELETE|HEAD) )?(/(?:api/[^`\s?#]*|health|events))(?:[?#][^`]*)?`")
_PRODUCT = re.compile(r"overview", re.I)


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


def eye_routes(stemd):
    """The eye doors' routes (stemd.eye_routes(), eye-contract/1): {} for a stemd that has none."""
    fn = getattr(stemd, "eye_routes", None)
    return set(fn()) if fn is not None else set()


def drift(stemd, src=None, doc=None, eye=None):
    """(undocumented, stale) as sorted lists of (METHOD, path). The eye doors' routes count as
    served beside Handler's, so a route only a door serves cannot be invisible here (the
    B0-4 follow-up review ruling: the checkers read both handlers)."""
    src = read(STEMD) if src is None else src
    doc = read(API) if doc is None else doc
    eye = eye_routes(stemd) if eye is None else set(eye)
    served, documented = stemd.served_routes(src) | eye, stemd.documented_routes(doc)
    return sorted(served - documented), sorted(documented - served)


def surface_named(doc):
    """[(METHOD or "", path)] the operator-surface page names, `<name>` spelled `<x>` as stemd spells it."""
    return [(m, re.sub(r"<[^>]*>", "<x>", p)) for m, p in _NAMED.findall(doc)]


def surface_findings(stemd, src=None, doc=None):
    """Sorted finding strings for OPERATOR-SURFACE.md; empty is clean."""
    src = read(STEMD) if src is None else src
    doc = read(SURFACE) if doc is None else doc
    served = stemd.served_routes(src)
    paths = {p for _, p in served}
    out = set()
    for m, p in surface_named(doc):
        if (m and (m, p) not in served) or (not m and p not in paths):
            out.add("unserved: OPERATOR-SURFACE.md names %s, stemd does not serve it" % ("%s %s" % (m, p) if m else p))
    for n, line in enumerate(doc.splitlines(), 1):
        if _PRODUCT.search(line):
            out.add("product: OPERATOR-SURFACE.md line %d names the hosted surface" % n)
    return sorted(out)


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

    # fault 5: a route only an eye door serves, missing from API.md, is undocumented
    eye = eye_routes(stemd)
    assert eye and eye <= served, "every eye read route is one Handler serves too: %r" % sorted(eye - served)
    und, stale = drift(stemd, src, doc, eye=eye | {("GET", "/api/eye-door-only")})
    assert und == [("GET", "/api/eye-door-only")] and not stale, (und, stale)
    n_surface = selftest_surface(stemd, src)
    print("route_drift selftest: ok (%d routes, %d on the eye doors; 5 planted faults caught, both directions; "
          "OPERATOR-SURFACE.md: %d planted faults caught)" % (len(served), len(eye), n_surface))


def selftest_surface(stemd, src):
    """OPERATOR-SURFACE.md's two rules, each proven to fire. Returns how many faults were planted."""
    doc = read(SURFACE)
    assert surface_findings(stemd, src, doc) == [], "the real page is not clean: %r" % surface_findings(stemd, src, doc)
    named = surface_named(doc)
    assert len({p for _, p in named}) >= 8 and ("POST", "/api/requests/<x>/respond") in named, \
        "the page names suspiciously few routes, or not the answer route: %r" % named
    body_at = doc.index("\n## The loop\n")
    planted = 0

    def fires(text, want, src_=src):
        nonlocal planted
        planted += 1
        got = surface_findings(stemd, src_, text)
        assert any(want in g for g in got), "planted fault not caught (%s): %r" % (want, got)

    def quiet(text, why):
        got = surface_findings(stemd, src, text)
        assert got == [], "%s must pass, got %r" % (why, got)

    # unserved 1: a route with a method that stemd does not serve
    fires(doc[:body_at] + "\nRead `GET /api/ghost-route` first.\n" + doc[body_at:], "names GET /api/ghost-route")
    # unserved 2: a bare path, no method, that nothing serves
    fires(doc[:body_at] + "\nSee `/api/ghost-route?x=1`.\n" + doc[body_at:], "names /api/ghost-route")
    # unserved 3: a served path under a method it is not served with
    fires(doc[:body_at] + "\n`POST /api/fleet` is not a route.\n" + doc[body_at:], "names POST /api/fleet")
    # unserved 4: `<id>` is spelled `<x>`, so a variable segment is held to the served route's shape
    fires(doc[:body_at] + "\n`POST /api/requests/<id>/frob`\n" + doc[body_at:], "names POST /api/requests/<x>/frob")
    # unserved 5: stemd stops serving a route the page names (a literal renamed inside do_GET)
    at = src.index("def do_GET")
    assert '"/api/decided"' in src[at:] and "`GET /api/decided`" in doc
    gone = src[:at] + src[at:].replace('"/api/decided"', '"/api/decided-renamed"', 1)
    fires(doc, "names GET /api/decided", src_=gone)
    # product 1: the hosted surface named in the body, any case
    for spelling in ("Overview", "overview", "OVERVIEW"):
        fires(doc[:body_at] + "\nAnswer it on %s.\n" % spelling + doc[body_at:], "names the hosted surface")
    # product 2: no section exempts it, the examples included
    fires(doc + "\n- **Overview**: an example client.\n", "names the hosted surface")
    # and the controls: the real page names it nowhere, and served routes with and without a
    # method or a <name> pass
    assert not _PRODUCT.search(doc), "the real page names the hosted surface"
    quiet(doc[:body_at] + "\n`/api/fleet`, `GET /api/plan/<session>`, `/health`.\n" + doc[body_at:], "served routes")
    return planted


def main(argv):
    stemd = load_stemd()
    if argv == ["--selftest"]:
        selftest(stemd)
        return 0
    if argv:
        sys.stderr.write(__doc__)
        return 2
    und, stale = drift(stemd)
    surface = surface_findings(stemd)
    n = len(stemd.served_routes(read(STEMD)))
    if und or stale or surface:
        report(und, stale)
        for f in surface:
            print(f)
        print("route_drift: FAIL (%d undocumented, %d stale of %d served; %d OPERATOR-SURFACE.md findings)"
              % (len(und), len(stale), n, len(surface)))
        return 1
    print("route_drift: ok (%d routes served, all in API.md, none stale; OPERATOR-SURFACE.md names %d, all served)"
          % (n, len({x for x in surface_named(read(SURFACE))})))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
