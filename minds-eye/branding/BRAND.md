# Mind's Eye — brand

Written 2026-08-25. Checked against every other fleet brand before a colour was
chosen; the sameness audit is at the bottom, because a brand that was not
compared to its siblings is a template with a different accent.

## The concept, in one paragraph

**A workbench, not a monitor wall.** Every other tool that arranges terminals
shows you *pictures* of things happening elsewhere — a dashboard, a grid of
feeds, a wall of screens. Mind's Eye does the opposite and it is the whole
product: it **moves the real pane in**. What you are looking at is not a view of
the conversation, it is the conversation, carried here by tmux and owing its
way home. So the visual language is a lit work surface with real objects placed
on it and one brass fitting holding each in place. Nothing in this brand is ever
allowed to depict a screen inside a screen.

The name follows from that. The mind's eye is where you hold an arrangement of
real things at once — not a camera, not a feed, not a monitor. It is the
vantage, and the vantage is the product.

## Voice

Plain, specific, and slightly wary. This tool can strand somebody's live
session, and its docs already say so in the first paragraph rather than the
troubleshooting appendix. That candour is the voice: state the dangerous thing
first, name what it costs, then show the command.

- **Say the hazard before the feature.** "A borrowed panel IS the conversation"
  comes before "and here is how to pin one".
- **Numbers, not adjectives.** Not "fast" — `196 tests in 0.008s`. Not
  "reliable" — the parity table with what has and has not been measured.
- **Never claim parity that was not run.** The docs name which harness each
  result came from, because the alternative is the thing this project spent a
  day finding in other people's docs.
- **No exclamation marks, no "simply", no "just".** A tool that moves live
  conversations does not get to be breezy.

## Palette

Deep spruce ground, brass fittings, one ember signal. Measured with
`python3 branding/contrast.py`; every ratio below is produced by that script
and `--check` gates it, so the accessibility claim is a test rather than a
sentence.

| pair | ratio | grade | floor | what it carries |
|---|---|---|---|---|
| `linen` on `spruce` | **15.51:1** | AAA | 4.5 (text) | primary text on the ground |
| `linen` on `surface` | **14.03:1** | AAA | 4.5 (text) | primary text on a panel |
| `moss` on `spruce` | **5.53:1** | AA | 4.5 (text) | labels and slot ids |
| `moss` on `surface` | **5.00:1** | AA | 4.5 (text) | labels on a panel |
| `brass` on `spruce` | **6.79:1** | AA | 4.5 (text) | accent text and rules on the ground |
| `brass` on `surface` | **6.14:1** | AA | 4.5 (text) | accent on a panel |
| `ember` on `spruce` | **5.03:1** | AA | 4.5 (text) | the borrowed-pane signal |
| `spruce` on `brass` | **6.79:1** | AA | 4.5 (text) | knocked-out text inside a brass badge |
| `rule` on `spruce` | **3.16:1** | AA-large | 3.0 (nontext) | the divider between two live panes |

- `spruce ` `#0D1512` — the ground. The unlit workbench.
- `surface` `#14201C` — a panel resting on it.
- `rule   ` `#4C6B5F` — the divider between two live panes.
- `moss   ` `#7C9188` — labels, slot ids, anything inactive.
- `linen  ` `#E4EDE8` — primary text.
- `brass  ` `#C8933A` — the accent. Fittings that hold something, never decoration.
- `ember  ` `#D7614A` — **one meaning only**: a pane is borrowed and out on loan.

**`ember` is reserved.** It never means error, never means "new", never means
emphasis. If it appears anywhere that is not "this conversation is currently
living somewhere other than home", the palette has been misused, because the
one thing a reader must be able to trust at a glance is where their session is.

**A correction kept in the record.** The first draft of this palette had `rule`
at `#23332D` — **1.40:1**, effectively invisible — and marked it "not required"
so nothing gated it. The divider between two live conversations plainly carries
information, so the schema was changed to gate every pair and to pick the floor
by whether the pair is text (4.5) or non-text (3.0). The colour was raised
until it passed. That is exactly the failure this project spent a day
cataloguing elsewhere: a check that reported FAIL next to "required: no".

## Typography

- **Display / wordmark:** **Instrument Sans** (SIL OFL 1.1). An instrument is
  something you look through to see a real thing precisely, which is the
  product. Set tight, sentence case, never all-caps — the tool is a workbench,
  not a warning label. Ship the OFL alongside the font files.
- **Body:** the system stack. This project has no site yet and its docs are read
  on GitHub, so a webfont for body text would be weight for nothing.
- **Terminal captures:** whatever the reader's terminal uses. Captures are
  pasted verbatim and never re-set in a display face — a re-typeset terminal
  capture is a picture of output rather than output.

## The mark — drawn 2026-08-25

A **frame with one pane carried into it**: a simple rectangle, and a second
rectangle crossing the boundary so it sits half inside. Brass on spruce. The
crossing is the idea — the thing is *entering*, and it plainly came from
somewhere else and can go back.

`branding/mark.svg`, 788 bytes, one master in `currentColor`. Derived rasters
come from `python3 branding/build.py` and nowhere else; `--check` gates them
against a hash of the master.

The constraints below were the brief, and all of them were met:

- It must read at 16px. If the crossing is invisible in a favicon, the mark has
  failed at the only size a stranger meets first.
- One master in `currentColor` so light and dark come from the same file, and
  derived rasters from a committed build script. No hand-exported PNGs.
