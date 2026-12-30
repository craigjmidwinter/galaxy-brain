"""The published landing page must not drift from the repo it describes.

`site/` is the ONLY thing here that strangers see without cloning — GitHub Pages serves it
(`.github/workflows/pages.yml`), and nobody re-reads it. Every stale claim found in this repo
so far had the same shape: true when written, never re-checked, and discovered by someone
outside the project. On `site/index.html` that discovery happens in public.

Three properties, each one a defect that actually occurred somewhere in this repo:

  * **The advertised test count is the real one.** The page said `1479 tests` while the suite
    was at 1490 — a number on the front page is more persuasive than prose, which is exactly
    why letting it rot is worse than never printing it.
  * **Every deep link into the repo resolves to a file that exists.** The page links
    `blob/main/<path>` for docs and branding. 19 working papers moved to `docs/notes/` on
    2026-08-25; a site link to a moved file 404s for the public and for nobody else.
  * **Every README anchor it links exists as a heading.** `#install`, `#status` and friends
    are silent no-ops when the heading is renamed — the page loads, the reader lands at the
    top, and nothing reports it.

These assert against the repo, not against a copy of the expected values, so the only way to
break them is to actually break the page.
"""
from __future__ import annotations

import os
import re
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(REPO_ROOT, "site", "index.html")
#: The monorepo root. GitHub resolves the site's blob/ links and its README anchors here, not in galaxy-brain/.
MONO_ROOT = os.path.dirname(REPO_ROOT)
BLOB = "https://github.com/craigjmidwinter/galaxy-brain/blob/main/"
REPO_URL = "https://github.com/craigjmidwinter/galaxy-brain"
#: Where GitHub would actually serve this site. NOT the `github.io` default: a project page
#: inherits the user site's custom domain, and `craigjmidwinter.github.io` carries
#: `CNAME: midwinter.io`, so the `github.io` form only ever redirects here. Every published
#: URL in `site/` must agree with this one, or a social card points somewhere else than the
#: page does.
SITE_ORIGIN = "https://midwinter.io/galaxy-brain/"
#: Appended to both count failures. Hand-editing two files is what this replaces —
#: between a cherry-pick and four rebases on 2026-08-25 it was done by hand five times.
FIX_HINT = " Run `python3 tests/sync_published_counts.py`."


def read_site():
    with open(SITE, encoding="utf-8") as handle:
        return handle.read()


def discovered_count():
    """How many tests `unittest` finds, from an ABSOLUTE start dir.

    A relative `"tests"` happens to work from another directory too — unittest falls back to
    importing it as a package once `top_level_dir` is on `sys.path` — but a guard that depends
    on an undocumented fallback is one `cd` away from being a guard that lies.
    """
    suite = unittest.defaultTestLoader.discover(
        os.path.join(REPO_ROOT, "tests"), top_level_dir=REPO_ROOT)

    def count(item):
        if isinstance(item, unittest.TestSuite):
            return sum(count(child) for child in item)
        return 1

    return count(suite)


