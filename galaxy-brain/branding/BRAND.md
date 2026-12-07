# Galaxy Brain — brand

The concept, the voice, the palette with measured contrast, the mark direction, and the list of
things not to do. This file is the source of truth; README, docs site, and CLI output follow it.

## Concept

**Galaxy Brain** is a job runner that places headless agent and command work on whichever of your
machines actually fits it, then tells you the plain truth about what ran and what didn't. The name
is a joke at its own expense. "Galaxy brain" is internet shorthand for a take so overconfident it
has left orbit — and this is a tool whose entire personality is the opposite: **one attempt per
job, no retries, no live migration, no reconciliation loop deciding things behind your back**, and
a status section that leads with what is *not* built. The wit is the tension: a cosmic-genius name
on a system whose defining virtue is knowing its limits and refusing to overreach. Every surface
should carry that — reach for the star chart, not the glowing brain; the instrument, not the
hype.

The visual world is an **observatory**, not a sci-fi poster: deep-space indigo, starlight text, one
precise instrument-violet accent, and a signal-cyan reserved for measured facts (test counts,
timings, verified claims). Placement — the product's core act, lighting up the one machine that
wins a job's claim — is the mark: a field of nodes with exactly one lit.

## Voice

**Measured, honest, dry.** Four words and the refusals:

- **Measured** — every claim is a number, a file, or a quoted command output. "1479 tests," not
  "well-tested." "41s on host-e," not "fast."
- **Honest** — the Status section leads with what isn't built. When a competitor is the right
  answer (k8s for real bin-packing), say so. Name what is unsigned, unproven, or pre-1.0.
