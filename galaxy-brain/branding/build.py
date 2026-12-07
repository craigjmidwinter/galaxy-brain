#!/usr/bin/env python3
"""Generate Galaxy Brain's derived brand rasters from the SVG masters.

Reads `branding/mark.svg` and `branding/wordmark.svg` — both drawn with structural parts in
`currentColor` so a single master serves light and dark — and writes PNG/ICO derivatives into
`branding/derived/`, then mirrors the same files into `site/assets/brand/` so the static site is
self-contained (no path that reaches outside `site/`). Nothing here is hand-exported: this script
is the only place a derived raster is allowed to come from (BRAND & IDENTITY item 3).

Shells out to `rsvg-convert` (SVG -> PNG) and `magick`/`convert` (PNG -> ICO, ImageMagick), both of
which must be on PATH. Everything else is stdlib, matching the rest of this repo.

Usage:
    python3 branding/build.py             # write branding/derived/ + site/assets/brand/
    python3 branding/build.py --check     # regenerate to a temp dir, diff against what's
                                           # committed, exit 1 if stale (the getvect gate)

`--check` only compares `branding/derived/` — `site/assets/brand/` is a straight copy of those
same bytes made in the same run, so it cannot drift from them on its own.
"""
from __future__ import annotations

import argparse
import filecmp
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BRAND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BRAND_DIR.parent
MARK_SVG = BRAND_DIR / "mark.svg"
WORDMARK_SVG = BRAND_DIR / "wordmark.svg"
DERIVED_DIR = BRAND_DIR / "derived"
SITE_ASSET_DIR = REPO_ROOT / "site" / "assets" / "brand"

# The closed palette (branding/BRAND.md) — only the tokens this script needs.
VOID = "#0B0E1A"        # dark-mode background; also the fixed background of every icon raster
STARLIGHT = "#E7E9F2"   # dark-mode primary text; the mark/wordmark colour on a void background
INK = "#14182A"         # light-mode primary text; wordmark-light's colour on transparent

# The README's own bolded one-line value prop, the tagline (README.md, first line). Copied verbatim, not
# paraphrased, so the site and the README can never say two different things.
VALUE_PROP = "Organize your coding agents into a team that works across your machines."
# Manually wrapped for the fixed-width OG card (SVG text does not wrap itself). Concatenating
# these with single spaces must reproduce VALUE_PROP exactly, checked by _check_wrap() below.
VALUE_PROP_LINES = [
    "Organize your coding agents into a team",
    "that works across your machines.",
]

_SVG_OPEN_RE = re.compile(r"<svg\b[^>]*>", re.DOTALL)
_VIEWBOX_RE = re.compile(r'viewBox="0 0 ([\d.]+) ([\d.]+)"')


def _check_wrap() -> None:
    joined = " ".join(line.strip() for line in VALUE_PROP_LINES)
    if joined != VALUE_PROP:
        raise AssertionError(
            "branding/build.py: VALUE_PROP_LINES no longer reassembles VALUE_PROP verbatim -- "
            "fix the manual wrap so the OG card can't silently drift from the README's one-liner."
        )


def _require_tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        sys.exit(
            "branding/build.py: '%s' is not on PATH. Install it (this repo expects rsvg-convert "
            "and ImageMagick's magick/convert already present) and re-run." % name
        )
    return path


