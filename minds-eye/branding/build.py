#!/usr/bin/env python3
"""Generate Mind's Eye's derived brand rasters from `branding/mark.svg`.

BRAND.md is explicit that derived rasters come from a committed build script
and never from a hand-export, because a hand-exported PNG is a claim about an
SVG that nobody can re-check.

    python3 branding/build.py            # write branding/derived/ and its stamp
    python3 branding/build.py --check    # exit 1 if the stamp does not match

`--check` compares a content hash of `mark.svg`, not the raster bytes. That
distinction was learned expensively in the steward's own repo: a byte-diff
version passed on the laptop that wrote it and failed CI on every file, because
the runner had a different ImageMagick and librsvg. A byte-diff asks "does your
toolchain match mine". The question is "were these built from THIS master", and
a hash answers that on any machine with no raster tools installed at all.

Needs `rsvg-convert` (librsvg) and ImageMagick on PATH to BUILD. `--check`
needs neither, which is the point.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
MARK = os.path.join(HERE, "mark.svg")
DERIVED = os.path.join(HERE, "derived")
STAMP = os.path.join(DERIVED, "stamp.json")

# Duplicated from contrast.py deliberately rather than imported. This script
# shells out to raster tools that need literal hex, and a silent import
# coupling between "the thing that measures colour" and "the thing that bakes
# colour into PNGs" is how one changes without the other. contrast.py stays the
# source of truth for whether a pair is legible; both run in CI, so a
# divergence fails rather than hides.
SPRUCE = "#0D1512"   # the ground — the unlit workbench
BRASS = "#C8933A"    # the fitting that holds something
LINEN = "#E4EDE8"    # primary text, and the light-ground variant

# This brand is dark-first: spruce is the real ground, not a "dark mode" of a
# light one. So the dark icons come first and the linen variant exists only for
# surfaces that force a light background on us.
#
# (filename, size, background, mark colour, pad ratio)
FAVICONS = [
    ("favicon-16.png", 16, SPRUCE, BRASS, 0.06),
    ("favicon-32.png", 32, SPRUCE, BRASS, 0.09),
    ("apple-touch-icon.png", 180, SPRUCE, BRASS, 0.16),
    ("mark-light-180.png", 180, LINEN, SPRUCE, 0.16),
]

OG = ("og-card.png", 1280, 640)

# ImageMagick 7 ships `magick`; ImageMagick 6 — still what Ubuntu's
# `imagemagick` package installs on a GitHub runner — ships `convert` and no
# `magick` at all. Hardcoding `magick` is a defect that only shows up in CI.
MAGICK = shutil.which("magick") or shutil.which("convert")


def run(argv):
    if not shutil.which(argv[0]):
        sys.stderr.write("%s is not on PATH\n" % argv[0])
        sys.stderr.write("needs rsvg-convert (librsvg) and ImageMagick "
                         "(`magick`, or `convert` on ImageMagick 6)\n")
        raise SystemExit(1)
    p = subprocess.run(argv, capture_output=True, text=True)
    if p.returncode != 0:
        sys.stderr.write("failed: %s\n%s\n" % (" ".join(argv), p.stderr.strip()))
        raise SystemExit(1)
    return p


def bound_mark(colour, out_svg):
    """`mark.svg` with `currentColor` bound to a literal.

    The master is pure `currentColor` so light and dark come from one file, per
    BRAND.md. rsvg does not resolve `currentColor` against a `color` attribute
    it was not given, so the value is bound here rather than kept as a second
    hand-maintained copy of the artwork.
    """
    svg = open(MARK).read().replace("currentColor", colour)
    with open(out_svg, "w") as f:
        f.write(svg)
    return out_svg


def build_icon(tmp, name, size, bg, ink, pad):
    """One square icon: the mark centred on the ground with breathing room.

    The mark is square (24x24), so unlike a wordmark it pads rather than
    stretches. `pad` is deliberately smaller at 16px than at 180px: at favicon
    size the constraint in BRAND.md is that the crossing stays visible, and
    generous padding costs the exact pixels that carry it.
    """
    src = bound_mark(ink, os.path.join(tmp, "mark-%s.svg" % name))
    inner = max(1, int(size * (1 - 2 * pad)))
    art = os.path.join(tmp, "art-%s.png" % name)
    run(["rsvg-convert", "-w", str(inner), "-h", str(inner), src, "-o", art])
    out = os.path.join(tmp, name)
    run([MAGICK, art, "-background", bg, "-gravity", "center",
         "-extent", "%dx%d" % (size, size), "-strip", out])
    return out


def build_og(tmp):
    """1280x640 social card: the ground, the mark, nothing else.

    No tagline and no wordmark baked in. SNAG-002 and SNAG-003 are open — there
    is no wordmark asset and Instrument Sans is not vendored — and a card
    carrying set type would need font files this repo does not ship. An honest
    empty card beats a card with placeholder type in it.
    """
    name, w, h = OG
    src = bound_mark(BRASS, os.path.join(tmp, "mark-og.svg"))
    art = os.path.join(tmp, "art-og.png")
    side = int(h * 0.34)
    run(["rsvg-convert", "-w", str(side), "-h", str(side), src, "-o", art])
    out = os.path.join(tmp, name)
    run([MAGICK, art, "-background", SPRUCE, "-gravity", "center",
         "-extent", "%dx%d" % (w, h), "-strip", out])
    return out


def build_ico(tmp, pngs):
    out = os.path.join(tmp, "favicon.ico")
    run([MAGICK] + pngs + ["-strip", out])
    return out


def build_all(tmp):
    written = []
    for name, size, bg, ink, pad in FAVICONS:
        written.append(build_icon(tmp, name, size, bg, ink, pad))
    written.append(build_og(tmp))
    written.append(build_ico(tmp, [p for p in written if "favicon-" in p]))
    return sorted(written, key=os.path.basename)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true",
                    help="fail if derived/ was not built from the current mark.svg")
    a = ap.parse_args(argv)

    master = hashlib.sha256(open(MARK, "rb").read()).hexdigest()

    if a.check:
        # Deliberately does NOT rebuild: verification must not need the raster
        # tools, or the gate only runs where the tools happen to match.
        if not os.path.exists(STAMP):
            sys.stderr.write("no branding/derived/stamp.json — run `python3 branding/build.py`\n")
            return 1
        stamp = json.load(open(STAMP))
        if stamp.get("mark_sha256") != master:
            sys.stderr.write("branding/derived/ was built from a different mark.svg\n")
            sys.stderr.write("  stamped: %s\n  current: %s\n"
                             % (stamp.get("mark_sha256"), master))
            sys.stderr.write("run `python3 branding/build.py` and commit the result\n")
            return 1
        missing = [f for f in stamp.get("files", [])
                   if not os.path.exists(os.path.join(DERIVED, f))]
        if missing:
            sys.stderr.write("stamped assets are missing: %s\n" % ", ".join(missing))
            return 1
        print("derived/ was built from the current mark.svg (%d files)"
              % len(stamp.get("files", [])))
        return 0

    if MAGICK is None:
        sys.stderr.write("no ImageMagick on PATH: install it and re-run\n")
        sys.stderr.write("(`magick` on ImageMagick 7, `convert` on 6)\n")
        return 1

    tmp = tempfile.mkdtemp(prefix="minds-eye-brand-")
    try:
        built = build_all(tmp)
        os.makedirs(DERIVED, exist_ok=True)
        for src in built:
            shutil.copy2(src, os.path.join(DERIVED, os.path.basename(src)))
            print("wrote branding/derived/%s" % os.path.basename(src))
        with open(STAMP, "w") as f:
            json.dump({
                "_": "Generated by branding/build.py. Do not edit — re-run the script.",
                "mark_sha256": master,
                "files": sorted(os.path.basename(b) for b in built),
            }, f, indent=2)
            f.write("\n")
        print("wrote branding/derived/stamp.json")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