- **Dry** — self-aware about the name, never zany. One well-placed line ("the galaxy-brained take
  is usually wrong; this one just runs your job on the right box") beats a paragraph of jokes.
- **Precise** — the vocabulary is fixed and consistent: *conductor, runner, job, claim, worktree,
  bus, session*. Never a synonym for effect.

**The voice refuses:** exclamation-point enthusiasm; the words *powerful, seamless, revolutionary,
effortless, blazing*; any claim the repo can't back with a test, a file, or a measured output; and
hiding the one-attempt/no-retry model to look more capable than it is. Not corporate-SaaS, not
neon-cyberpunk, not startup-breathless. Closest external calibrations: **Linear**'s spare
confidence and **Oh My Zsh**'s self-aware humor, run through an observatory log.

## Palette

A closed palette. Deep-space neutrals, one accent, one signal. Dark is the primary mode (the
observatory at night); light is a full first-class mirror. All ratios below are **measured** (WCAG
2.1 relative luminance) and every shipped text pair clears **AA-normal (≥ 4.5:1)**.

| Token | Hex | Role |
|---|---|---|
| `--void` | `#0B0E1A` | dark-mode background (deep-space indigo, not pure black) |
| `--panel` | `#171B2E` | dark-mode raised surface (cards, code blocks) |
| `--starlight` | `#E7E9F2` | dark-mode primary text |
| `--muted-dark` | `#9AA0BE` | dark-mode secondary text |
| `--paper` | `#F7F8FB` | light-mode background (cool near-white) |
| `--ink` | `#14182A` | light-mode primary text |
| `--muted-light` | `#565D77` | light-mode secondary text |
| `--accent` | `#8B84F5` | instrument-violet — accent on dark (links, the lit node, focus) |
| `--accent-deep` | `#4B3FC4` | instrument-violet for light-mode (links/buttons on paper) |
| `--signal` | `#5AD6E0` | signal-cyan — reserved for **measured facts only** (counts, timings, verified) |

**Measured contrast (foreground on background):**

| Pair | Ratio | Grade |
|---|---|---|
| `ink` on `paper` | 16.56 : 1 | AAA |
| `muted-light` on `paper` | 6.13 : 1 | AA |
| `accent-deep` on `paper` | 7.04 : 1 | AA |
| `paper` on `accent-deep` (button) | 7.04 : 1 | AA |
| `starlight` on `void` | 15.88 : 1 | AAA |
| `starlight` on `panel` | 14.06 : 1 | AAA |
| `muted-dark` on `void` | 7.46 : 1 | AA |
| `accent` on `void` | 6.15 : 1 | AA |
| `accent` on `panel` | 5.45 : 1 | AA |
| `void` on `accent` (button) | 6.15 : 1 | AA |
| `signal` on `void` | 11.11 : 1 | AAA |

Regenerate this table with `python3 branding/contrast.py` — it fails CI if any shipped pair drops
below AA. Never ship a pair not in this table.

## Name treatment

- **Prose:** `Galaxy Brain`, title case, two words. Never `GalaxyBrain`, never `galaxy brain`
  lowercased mid-sentence, never `GB` as the prose name.
- **Slug / repo / URLs / paths:** `galaxy-brain`.
- **Python package:** `galaxybrain` (hyphens illegal in imports) — this spelling appears in code
  only, never in prose.
- **Commands:** `gb` (CLI), `gbd` (runner daemon), `gb-mcp` (MCP server). Lowercase, always as
  code.
- First mention in a document may gloss the joke once ("Galaxy Brain — named against its own
  better judgment"); after that, just the name.

## Mark & wordmark

- **Mark — "the lit node."** A small field of faint nodes on orbital rings (the galaxy), with
  **exactly one node lit** in `--accent` (the runner that won the claim). It reads as galaxy, as a
  neural graph, and as the product's actual job — placement — at once. Geometric and precise, drawn
  as if plotted, not painted. No glow-blur, no gradient nebula, no literal cartoon brain.
- **Wordmark:** `Galaxy Brain` set in **Space Grotesk Medium**, tight tracking, with the mark to
  its left. A monochrome variant (starlight on void / ink on paper) must work with no color at all;
  the lit node is the only place accent appears.
- **Light & dark variants** are mandatory, wired via `<picture>` + `prefers-color-scheme`. SVG
  masters live in `branding/`; favicons, apple-touch-icon, and the 1280×640 OG card are **generated
  by `branding/build.py`**, never hand-exported.

## Typography

- **Display / wordmark:** **Space Grotesk** (SIL OFL 1.1) — geometric, precise, literally
  space-named; distinct from any other fleet face. Ship the OFL with the font files.
- **Mono / technical (code, CLI output, measured facts):** **IBM Plex Mono** (SIL OFL 1.1). The
  observatory-log texture; all `--signal` facts render in mono.
- **Body:** system-ui stack (`-apple-system, Segoe UI, Roboto, sans-serif`) — no webfont cost on
  the reading path; **Inter** (OFL) permitted where a heavier body voice is wanted, subset if so.
- Fonts used in the wordmark ship as converted **outlines** in the SVG masters, so the wordmark
  renders with no font dependency.

## What not to do

- **No glowing cartoon brain, no purple nebula gradients, no lens flares.** The name invites exactly
  that; refusing it is the brand. Star charts and instrument plates, not sci-fi key art.
- **No `--signal` cyan on decoration.** It means "this is a measured fact." Using it for a random
  divider dilutes the one thing it signals.
- **No exclamation points in copy. No hype adjectives** (see Voice refusals).
- **No second accent color.** The palette is closed; a job runner does not need a rainbow.
- **Don't rename the role vocabulary** for variety — *conductor/runner/job/claim/bus* are fixed.
- **Don't drop a text pair that isn't in the contrast table**, and don't ship a pair below AA.
- **Don't lean on the meme.** One knowing line per page, maximum. The product's credibility is its
  restraint; a meme-dump spends it.

## File inventory (to be produced by Leg D — asset generation)

```
branding/
  BRAND.md            this file
  contrast.py         computes + checks the contrast table (CI gate)
  mark.svg            the lit-node mark, light/dark aware
  wordmark.svg        Galaxy Brain wordmark (outlined Space Grotesk)
  build.py            generates favicons, apple-touch-icon, 1280×640 OG card
  fonts/              Space Grotesk + IBM Plex Mono + their OFL license text
  derived/            generated rasters (git-checked, staleness-gated)
```