def svg_inner(path: Path) -> tuple[str, float, float]:
    """Return (inner_markup, viewbox_width, viewbox_height) for an SVG master.

    Strips the outer <svg ...> ... </svg> wrapper so the inner markup can be re-embedded inside a
    composed document (an icon's background rect, the OG card's layout) under a fresh <g> that
    carries its own `style="color:..."`, since a plain <img>/rasterizer never resolves
    `currentColor` on its own.
    """
    text = path.read_text(encoding="utf-8")
    open_match = _SVG_OPEN_RE.search(text)
    if not open_match:
        raise ValueError("%s: no <svg ...> opening tag found" % path)
    viewbox_match = _VIEWBOX_RE.search(open_match.group(0))
    if not viewbox_match:
        raise ValueError("%s: <svg> has no viewBox=\"0 0 W H\"" % path)
    width, height = float(viewbox_match.group(1)), float(viewbox_match.group(2))
    inner = text[open_match.end():text.rindex("</svg>")]
    # Drop the master's own <title> — it becomes a stray, unlabeled child once re-embedded, and
    # the composed document supplies its own accessible name.
    inner = re.sub(r"<title>.*?</title>\s*", "", inner, count=1, flags=re.DOTALL)
    return inner, width, height


def _rsvg(svg_text: str, out_path: Path, width: int, height: int) -> None:
    _require_tool("rsvg-convert")
    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False) as f:
        f.write(svg_text)
        tmp_path = f.name
    try:
        subprocess.run(
            ["rsvg-convert", "-w", str(width), "-h", str(height), "-o", str(out_path), tmp_path],
            check=True,
        )
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def _icon_svg(size: int) -> str:
    """Void rounded-square background with the lit-node mark centered, in starlight."""
    inner, vb_w, vb_h = svg_inner(MARK_SVG)
    pad = size * 0.09
    scale = (size - 2 * pad) / vb_w
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
        'viewBox="0 0 %d %d" role="img" aria-label="Galaxy Brain">'
        '<rect width="%d" height="%d" rx="%.2f" fill="%s"/>'
        '<g transform="translate(%.3f,%.3f) scale(%.5f)" style="color:%s">%s</g>'
        "</svg>"
    ) % (size, size, size, size, size, size, size * 0.22, VOID, pad, pad, scale, STARLIGHT, inner)


def _wordmark_svg(color: str) -> tuple[str, float, float]:
    """The wordmark master re-coloured (currentColor -> `color`), transparent background."""
    inner, vb_w, vb_h = svg_inner(WORDMARK_SVG)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="%g" height="%g" viewBox="0 0 %g %g" '
        'role="img" aria-label="Galaxy Brain" style="color:%s">%s</svg>'
    ) % (vb_w, vb_h, vb_w, vb_h, color, inner)
    return svg, vb_w, vb_h


