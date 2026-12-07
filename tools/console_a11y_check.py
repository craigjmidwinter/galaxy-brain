#!/usr/bin/env python3
"""console_a11y_check.py: the operator console stays keyboard- and screen-reader-usable, and readable in BOTH themes.

    python3 tools/console_a11y_check.py              exit 1 on any finding
    python3 tools/console_a11y_check.py --selftest   the check, proven against planted faults

Reads brainstem/web/ui/console.{html,css,js} as text (nothing is run) and fails when:

  * CONTRAST: any text colour token is under 4.5:1 against a background it is drawn on (the page, a panel, the banner,
    a button), or the focus ring is under 3:1 against the page and panel, in the dark theme AND in the light theme.
    The light tokens are declared twice (for the OS preference and for an explicit data-theme="light"); the two copies
    must be identical. Measured with the WCAG 2 relative-luminance formula, not eyeballed;
  * LANDMARKS: not exactly one h1; no header, main and footer; a section with no accessible name (aria-labelledby that
    resolves to its h2); a skip link that is not the first focusable thing or whose target does not exist;
  * CONTROLS: a select, textarea or button with no accessible name (a label for=, an aria-label, or its own text); a
    positive tabindex (it reorders Tab away from the page's order);
  * FOCUS: the stylesheet has no :focus-visible rule covering a, select, textarea and button, or removes the outline
    with nothing in its place;
  * GLYPHS: console.js draws a status glyph (class "glyph") without aria-hidden, so a screen reader would read "●" or
    "◌" as a symbol where the words beside it already say the state.
  * THE COCKPIT'S INBOX FIND: the asks search box has no <label for>, a chip is not a button with aria-pressed, or the
    highlight on the ask just opened is colour alone (no outline, or no words).
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "brainstem", "web", "ui")
TEXT_TOKENS = ("ink", "ink-2", "muted", "working", "needs", "idle", "done", "silent", "unknown")
# the backgrounds each text token is drawn on; ink also sits on a button, idle on the banner
ON = {"bg": TEXT_TOKENS, "panel": TEXT_TOKENS, "banner": ("idle", "ink"), "line": ("ink",)}
MIN_TEXT, MIN_RING = 4.5, 3.0


def _lin(c):
    c /= 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hexcolor):
    h = hexcolor.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _tokens(block):
    return dict(re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{3,6})\b", block))


def themes(css):
    """{'dark': {token: hex}, 'light': {...}, 'light_copies': [..]} from the stylesheet's three declarations."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    root = re.search(r":root\s*\{([^}]*)\}", css)
    dark = _tokens(root.group(1)) if root else {}
    media = re.search(r"@media\s*\(prefers-color-scheme:\s*light\)\s*\{\s*:root:not\(\[data-theme=\"dark\"\]\)\s*\{([^}]*)\}",
                      css)
    explicit = re.search(r":root\[data-theme=\"light\"\]\s*\{([^}]*)\}", css)
    copies = [_tokens(m.group(1)) for m in (media, explicit) if m]
    light = dict(dark)
    if copies:
        light.update(copies[0])
    return {"dark": dark, "light": light, "light_copies": copies}


def contrast_findings(css):
    out = []
    t = themes(css)
    if len(t["light_copies"]) != 2:
        out.append("console.css must declare the light theme twice: for prefers-color-scheme: light (unless "
                   "data-theme=\"dark\") and for data-theme=\"light\"; found %d" % len(t["light_copies"]))
    elif t["light_copies"][0] != t["light_copies"][1]:
        out.append("the two light-theme declarations differ: %s" % sorted(
            set(t["light_copies"][0].items()) ^ set(t["light_copies"][1].items())))
    for name in ("dark", "light"):
        tok = t[name]
        for bg, fgs in ON.items():
            for fg in fgs:
                a, b = tok.get("--" + fg), tok.get("--" + bg)
                if not a or not b:
                    out.append("%s theme: --%s or --%s is not defined" % (name, fg, bg))
                    continue
                r = contrast(a, b)
                if r < MIN_TEXT:
                    out.append("%s theme: --%s %s on --%s %s is %.2f:1, under %.1f:1" % (name, fg, a, bg, b, r, MIN_TEXT))
        ring = tok.get("--focus")
        if not ring:
            out.append("%s theme: --focus (the focus ring colour) is not defined" % name)
        else:
            for bg in ("bg", "panel"):
                r = contrast(ring, tok.get("--" + bg, "#000000"))
                if r < MIN_RING:
                    out.append("%s theme: the focus ring %s on --%s is %.2f:1, under %.1f:1" % (name, ring, bg, r, MIN_RING))
    return out


