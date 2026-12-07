#!/usr/bin/env python3
"""Measure WCAG 2.1 contrast ratios for the Mind's Eye palette.

Every ratio published in branding/BRAND.md comes out of this script. If a
colour changes, re-run it and paste the table back; a hand-typed ratio is a
defect, because it is a claim nobody measured.

    python3 branding/contrast.py            # print the table
    python3 branding/contrast.py --check    # exit 1 if a REQUIRED pair fails

`--check` is what makes the accessibility claim a gate rather than a sentence.
"""
import sys

PALETTE = {
    "spruce":    "#0D1512",   # ground. The unlit workbench.
    "surface":   "#14201C",   # a panel sitting on the ground
    "rule":      "#4C6B5F",   # the divider BETWEEN PANES. It separates one live
                              # conversation from the next, so it carries information and is
                              # gated at the 3.0 non-text floor rather than left ungated
    "moss":      "#7C9188",   # muted text: labels, slot ids, inactive
    "linen":     "#E4EDE8",   # primary text
    "brass":     "#C8933A",   # the accent. Fittings, not decoration.
    "ember":     "#D7614A",   # ONE signal only: a pane is borrowed and out on loan
}

# (foreground, background, kind, note). `kind` picks the floor, because "does this
# carry information" and "is this text" are two different questions and the first
# draft of this file conflated them: the divider was marked not-required, gated at
# nothing, and sat at 1.40:1 — invisible — while the table printed FAIL beside it.
# Every pair here is gated. What changes is WHICH floor applies.
PAIRS = [
    ("linen",  "spruce",  "text",    "primary text on the ground"),
    ("linen",  "surface", "text",    "primary text on a panel"),
    ("moss",   "spruce",  "text",    "labels and slot ids"),
    ("moss",   "surface", "text",    "labels on a panel"),
    ("brass",  "spruce",  "text",    "accent text and rules on the ground"),
    ("brass",  "surface", "text",    "accent on a panel"),
    ("ember",  "spruce",  "text",    "the borrowed-pane signal"),
    ("spruce", "brass",   "text",    "knocked-out text inside a brass badge"),
    # REQUIRED even though it is non-text: this divider is what tells you where one
    # borrowed conversation ends and the next begins. The first draft of this palette had it
    # at #23332D — 1.40:1, invisible — and the script printed FAIL beside "required: no",
    # which is how a decorative-looking line becomes an unreadable one nobody gated.
    ("rule",   "spruce",  "nontext", "the divider between two live panes"),
]

# Non-text UI (rules, borders, focus rings) needs 3.0 under WCAG 2.1 1.4.11;
# body text needs 4.5. Large text would allow 3.0 but nothing here ships as
# large-only, so the stricter floor is used everywhere text is involved.
FLOOR_TEXT = 4.5
FLOOR_NONTEXT = 3.0


def srgb_to_linear(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hexcode):
    h = hexcode.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * srgb_to_linear(r) + 0.7152 * srgb_to_linear(g) + 0.0722 * srgb_to_linear(b)


def ratio(fg, bg):
    l1, l2 = luminance(fg), luminance(bg)
    lo, hi = sorted((l1, l2))
    return (hi + 0.05) / (lo + 0.05)


def grade(r):
    return "AAA" if r >= 7.0 else "AA" if r >= 4.5 else "AA-large" if r >= 3.0 else "FAIL"


def main(argv):
    check = "--check" in argv
    failed = []
    print("| pair | ratio | grade | floor | what it carries |")
    print("|---|---|---|---|---|")
    for fg, bg, kind, note in PAIRS:
        r = ratio(PALETTE[fg], PALETTE[bg])
        floor = FLOOR_TEXT if kind == "text" else FLOOR_NONTEXT
        if r < floor:
            failed.append((fg, bg, r, floor))
        print("| `%s` on `%s` | **%.2f:1** | %s | %.1f (%s) | %s |"
              % (fg, bg, r, grade(r), floor, kind, note))
    print()
    for name, value in PALETTE.items():
        print("- `%-8s` `%s`" % (name, value))
    if check:
        if failed:
            for fg, bg, r, floor in failed:
                sys.stderr.write("FAIL %s on %s: %.2f:1 is below the %.1f floor\n"
                                 % (fg, bg, r, floor))
            return 1
        print("\nevery pair passes its floor")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
