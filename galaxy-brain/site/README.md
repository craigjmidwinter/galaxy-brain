# site/

The Galaxy Brain landing page. Plain HTML/CSS and about 35 lines of vanilla JS for the placement
illustration — no framework, no build step, nothing to compile. **Not deployed yet** — GitHub Pages is not enabled on this repository
(`has_pages: false`, checked 2026-08-25). When it is turned on it will serve at
`https://midwinter.io/galaxy-brain/`, which is where this page's `canonical`, `og:url`
and card images already point.

That URL is not the `github.io` default. A project page inherits the custom domain of the
user site, and `craigjmidwinter.github.io` carries `CNAME: midwinter.io` — so
`craigjmidwinter.github.io/galaxy-brain/` redirects to `midwinter.io/galaxy-brain/` rather
than serving anything. This file used to name the `github.io` URL and explain the missing
`CNAME` as "no custom domain"; both were wrong, and every social card would have pointed
at a redirect on the day the site went live. There is still no `CNAME` file here, and
there should not be — the domain is inherited, not declared per project.

## What's here

```
site/
  index.html          the whole site: one page
  style.css            one stylesheet, both colour schemes via prefers-color-scheme
  assets/brand/         generated brand rasters — see below, do not hand-edit
  README.md            this file
```

## What's generated, and how to regenerate it

Every file under `site/assets/brand/` (favicons, `apple-touch-icon.png`, the wordmark PNGs,
`og-card.png`) is a straight copy of the same files `branding/build.py` writes to
`branding/derived/`. `branding/derived/` is the source of truth; `site/assets/brand/` exists only
so the site is self-contained and deployable as-is — nothing in `site/` reaches outside its own
directory.

Regenerate both from the SVG masters in `branding/` (`mark.svg`, `wordmark.svg`):

```sh
python3 branding/build.py
```

This prints every file it wrote, then commit the result — both `branding/derived/` and
`site/assets/brand/` change together, from the same run, or not at all. To check whether the
committed rasters have drifted from the masters without writing anything:

```sh
python3 branding/build.py --check
```

Exits 1 and names the stale files if `branding/derived/` no longer matches what the masters would
produce today (the getvect staleness-gate pattern — this is meant to run in CI once the repo's
asset-check job exists).

## How deploy works

`.github/workflows/pages.yml` runs when dispatched by hand (it ran on every push to `main` that touched `site/**`
until hosted runners were switched off on 2026-12-01): it uploads
`site/` directly as the GitHub Pages artifact (`actions/upload-pages-artifact@v3`) and deploys it
(`actions/deploy-pages@v4`). No build step — the artifact is exactly the directory in the repo.
GitHub Pages must be enabled for this repository once, with the source set to **GitHub Actions**
(Settings → Pages → Build and deployment → Source), for the workflow's deploy step to have
somewhere to publish to.

## Local preview

From this directory:

```sh
cd site
python3 -m http.server 8000
```

Then open `http://localhost:8000/`. No build step, so editing `index.html` or `style.css` and
reloading is the whole loop. If you've regenerated brand assets, re-run `python3 branding/build.py`
from the repo root first — it updates `site/assets/brand/` in the same run.

## Notes

- **Dark mode has no toggle and no flash.** `style.css` defines dark tokens on `:root` (dark is
  the primary mode per `branding/BRAND.md`) and overrides them under
  `@media (prefers-color-scheme: light)`. There is no JS-driven theme switch to get wrong.
- **The placement demo is an illustration**, not live telemetry — it cycles through a few example
  selectors to show a job's requirements narrowing the runner pool to one machine. It says so in
  its own caption, and it is paused when the visitor's system requests reduced motion
  (`prefers-reduced-motion: reduce`).
- **Every fact on the page is copied, not paraphrased**, from `README.md` (the one-liner, the
  "who it's for" bullets, the test count, the transport model) — this site is not a place for the
  positioning to drift from the README's.