def contrast_table(css):
    """The measured ratios as a Markdown table: every text token on every background the check holds it to,
    and the focus ring, in both themes. `--table` prints it; brainstem/docs/CONSOLE.md records a snapshot."""
    t = themes(css)
    rows = ["| text | on | dark | light | needs |", "|---|---|---|---|---|"]
    for bg, fgs in ON.items():
        for fg in fgs:
            r = [contrast(t[n]["--" + fg], t[n]["--" + bg]) for n in ("dark", "light")]
            rows.append("| `--%s` | `--%s` | %.2f:1 | %.2f:1 | %.1f:1 |" % (fg, bg, r[0], r[1], MIN_TEXT))
    for bg in ("bg", "panel"):
        r = [contrast(t[n]["--focus"], t[n]["--" + bg]) for n in ("dark", "light")]
        rows.append("| focus ring `--focus` | `--%s` | %.2f:1 | %.2f:1 | %.1f:1 |" % (bg, r[0], r[1], MIN_RING))
    return "\n".join(rows)


class _Tags:
    """Just enough HTML: (tag, attrs, text-after) for every start tag, in order."""
    def __init__(self, html):
        html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
        self.tags = []
        for m in re.finditer(r"<([a-zA-Z][\w-]*)([^>]*)>", html):
            attrs = dict((k.lower(), v) for k, _q, v in re.findall(r"([\w:-]+)\s*=\s*([\"'])(.*?)\2", m.group(2)))
            for k in re.findall(r"\s([\w-]+)(?=\s|$)", m.group(2) + " "):
                attrs.setdefault(k.lower(), "")
            rest = html[m.end():m.end() + 200]
            self.tags.append((m.group(1).lower(), attrs, re.split(r"<", rest, 1)[0].strip()))


def structure_findings(html):
    out = []
    tags = _Tags(html).tags
    names = [t[0] for t in tags]
    if names.count("h1") != 1:
        out.append("the page needs exactly one h1 (found %d)" % names.count("h1"))
    for landmark in ("header", "main", "footer"):
        if landmark not in names:
            out.append("the page has no <%s> landmark" % landmark)
    ids = {t[1]["id"] for t in tags if t[1].get("id")}
    h2ids = {t[1]["id"] for t in tags if t[0] == "h2" and t[1].get("id")}
    for tag, attrs, _t in tags:
        if tag == "section":
            lab = attrs.get("aria-labelledby", "")
            if not lab or lab not in h2ids:
                out.append("section #%s has no accessible name: aria-labelledby must point at its h2 id (got %r)"
                           % (attrs.get("id", "?"), lab))
    labels_for = {t[1].get("for") for t in tags if t[0] == "label" and t[1].get("for")}
    for tag, attrs, text in tags:
        if tag in ("select", "textarea", "button", "input") and attrs.get("type") != "hidden":
            named = attrs.get("aria-label") or attrs.get("aria-labelledby") or attrs.get("id") in labels_for \
                or (tag == "button" and text)
            if not named:
                out.append("<%s id=%s> has no accessible name (label for=, aria-label, or its own text)"
                           % (tag, attrs.get("id", "?")))
        if attrs.get("tabindex", "0").lstrip("-").isdigit() and int(attrs.get("tabindex", "0")) > 0:
            out.append("<%s> has a positive tabindex, which reorders Tab away from the page's order" % tag)
    focusables = [t for t in tags if t[0] in ("a", "select", "textarea", "button", "input")]
    first = focusables[0] if focusables else None
    if first is None or first[0] != "a" or not first[1].get("href", "").startswith("#") or \
            first[1]["href"][1:] not in ids:
        out.append("the first focusable element must be a skip link to an id that exists (href=\"#main\")")
    return out


def focus_findings(css):
    code = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out = []
    rules = re.findall(r"([^{}]*:focus-visible[^{}]*)\{([^}]*)\}", code)
    selectors = [x.strip() for sel, _ in rules for x in sel.split(",") if x.strip()]
    for el in ("a", "select", "textarea", "button", "summary"):
        if not any(x == ":focus-visible" or x.split()[-1] == el + ":focus-visible" for x in selectors):
            out.append("no :focus-visible rule for %s" % el)
    if not any(re.search(r"outline\s*:\s*(?!none|0)", body) for _, body in rules):
        out.append(":focus-visible does not draw an outline")
    if re.search(r"outline\s*:\s*(none|0)\b", re.sub(r"[^{}]*:focus-visible[^{}]*\{[^}]*\}", "", code)):
        out.append("an `outline: none` removes the browser's focus ring somewhere without a replacement")
    return out