def _og_card_svg() -> str:
    """1280x640 social card: void background, faint orbit motif, wordmark, the one-liner."""
    wordmark_inner, wm_w, wm_h = svg_inner(WORDMARK_SVG)
    wm_scale = 420 / wm_w
    wm_x, wm_y = 80, 84

    # Orbit motif: the mark's own three concentric rings, blown up and pushed into the bottom
    # right corner, faint enough to read as texture rather than a second logo. Decoration only --
    # labeled as such in HTML alt text wherever this image is used, per BRAND.md ("no glowing
    # cartoon brain... star charts and instrument plates").
    orbit_cx, orbit_cy = 1120, 470
    orbits = "".join(
        '<circle cx="%d" cy="%d" r="%d" fill="none" stroke="%s" stroke-width="1.4" '
        'opacity="0.16"/>' % (orbit_cx, orbit_cy, r, STARLIGHT)
        for r in (90, 165, 230)
    )
    # On the innermost ring (r=90), well inside the canvas — the lit node, echoing the mark.
    lit_node = (
        '<circle cx="%d" cy="%d" r="6" fill="%s" opacity="0.9"/>'
        % (orbit_cx + 45, orbit_cy - 78, "#8B84F5")
    )

    text_lines = "".join(
        '<tspan x="80" y="%d">%s</tspan>' % (296 + i * 54, _xml_escape(line))
        for i, line in enumerate(VALUE_PROP_LINES)
    )

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="640" '
        'viewBox="0 0 1280 640" role="img" aria-label="Galaxy Brain">'
        '<rect width="1280" height="640" fill="%s"/>'
        "%s%s"
        '<g transform="translate(%d,%d) scale(%.5f)" style="color:%s">%s</g>'
        '<text font-family="\'Space Grotesk\', \'DejaVu Sans\', system-ui, sans-serif" '
        'font-size="38" font-weight="500" fill="%s">%s</text>'
        '<text x="80" y="580" font-family="\'IBM Plex Mono\', ui-monospace, monospace" '
        'font-size="20" fill="%s">galaxy-brain — gb / gbd / gb-mcp</text>'
        "</svg>"
    ) % (
        VOID, orbits, lit_node, wm_x, wm_y, wm_scale, STARLIGHT, wordmark_inner,
        STARLIGHT, text_lines, "#9AA0BE",
    )


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def build(out_dir: Path) -> list[Path]:
    """Write every derived raster into out_dir. Returns the list of files written, in order."""
    _check_wrap()
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    # Favicons + apple-touch-icon: same composition (void rounded background, starlight mark) at
    # four sizes; favicon.ico is assembled from the 16/32 PNGs by ImageMagick.
    for name, size in (("favicon-16.png", 16), ("favicon-32.png", 32),
                        ("apple-touch-icon.png", 180)):
        out_path = out_dir / name
        _rsvg(_icon_svg(size), out_path, size, size)
        written.append(out_path)

    _require_tool("magick")
    ico_path = out_dir / "favicon.ico"
    subprocess.run(
        ["magick", str(out_dir / "favicon-16.png"), str(out_dir / "favicon-32.png"),
         str(ico_path)],
        check=True,
    )
    written.append(ico_path)

    # Wordmark, light and dark: ink-on-transparent and starlight-on-transparent, at 3x the SVG
    # master's viewBox so it stays crisp at the sizes README/site actually use it.
    for name, color in (("wordmark-light.png", INK), ("wordmark-dark.png", STARLIGHT)):
        svg, vb_w, vb_h = _wordmark_svg(color)
        out_path = out_dir / name
        scale = 3
        _rsvg(svg, out_path, round(vb_w * scale), round(vb_h * scale))
        written.append(out_path)

    # OG / social card.
    og_path = out_dir / "og-card.png"
    _rsvg(_og_card_svg(), og_path, 1280, 640)
    written.append(og_path)

    return written


def mirror_to_site(files: list[Path]) -> list[Path]:
    """Copy the derived files into site/assets/brand/ so the static site never reaches outside
    its own directory (deployable as-is, and `python3 -m http.server` works from site/ with no
    extra setup)."""
    SITE_ASSET_DIR.mkdir(parents=True, exist_ok=True)
    mirrored = []
    for src in files:
        dest = SITE_ASSET_DIR / src.name
        shutil.copyfile(src, dest)
        mirrored.append(dest)
    return mirrored


def _fmt_size(path: Path) -> str:
    n = path.stat().st_size
    return "%.1f KB" % (n / 1024) if n >= 1024 else "%d B" % n


def check() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        fresh = build(Path(tmp))
        stale = []
        for f in fresh:
            committed = DERIVED_DIR / f.name
            if not committed.exists() or not filecmp.cmp(f, committed, shallow=False):
                stale.append(f.name)
        if stale:
            print("branding/derived/ is STALE for: %s" % ", ".join(sorted(stale)))
            print("Run: python3 branding/build.py")
            return 1
        print("branding/derived/ is up to date with the SVG masters (%d files checked)."
              % len(fresh))
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true",
        help="regenerate to a temp dir and diff against the committed branding/derived/; "
             "exit 1 if stale, write nothing",
    )
    args = parser.parse_args()

    if args.check:
        return check()

    written = build(DERIVED_DIR)
    mirrored = mirror_to_site(written)
    print("Wrote %d file(s) to %s:" % (len(written), DERIVED_DIR.relative_to(REPO_ROOT)))
    for f in written:
        print("  %-24s %s" % (f.name, _fmt_size(f)))
    print("Mirrored %d file(s) to %s." % (len(mirrored), SITE_ASSET_DIR.relative_to(REPO_ROOT)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