- **Never an eyeball.** The name is a figure of speech about holding an
  arrangement in view, and an eye glyph would make it a surveillance tool. It
  is the opposite: the panes stay yours and go home.

**How it is built.** The frame is one open path — it stops short on the right
edge and picks up again below, so the gap is real geometry rather than a shape
painted in the background colour. That matters for the `currentColor` rule: a
knocked-out version would need to know the ground, and the file would stop
working the moment it was placed on anything but spruce. The carried pane is a
single filled rect straddling the opening, `x=10` to `x=21` against a frame
edge at `x=15.5` — **exactly half in, half out**, by arithmetic rather than by
eye.

**A rejected alternative, kept because the reason is the useful part.** A
second version drew the inside half solid and the outside half as an outline —
"the part that is here is present, the part still out there is not yet". It is
the better idea and it is not what shipped. Rendered at 128px it reads
beautifully; rendered at 16px the outlined half fills in and the whole
distinction disappears, leaving something muddier than the plain version and
saying less. The brief says the mark must read at 16px because that is the only
size a stranger meets first, so the constraint decided it. Both were rendered
and compared as pixels before choosing; neither was chosen from a description.

**What the mark is not.** No eyeball, no lens, no aperture — the direction
rules all three out and none was drawn. It is also not a screen: the frame is
open, and an open frame cannot be a bezel.

## What not to do

1. **Never depict a screen inside a screen.** No monitor bezels, no browser
   chrome, no laptop mock-ups, no grid-of-feeds imagery. The product's entire
   claim is that these are not pictures of panes.
2. **Never use `ember` for anything but "borrowed".** See above.
3. **Never say "dashboard", "cockpit", "mission control", or "single pane of
   glass".** Two of those are other fleet projects' territory and all four
   describe watching a copy.
4. **No gradients on the ground.** The workbench is unlit and flat; the light
   comes from what is placed on it.
5. **Never re-typeset a terminal capture** into a display face, and never edit
   the words inside one. Captures are evidence.
6. **No eyeball, no telescope, no magnifying glass.** All three are
   surveillance metaphors and all three are wrong.

## Sameness audit — checked before choosing

The standard requires this comparison, and it is the reason the palette is
green. Fleet brands as of 2026-08-25:

| project | ground / accent | display face |
|---|---|---|
| Galaxy Brain | indigo void `#0B0E1A`, violet `#4B3FC4`, cyan `#5AD6E0` | Space Grotesk |
| mail-muncher | warm dark browns `#17130F`, `#482716` | Silkscreen |
| ripline | near-black teal `#0b0c10`, `#0B6D8A` | Chivo |
| katra / devlog | warm browns and rust `#8a3d24`, `#a99a80` | Fraunces |
| the portfolio review repo | greys, one blue pencil, deliberately no hot accent | — |
| **Mind's Eye** | **spruce `#0D1512`, brass `#C8933A`** | **Instrument Sans** |

Green was unclaimed and brass is unlike any accent above. Every display face in
the fleet is distinct, and Instrument Sans is not used by any of them. The
concept is checked too: Galaxy Brain is a *fabric* metaphor, Brainstem an
*anatomy* one, katra a *record*, mail-muncher a *creature*. A workbench is none
of those, and specifically is not a fifth variation on "control surface".

## Snags, open

- ~~**SNAG-001 — the mark is not drawn.**~~ **Closed 2026-08-25.**
  `branding/mark.svg`, `branding/build.py`, and six derived rasters under
  `branding/derived/` with a stamp. The stamp gate was tested by tampering with
  the master and confirming `--check` exits 1, because a gate that has never
  failed is a gate nobody has tested.
- **SNAG-002 — no wordmark asset,** so the README has no brand header. It
  currently opens with a plain `# Mind's Eye`, which is honest and plain rather
  than wrong.
- **SNAG-003 — Instrument Sans is chosen but not vendored.** No font files, no
  OFL copy in `branding/`, and nothing renders it yet.
- **SNAG-004 — half closed 2026-08-25.** Favicons (16, 32, `.ico`), an
  apple-touch icon, a light-ground variant and a 1280x640 OG card all exist and
  are generated. **The OG card carries the mark and no type**, which is honest
  rather than finished: a tagline would need the wordmark and the font files
  that SNAG-002 and SNAG-003 still owe. It stays open until it says something.
- **SNAG-005 — the palette has never been proven in a real layout.** It is
  measured for contrast and unproven in composition, which is a different
  claim. Say so until something is built with it.

  **Checked 2026-08-25, and it stays open on purpose.** The palette appears in
  exactly one place: the derived brand rasters. It has no surface in the
  product. `mindseye/pick.py` is the only rendered UI this tool has, and it
  draws with terminal attributes only — `A_BOLD`, `A_REVERSE`, `A_NORMAL`, with
  no `start_color` and no `init_pair` anywhere in the tree.

  **That is the right behaviour and closing this snag by colourizing it would
  be wrong.** This tool's premise is that it moves your real panes rather than
  showing pictures of them; a composer that repainted the surface around them
  in its own brand colours would be asserting exactly the ownership the concept
  refuses. Terminal attributes inherit whatever theme the reader already chose.
  So the snag stays open because the claim in it is still true — the palette is
  unproven in composition — and not because anyone forgot to wire it in. If a
  surface ever ships that legitimately carries brand colour, prove it there.