def glyph_findings(js):
    out = []
    for m in re.finditer(r"""el\(\s*["']span["']\s*,\s*["']glyph[^"']*["']\s*[,)]""", js):
        out.append("console.js draws a glyph span (%r) without aria-hidden" % m.group(0)[:40])
    if "aria-hidden" not in js:
        out.append("console.js never sets aria-hidden on a glyph")
    return out


# ---- the cockpit (app.css): every text colour on what it is drawn on, in the dark theme and, once app.css declares
# one, in the light theme. The light tokens follow console.css's pattern: declared twice (for the OS preference unless
# data-theme="dark", and for an explicit data-theme="light"), the two copies identical, each overriding :root.
APP_BGS = ("--void", "--panel", "--raised")      # the page, the rail and cards, the composer and buttons
APP_LIGHT_MEDIA = r"@media\s*\(prefers-color-scheme:\s*light\)\s*\{\s*:root:not\(\[data-theme=\"dark\"\]\)\s*\{([^}]*)\}\s*\}"
APP_LIGHT_EXPLICIT = r":root\[data-theme=\"light\"\]\s*\{([^}]*)\}"


def _raw(block):
    return dict((k, v.strip()) for k, v in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block))


def app_light_copies(css):
    """[{token: raw value}] for each light-theme declaration in app.css: 0 (dark only) or, correctly, 2."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [_raw(m.group(1)) for rx in (APP_LIGHT_MEDIA, APP_LIGHT_EXPLICIT) for m in re.finditer(rx, css)]


def app_tokens(css, over=None):
    """{token: '#rrggbb'} from app.css's :root (with `over`, a light copy, laid on top), `var(--x)` aliases resolved
    (rgba values are left out)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    root = re.search(r":root\s*\{([^}]*)\}", css)
    raw = _raw(root.group(1)) if root else {}
    raw.update(over or {})
    out = {}
    for name in raw:
        v, seen = raw[name].strip(), set()
        while v.startswith("var(") and v not in seen:
            seen.add(v)
            v = raw.get(re.match(r"var\((--[\w-]+)\)", v).group(1), "").strip()
        if re.fullmatch(r"#[0-9a-fA-F]{3,6}", v):
            out[name] = v
    return out


def _resolve(value, tok):
    value = value.strip()
    m = re.fullmatch(r"var\((--[\w-]+)\)", value)
    if m:
        return tok.get(m.group(1))
    return value if re.fullmatch(r"#[0-9a-fA-F]{3,6}", value) else None


def app_findings(css):
    """Every `color:` in app.css is >= 4.5:1 against the background its own rule paints, or, where the rule paints
    none, against each of --void, --panel and --raised; the :focus-visible ring is >= 3:1 on --void and --panel. In
    the dark theme, and in the light theme when app.css declares one (both copies, identical)."""
    copies = app_light_copies(css)
    out = []
    if len(copies) not in (0, 2):
        out.append("app.css must declare its light theme twice (for prefers-color-scheme: light unless "
                   "data-theme=\"dark\", and for data-theme=\"light\") or not at all; found %d" % len(copies))
    elif copies and copies[0] != copies[1]:
        out.append("app.css: the two light-theme declarations differ: %s" % sorted(set(copies[0].items()) ^ set(copies[1].items())))
    out += _app_theme_findings(css, app_tokens(css), "")
    if copies:
        out += _app_theme_findings(css, app_tokens(css, copies[0]), " (light)")
    return out