def github_slug(heading):
    """GitHub's anchor rule, enough of it: lowercase, drop punctuation, spaces to hyphens."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    return re.sub(r"[\s_]+", "-", text)


class PublishedSiteMatchesTheRepoTest(unittest.TestCase):

    def test_the_advertised_test_count_is_the_real_one(self):
        """Counted by discovery, not hardcoded — so this cannot pass by being updated in pairs."""
        actual = discovered_count()
        html = read_site()
        # The markup wraps the number and the word across a line break.
        claims = [int(m.group(1).replace(",", ""))
                  for m in re.finditer(r"(\d[\d,]{2,6})\s*(?:</span>)?\s*tests", html)]
        self.assertTrue(claims, "site/index.html no longer advertises a test count at all — if "
                                "that was deliberate, delete this assertion with it")
        for claimed in claims:
            self.assertEqual(actual, claimed,
                             ("site/index.html advertises %s tests; discovery finds %d."
                              + FIX_HINT) % (claimed, actual))

    def test_the_readme_live_test_count_matches_too(self):
        """README's one LIVE count claim, guarded the same way the site's is.

        README carried the count in SEVEN places until 2026-08-25 — a layout tree, a command
        comment, a CI claim, a capture block and a Status bullet — none of them guarded, all of
        them conflicting on every rebase, and one of them a claim about what CI observed on a
        real 3.8 interpreter that was being updated from LOCAL 3.14 runs. That last one was
        false precision about somebody else's measurement, so it is now non-numeric.

        What is left is a dated capture block and this single live claim. Only the live claim
        is asserted here: a capture is a record of what one run printed, and force-syncing a
        record to the present is how a capture stops being evidence.
        """
        actual = discovered_count()
        with open(os.path.join(REPO_ROOT, "README.md"), encoding="utf-8") as handle:
            readme = handle.read()
        found = re.findall(r"\*\*(\d[\d,]*) tests pass\*\* on this machine today", readme)
        self.assertTrue(found, "README no longer states a live test count — if that was "
                               "deliberate, delete this assertion with it")
        for claimed in found:
            self.assertEqual(actual, int(claimed.replace(",", "")),
                             ("README claims %s tests pass today; discovery finds %d."
                              + FIX_HINT) % (claimed, actual))

    def test_the_front_page_test_count_matches_too(self):
        """The repository's own README states the count as well. 0.2.1 was released with a stale number there, because this
        guard and the sync tool read only the files inside galaxy-brain/."""
        actual = discovered_count()
        with open(os.path.join(MONO_ROOT, "README.md"), encoding="utf-8") as handle:
            found = re.findall(r"\b(\d[\d,]*) tests in galaxy-brain\b", handle.read())
        self.assertTrue(found, "the front page no longer states galaxy-brain's test count: if that was deliberate, "
                               "delete this assertion with it")
        for claimed in found:
            self.assertEqual(actual, int(claimed.replace(",", "")),
                             ("the front page says %s tests in galaxy-brain; discovery finds %d."
                              + FIX_HINT) % (claimed, actual))

    def test_the_readme_and_the_site_state_one_number(self):
        """The two surfaces agree with EACH OTHER, without asking the suite. The other two tests compare each with the discovered
        count, so when both are stale the message says only that each differs from the suite; this says the pair has split,
        and names both numbers, which is what a rebase conflict between two branches that bumped them differently produces."""
        html = read_site()
        site = set(int(m.group(1).replace(",", ""))
                   for m in re.finditer(r"(\d[\d,]{2,6})\s*(?:</span>)?\s*tests", html))
        with open(os.path.join(REPO_ROOT, "README.md"), encoding="utf-8") as handle:
            readme = handle.read()
        live = set(int(c.replace(",", "")) for c in re.findall(r"\*\*(\d[\d,]*) tests pass\*\* on this machine today", readme))
        self.assertTrue(site and live, "a surface no longer states a test count (see the two tests above)")
        self.assertEqual(len(site | live), 1,
                         "README says %s and site/index.html says %s: they disagree with each other.%s"
                         % (sorted(live), sorted(site), FIX_HINT))

    def test_every_deep_link_into_the_repo_resolves(self):
        html = read_site()
        paths = sorted(set(re.findall(r'href="%s([^"#]+)"' % re.escape(BLOB), html)))
        self.assertTrue(paths, "no blob/ links found — the extractor is probably wrong")
        missing = [p for p in paths if not os.path.exists(os.path.join(MONO_ROOT, p))]
        self.assertEqual([], missing,
                         "site/index.html links files that do not exist: %s" % missing)

    def test_every_readme_anchor_it_links_is_a_real_heading(self):
        html = read_site()
        anchors = sorted(set(re.findall(r'href="%s#([\w-]+)"' % re.escape(REPO_URL), html)))
        self.assertTrue(anchors, "no README anchors found — the extractor is probably wrong")
        with open(os.path.join(MONO_ROOT, "README.md"), encoding="utf-8") as handle:
            readme = handle.read()
        headings = set()
        for line in readme.splitlines():
            if line.startswith("#"):
                headings.add(github_slug(line.lstrip("#")))
        missing = [a for a in anchors if a not in headings]
        self.assertEqual([], missing,
                         "site/index.html links README anchors with no matching heading: %s "
                         "(a renamed heading makes the link a silent no-op)" % missing)


class PublishedBrandAssetsMatchTheMastersTest(unittest.TestCase):
    """`site/assets/brand/` is a straight copy of `branding/derived/`. Nothing checked it.

    `branding/build.py` says so in its own docstring — "`site/assets/brand/` is a straight copy
    of those" — and `--check` only ever compares `branding/derived/` against the SVG masters.
    That check also needs `rsvg-convert`, an external tool, which is why it is not in CI.

    So the copy step was held by convention alone: regenerate the derivatives, forget to mirror
    them, and the published landing page keeps serving the OLD wordmark while the repo shows
    the new one. Nobody would see it, because the two are never displayed side by side.

    This half needs no tools at all — it is a byte comparison — so it can be a test even though
    the generation half cannot.
    """

    DERIVED = os.path.join(REPO_ROOT, "branding", "derived")
    MIRROR = os.path.join(REPO_ROOT, "site", "assets", "brand")

    @staticmethod
    def _read(path):
        with open(path, "rb") as handle:
            return handle.read()

    def test_every_derived_asset_is_mirrored_byte_for_byte(self):
        names = sorted(n for n in os.listdir(self.DERIVED) if not n.startswith("."))
        self.assertTrue(names, "branding/derived/ is empty — run branding/build.py")

        problems = []
        for name in names:
            published = os.path.join(self.MIRROR, name)
            if not os.path.exists(published):
                problems.append("%s is in branding/derived/ but not site/assets/brand/" % name)
                continue
            if self._read(os.path.join(self.DERIVED, name)) != self._read(published):
                problems.append("%s differs between branding/derived/ and site/assets/brand/"
                                % name)
        self.assertEqual([], problems,
                         "the published brand assets have drifted from the masters. "
                         "`python3 branding/build.py` regenerates and re-mirrors:\n  "
                         + "\n  ".join(problems))

    def test_the_site_ships_no_orphan_brand_asset(self):
        """The other direction: a file in the mirror that no master produces.

        An orphan is a file nobody regenerates — it survives every rebuild and slowly becomes
        the only copy of something whose source is gone.
        """
        derived = set(n for n in os.listdir(self.DERIVED) if not n.startswith("."))
        published = set(n for n in os.listdir(self.MIRROR) if not n.startswith("."))
        self.assertEqual(set(), published - derived,
                         "site/assets/brand/ ships files branding/build.py does not produce: "
                         "%s" % sorted(published - derived))


class EveryLocalImageReferenceResolvesTest(unittest.TestCase):
    """An `<img src=>` pointing at a file that does not exist renders as a broken image.

    This is the defect class the steward found on 2026-08-24 and fixed in `de53774`: the
    README's dark-mode `<picture>` source named `branding/wordmark-dark.svg`, which did not
    exist, while `branding/derived/wordmark-dark.png` did. A path/format mismatch, invisible in
    light mode, and invisible to every guard in this file — none of them followed a reference
    to see whether it landed.

    It is the FIRST SCREEN of the project for anyone arriving in a dark-themed browser, which
    is what makes a one-line mismatch worth a test rather than a note.
    """

    SURFACES = ("README.md", "site/index.html", "branding/BRAND.md", "docs/README.md")
    ATTR = re.compile(r'(?:src|srcset|href)="([^":]+\.(?:png|svg|ico|jpg|jpeg|webp))"')
    MARKDOWN = re.compile(r'!\[[^\]]*\]\(([^)]+\.(?:png|svg|ico|jpg|jpeg|webp))\)')

    def test_every_local_image_reference_points_at_a_file_that_exists(self):
        checked, missing = 0, []
        for rel in self.SURFACES:
            path = os.path.join(REPO_ROOT, rel)
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as handle:
                body = handle.read()
            base = os.path.dirname(path)
            for ref in self.ATTR.findall(body) + self.MARKDOWN.findall(body):
                if ref.startswith(("http://", "https://", "data:", "//")):
                    continue
                checked += 1
                if not os.path.exists(os.path.normpath(os.path.join(base, ref))):
                    missing.append("%s references %s, which does not exist" % (rel, ref))
        self.assertTrue(checked, "no image references found — the extractor is wrong")
        self.assertEqual([], missing, "\n  ".join([""] + missing))


class RepoDoesNotUndersellItselfTest(unittest.TestCase):
    """The README must not call finished work "pending". Found 2026-08-25.

    Its directory inventory read `branding/  ... + build.py pending (this pass)` while
    `branding/build.py` had already run and SEVEN rasters it generates were committed under
    `branding/derived/` and mirrored into `site/assets/brand/`. The repo was describing itself
    as less finished than it is.

    That is a specific kind of stale claim and it points the wrong way from the ones this file
    usually catches. A doc that overclaims gets found the moment a reader tries the thing. A
    doc that UNDERCLAIMS is never contradicted by anything — the reader simply believes the
    project is rougher than it is, and no test fails, because nothing is broken.

    So the guard is narrow and behavioural: a directory whose artifacts are committed must not
    be described as pending. Checked from the filesystem, so committing the rasters is what
    makes the sentence false, and this is what says so.
    """

    #: (word in the inventory line, directory whose presence contradicts it)
    PENDING_WORDS = ("pending", "not generated", "not yet", "todo", "TODO")

    def test_branding_is_not_described_as_pending_when_it_is_built(self):
        derived = os.path.join(REPO_ROOT, "branding", "derived")
        rasters = sorted(n for n in os.listdir(derived) if not n.startswith("."))
        self.assertTrue(rasters, "branding/derived/ is empty — this guard has nothing to say")

        with open(os.path.join(REPO_ROOT, "README.md"), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        branding = [ln for ln in lines if ln.strip().startswith("branding/")]
        self.assertTrue(branding, "README's directory inventory no longer lists branding/")

        stale = [w for w in self.PENDING_WORDS
                 for ln in branding if w.lower() in ln.lower()]
        self.assertEqual([], stale,
                         "README calls branding/ %r while %d generated rasters are committed "
                         "in branding/derived/ (%s). The repo is describing itself as less "
                         "finished than it is."
                         % (stale[0] if stale else "", len(rasters), ", ".join(rasters)))


class AgentsMdApproximateCountTest(unittest.TestCase):
    """AGENTS.md's `~N tests` is the THIRD copy of the suite's size, and it was unguarded.

    It read `~1500` while the suite ran 1,718 — a 15% understatement. Found not by any guard
    here but by a Codex session reading AGENTS.md for the first time and noticing the number
    did not match what it had just run, which is precisely the reader that line exists for.

    The other two surfaces are tracked EXACTLY because they are claims about today. This one
    says "~", so it is checked to the nearest hundred: an approximation is allowed to be
    approximate, and is not allowed to be wrong.
    """

    APPROX = re.compile(r"\(~(\d[\d,]*) tests, about \d+ min[^)]*\)")

    def test_the_approximate_count_is_the_right_approximation(self):
        path = os.path.join(REPO_ROOT, "AGENTS.md")
        with open(path, encoding="utf-8") as handle:
            found = self.APPROX.findall(handle.read())
        self.assertEqual(1, len(found),
                         "AGENTS.md's `(~N tests, about M min ...)` claim changed shape; the sync tool "
                         "and this guard both key off it")
        claimed = int(found[0].replace(",", ""))
        actual = discovered_count()
        expected = int(round(actual / 100.0)) * 100
        self.assertEqual(expected, claimed,
                         ("AGENTS.md says ~%d tests; discovery finds %d, which rounds to %d."
                          + FIX_HINT) % (claimed, actual, expected))


class PublishedSiteUrlsAgreeTest(unittest.TestCase):
    """The site's own URLs, which nothing else checks because nothing else resolves them.

    Until 2026-08-25 all four `site/index.html` tags and `site/README.md` named
    `https://craigjmidwinter.github.io/galaxy-brain/`. Pages is not enabled on this repo, so
    that URL served nothing — and once enabled it still would not, because the user site
    carries `CNAME: midwinter.io` and the `github.io` form redirects. The canonical link, the
    `og:url` and both card images would all have pointed at a redirect on day one.

    A doc claim about the outside world cannot be proved from inside the repo. What CAN be
    proved is that every copy agrees, which is the way this drifts: someone updates one tag.
    """

    ABSOLUTE = re.compile(r'https://[a-z0-9.-]+/galaxy-brain/[^"\s`)]*')

    def test_every_published_site_url_uses_one_origin(self):
        for path in (SITE, os.path.join(REPO_ROOT, "site", "README.md")):
            with open(path, encoding="utf-8") as handle:
                body = handle.read()
            for url in self.ABSOLUTE.findall(body):
                if url.startswith(REPO_URL):
                    continue  # a link to the repo itself, not to the published page
                self.assertTrue(url.startswith(SITE_ORIGIN),
                                "%s publishes %s but the site is served from %s"
                                % (os.path.basename(path), url, SITE_ORIGIN))

    def test_the_site_declares_no_cname(self):
        """A project page must NOT declare its own CNAME — the domain is inherited.

        Adding one here would take `midwinter.io` from the user site.
        """
        self.assertFalse(os.path.exists(os.path.join(REPO_ROOT, "site", "CNAME")),
                         "site/CNAME would hijack the apex domain from the user site")


if __name__ == "__main__":
    unittest.main()
