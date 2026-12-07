#!/usr/bin/env python3
"""Compute + check the Galaxy Brain palette's WCAG contrast (BRAND.md's shipped-pairs table).

Stdlib only, matching the repo. Prints the ratio table; exits 1 if any shipped text pair drops
below AA-normal (4.5:1), so CI catches a palette edit that quietly breaks contrast. The brand's
whole claim is measured honesty — an unmeasured contrast table would be exactly the kind of
adjective-standing-in-for-a-number the voice refuses.
"""
from __future__ import annotations

import sys

# The closed palette (BRAND.md). Token -> hex.
PALETTE = {
    "void": "#0B0E1A", "panel": "#171B2E", "starlight": "#E7E9F2", "muted-dark": "#9AA0BE",
    "paper": "#F7F8FB", "ink": "#14182A", "muted-light": "#565D77",
    "accent": "#8B84F5", "accent-deep": "#4B3FC4", "signal": "#5AD6E0",
}

# Every text/background pair that actually ships (foreground, background). Keep in lockstep with
# BRAND.md's contrast table — a pair rendered anywhere must appear here or it is unmeasured.
SHIPPED_PAIRS = [
    ("ink", "paper"), ("muted-light", "paper"), ("accent-deep", "paper"), ("paper", "accent-deep"),
    ("starlight", "void"), ("starlight", "panel"), ("muted-dark", "void"),
    ("accent", "void"), ("accent", "panel"), ("void", "accent"), ("signal", "void"),
]

AA_NORMAL = 4.5


def _linear(channel_255: int) -> float:
    c = channel_255 / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_str: str) -> float:
    h = hex_str.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def ratio(fg_hex: str, bg_hex: str) -> float:
    a, b = luminance(fg_hex), luminance(bg_hex)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def main() -> int:
    failures = []
    print("ratio    grade  pair")
    for fg, bg in SHIPPED_PAIRS:
        r = ratio(PALETTE[fg], PALETTE[bg])
        grade = "AAA" if r >= 7 else ("AA" if r >= AA_NORMAL else "FAIL")
        if r < AA_NORMAL:
            failures.append((fg, bg, r))
        print(f"{r:5.2f}:1  {grade:5}  {fg} on {bg}")
    if failures:
        print("\nFAIL: %d shipped pair(s) below AA-normal (%.1f:1):" % (len(failures), AA_NORMAL))
        for fg, bg, r in failures:
            print(f"  {fg} on {bg}: {r:.2f}:1")
        return 1
    print("\nok: all %d shipped pairs clear AA-normal" % len(SHIPPED_PAIRS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