def _app_theme_findings(css, tok, theme):
    out = []
    for b in APP_BGS:
        if b not in tok:
            out.append("app.css%s: %s is not defined" % (theme, b))
    if out:
        return out
    code = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    code = re.sub(APP_LIGHT_MEDIA + "|" + APP_LIGHT_EXPLICIT, "", code)
    code = re.sub(r":root\s*\{[^}]*\}", "", code)
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", code):
        fgm = re.search(r"(?<![\w-])color\s*:\s*([^;]+)", body)
        if not fgm:
            continue
        fg = _resolve(fgm.group(1), tok)
        if not fg:
            continue                     # inherit, currentColor, transparent, rgba: nothing to measure here
        bgm = re.search(r"(?<![\w-])background(?:-color)?\s*:\s*([^;]+)", body)
        bg = _resolve(bgm.group(1), tok) if bgm else None
        for name, b in ([("its background", bg)] if bg else [(n, tok[n]) for n in APP_BGS]):
            r = contrast(fg, b)
            if r < MIN_TEXT:
                out.append("app.css%s %s: text %s on %s %s is %.2f:1, under %.1f:1"
                           % (theme, sel.strip().replace("\n", " ")[:60], fgm.group(1).strip(), name, b, r, MIN_TEXT))
    rings = re.findall(r"[^{}]*:focus-visible[^{}]*\{[^}]*outline\s*:\s*[^;]*?(var\(--[\w-]+\)|#[0-9a-fA-F]{3,6})", code)
    if not rings:
        out.append("app.css%s: no :focus-visible outline with a measurable colour" % theme)
    for ring in rings:
        rc = _resolve(ring, tok)
        for n in ("--void", "--panel"):
            if rc and contrast(rc, tok[n]) < MIN_RING:
                out.append("app.css%s: the focus ring %s on %s is %.2f:1, under %.1f:1" % (theme, ring, n, contrast(rc, tok[n]), MIN_RING))
    return out


# ---- the cockpit's Inbox find (cockpit asks, Part A): the search box has a visible label, each chip is a toggle button
# that says its state (aria-pressed), and the highlight on the ask just opened is not colour alone: an outline AND words.
def find_findings(html, css, js):
    out = []
    if not re.search(r'<label\b[^>]*\bfor="asks-q"', html) or 'id="asks-q"' not in html:
        out.append("index.html: the asks search box (#asks-q) has no <label for=asks-q>")
    chips = re.search(r'<div id="asks-chips"[^>]*>(.*?)</div>', html, flags=re.S)
    if not chips:
        out.append("index.html: the asks chips (#asks-chips) are missing")
    else:
        tags = re.findall(r"<(\w+)([^>]*)>", chips.group(1))
        names = [t for t, _ in tags]
        if len(names) != 4 or any(t != "button" for t in names) or any("aria-pressed=" not in a for _, a in tags):
            out.append("index.html: the four asks chips must each be a <button> with aria-pressed")
    code = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    flash = re.search(r"\.is-flash\s*\{([^}]*)\}", code)
    if not flash or not re.search(r"outline\s*:\s*[1-9]", flash.group(1)):
        out.append("app.css: the opened ask's highlight (.is-flash) draws no outline: colour alone does not say it")
    if "the ask you opened" not in js:
        out.append("app.js: the opened ask's highlight carries no words (\"the ask you opened\")")
    return out


def findings(html, css, js):
    return contrast_findings(css) + structure_findings(html) + focus_findings(css) + glyph_findings(js)


def read(name):
    with open(os.path.join(UI, name), encoding="utf-8") as f:
        return f.read()


def selftest():
    html, css, js = read("console.html"), read("console.css"), read("console.js")
    base = findings(html, css, js)
    assert base == [], "the real console must pass its own check: %s" % base
    assert abs(contrast("#000000", "#ffffff") - 21.0) < 0.01 and abs(contrast("#777777", "#ffffff") - 4.48) < 0.02
    planted = {
        "muted text too faint": (html, css.replace("--muted: ", "--muted: #444466; --x: "), js, "--muted"),
        "no focus ring colour": (html, css.replace("--focus:", "--focusx:"), js, "--focus"),
        "light copies differ": (html, css.replace("  --unknown: #4f5880; --focus: #2a50b8;\n}\n",
                                                  "  --unknown: #4f5880; --focus: #2a50b8; --ink: #111111;\n}\n", 1), js,
                                "differ"),
        "two h1": (html.replace('<h2 id="h-tree">Agents', '<h1 id="h-tree">Agents'), css, js, "exactly one h1"),
        "unnamed section": (html.replace(' aria-labelledby="h-tree"', ""), css, js, "no accessible name"),
        "unlabelled textarea": (html.replace(' aria-label="message"', ""), css, js, "no accessible name"),
        "positive tabindex": (html.replace("<select ", '<select tabindex="3" '), css, js, "positive tabindex"),
        "no skip link": (html.replace('class="skip"', 'class="x"').replace("<a ", "<span ", 1).replace("</a>", "</span>", 1),
                         css, js, "skip link"),
        "outline removed": (html, css + "\nbutton { outline: none; }\n", js, "outline: none"),
        "no focus-visible": (html, css.replace(":focus-visible", ":hover"), js, "focus-visible"),
        "bare glyph": (html, css, js.replace('"aria-hidden"', '"data-x"'), "aria-hidden"),
    }
    for what, (h, c, j, expect) in planted.items():
        got = findings(h, c, j)
        assert any(expect in g for g in got), "planted fault not caught (%s): %s" % (what, got)
    app = read("app.css")
    assert app_findings(app) == [], "the real cockpit must pass its own check: %s" % app_findings(app)
    app_planted = {
        "a faint muted token": (app.replace("--muted:   #9AA0BE", "--muted:   #4a4f66"), "under 4.5"),
        "a faint literal colour": (app + "\n.x { color: #333344; }\n", "under 4.5"),
        "a faint ring": (app.replace("--accent:  #8B84F5", "--accent:  #2a2d44"), "focus ring"),
    }
    # the light theme: a readable pair passes; a faint light token, a faint light ring, copies that differ and a
    # single copy are each caught
    # the readable pair is the dark palette restated (so every token the rules use has a value that passes); the faults
    # are laid on top of it
    light = "".join("  %s: %s;\n" % kv for kv in _raw(re.search(r":root\s*\{([^}]*)\}", re.sub(r"/\*.*?\*/", "", app, flags=re.S)).group(1)).items())
    # planted on the stylesheet WITHOUT its own light theme (if it has one), so the copies counted are the planted ones
    bare = re.sub(APP_LIGHT_MEDIA + "|" + APP_LIGHT_EXPLICIT, "", app)

    def with_light(media, explicit):
        return (bare + "\n@media (prefers-color-scheme: light) { :root:not([data-theme=\"dark\"]) {\n" + media + "} }\n"
                + ":root[data-theme=\"light\"] {\n" + explicit + "}\n")
    assert app_findings(with_light(light, light)) == [], "a readable light theme must pass: %s" % app_findings(with_light(light, light))
    faint = light.replace("  --muted: ", "  --muted: #3a3d52; --was-muted: ", 1)
    app_planted.update({
        "a faint light token": (with_light(faint, faint), "(light)"),
        "a faint light ring": (with_light(*[light.replace("  --accent: ", "  --accent: #262a40; --was-accent: ", 1)] * 2), "(light): the focus ring"),
        "light copies differ": (with_light(light, faint), "differ"),
        "one light copy": (bare + "\n:root[data-theme=\"light\"] {\n" + light + "}\n", "twice"),
    })
    for what, (c, expect) in app_planted.items():
        got = app_findings(c)
        assert any(expect in g for g in got), "planted cockpit fault not caught (%s): %s" % (what, got)
    idx, app_js = read("index.html"), read("app.js")
    assert find_findings(idx, app, app_js) == [], "the real Inbox find must pass: %s" % find_findings(idx, app, app_js)
    find_planted = {
        "an unlabelled search box": (idx.replace('for="asks-q"', 'for="x"'), app, app_js, "no <label"),
        "a chip without aria-pressed": (idx.replace('data-f="today" aria-pressed="false"', 'data-f="today"'), app, app_js, "aria-pressed"),
        "a chip that is a span": (idx.replace('<button type="button" data-f="open"', '<span data-f="open"', 1), app, app_js, "<button>"),
        "a colour-only highlight": (idx, app.replace("outline: 3px solid var(--amber)", "background: var(--amber-bg)"), app_js, "no outline"),
        "a highlight without words": (idx, app, app_js.replace("the ask you opened", "x"), "carries no words"),
    }
    for what, (h, c, j, expect) in find_planted.items():
        got = find_findings(h, c, j)
        assert any(expect in g for g in got), "planted Inbox fault not caught (%s): %s" % (what, got)
    return len(planted) + len(app_planted) + len(find_planted)


def main(argv):
    if argv[1:2] == ["--table"]:
        print(contrast_table(read("console.css")))
        return 0
    if argv[1:2] == ["--selftest"]:
        n = selftest()
        print("console_a11y_check: selftest ok (the real console and cockpit pass; %d planted faults each caught)" % n)
        return 0
    bad = findings(read("console.html"), read("console.css"), read("console.js")) + app_findings(read("app.css")) \
        + find_findings(read("index.html"), read("app.css"), read("app.js"))
    for b in bad:
        print(b)
    if bad:
        print("console_a11y_check: %d finding(s)" % len(bad))
        return 1
    app_light = "dark and light" if app_light_copies(read("app.css")) else "dark only: no light theme declared yet"
    print("console_a11y_check: ok (contrast >= 4.5:1 in both themes, landmarks and names, focus ring, glyphs hidden; "
          "the cockpit's app.css text >= 4.5:1 and ring >= 3:1, %s; the Inbox find labelled, its chips aria-pressed, its "
          "highlight an outline and words)" % app_light)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
