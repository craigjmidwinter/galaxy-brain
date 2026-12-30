#!/usr/bin/env python3
"""eye_grep_gate.py: the source rules of eye-go (EPIC-eye-core EC-90; acceptance A6 and A10).

    tools/eye_grep_gate.py [--root DIR]    scan DIR (default minds-eye/eye-go)
    tools/eye_grep_gate.py --selftest      plant one violation of each rule and see it caught

Every .go file is scanned, tests included, except under vendor/ and testdata/. Comments are not
scanned. One line per hit, `path:line: rule: what`; exit 1 if there is any.

A6 (no multiplexer argv except the attach):
  mux      tmux, psmux, pmux or wezterm, as a word in a string literal, outside _test.go files,
           internal/fakestemd (contract data), internal/attach/argv.go and internal/stemd/mux.go
           (the constants for stemd's mux.name values)
  exec     os/exec imported outside internal/attach, internal/pty, internal/slot, internal/opener
  argv     stem-*, cockpit, gb or fab as the first element of an argv literal

SC-00 (the live pin and main differ; no eye code depends on either side of the difference):
  pin      lan_suppressed or overview_origin (LanSuppressed, OverviewOrigin) in a string literal or
           identifier, outside _test.go files

A10. PRODUCT decision 12, the "MOVE OUT" paragraph:

  MOVE OUT: decisions that are not tied to a session. Artifacts, the status-page and ask-hunter
  project, and the Overview board-feed parts are not eye features. eye reads pins and waiting work
  from stemd only; it builds no artifact or status-page surface of its own.

  word     one of A10_WORDS in a string literal or identifier (identifiers also match without
           their '-' and '_': BoardFeed is board_feed)
  path     a string literal that is a request path outside the contract's two scope rows
           (EPIC-stemd-contracts, "The scope table"), outside _test.go files (a test that asserts
           a refusal must name the route)
"""

import argparse
import os
import re
import sys
import tempfile

MUX = re.compile(r"(?<![A-Za-z0-9])(tmux|psmux|pmux|wezterm)(?![A-Za-z0-9])", re.I)
PIN = re.compile(r"lan_?suppressed|overview_?origin", re.I)
MUX_FILES = {"internal/attach/argv.go", "internal/stemd/mux.go"}
MUX_PACKAGE = "internal/fakestemd"
EXEC_PACKAGES = {
    "internal/attach",  # the argv attach.Argv returned, for the full-screen handoff (WR-05)
    "internal/pty",     # the same argv, or a slot's, as a pty child (ET-02)
    "internal/slot",    # the operator's own command for a slot (ET-06)
    "internal/opener",  # the platform's opener with one http(s) URL (RO-08, SH-08)
}
A10_WORDS = ("artifact", "stem-artifact", "artifact-push", "stem-status", "status-page",
             "board-feed", "board_feed", "REQUESTS_URL", "BOARD_ANSWERS_ENABLED",
             "overview_actor", "digest")
EXACT_PATHS = {"/api/" + p for p in (
    "health", "fleet", "federation", "sessions-index", "focus", "asks", "board", "requests",
    "decided", "queue", "bus", "send")} | {"/events"}
# The routes with a <x> segment; a literal may be the prefix that x is appended to.
PARAM_PATHS = (re.compile(r"/api/dialog/[^/]*"), re.compile(r"/api/screen/[^/]*(/stream)?"),
               re.compile(r"/api/requests/([^/]*(/respond)?)?"))

TOKEN = re.compile(r"""
    (?P<comment>//[^\n]*|/\*.*?\*/)
  | (?P<raw>`[^`]*`)
  | (?P<str>"(?:\\.|[^"\\\n])*")
  | (?P<rune>'(?:\\.|[^'\\\n])+')
  | (?P<ident>[^\W\d]\w*)
  | (?P<number>\d[\w.]*)
  | (?P<space>\s+)
  | (?P<punct>.)
""", re.X | re.S)
ESCAPE = re.compile(r"""\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U00[0-9a-fA-F]{6}|[0-7]{3}|.)""", re.S)
SIMPLE = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def unescape(body):
    def one(m):
        e = m.group(1)
        if e[0] in "xuU":
            return chr(int(e[1:], 16))
        if e[0] in "01234567" and len(e) == 3:
            return chr(int(e, 8))
        return SIMPLE.get(e, e)
    return ESCAPE.sub(one, body)


def tokens(source):
    """(kind, value, line) for every token but space and comments."""
    line = 1
    for m in TOKEN.finditer(source):
        kind, text = m.lastgroup, m.group()
        if kind == "str":
            yield "string", unescape(text[1:-1]), line
        elif kind == "raw":
            yield "string", text[1:-1], line
        elif kind not in ("space", "comment"):
            yield kind, text, line
        line += text.count("\n")


def imports(toks):
    """(path, line) for every import."""
    i = 0
    while i < len(toks):
        if toks[i][:2] == ("ident", "import"):
            i += 1
            group = i < len(toks) and toks[i][1] == "("
            while i < len(toks):
                kind, value, line = toks[i]
                i += 1
                if kind == "string":
                    yield value, line
                    if not group:
                        break
                elif group and value == ")":
                    break
        else:
            i += 1


def argv_heads(toks):
    """(first element, line) of every []string{...} literal and exec.Command call."""
    values = [t[1] for t in toks]
    for i, (kind, value, _) in enumerate(toks):
        j = None
        if value == "[" and values[i + 1:i + 4] == ["]", "string", "{"]:
            j = i + 4
        elif value == "[" and values[i + 1:i + 6] == [".", ".", ".", "]", "string"]:
            j = i + 7
        elif kind == "ident" and value == "Command" and values[i + 1:i + 2] == ["("]:
            j = i + 2
        elif kind == "ident" and value == "CommandContext" and values[i + 1:i + 2] == ["("]:
            depth = 0
            for k in range(i + 2, len(toks)):
                if values[k] in ("(", "[", "{"):
                    depth += 1
                elif values[k] in (")", "]", "}"):
                    depth -= 1
                elif values[k] == "," and depth == 0:
                    j = k + 1
                    break
        if j is not None and j < len(toks) and toks[j][0] == "string":
            yield toks[j][1], toks[j][2]


def forbidden_argv(head):
    name = head.replace("\\", "/").rsplit("/", 1)[-1]
    return name.startswith(("stem-", "gb ", "fab ", "cockpit ", "cockpit-")) or name in ("gb", "fab", "cockpit")


def a10_word(value, identifier):
    def fold(s):
        s = s.lower()
        return s.replace("-", "").replace("_", "") if identifier else s
    folded = fold(value)
    return next((w for w in A10_WORDS if fold(w) in folded), None)


def bad_path(value, client):
    path = value.split("?", 1)[0]
    request = re.match(r"/(api|events)(/|$)", path)
    # In the client itself, anything shaped like a route is a request path.
    if not request and not (client and re.match(r"/[a-z][a-z0-9_-]*(/|$)", path)):
        return False
    if client and path in ("/stream", "/respond"):
        return False
    return path not in EXACT_PATHS and not any(p.fullmatch(path) for p in PARAM_PATHS)


def scan_file(rel, source):
    toks = list(tokens(source))
    package = os.path.dirname(rel)
    test = rel.endswith("_test.go")
    client = package == "internal/stemd" and not test
    mux_ok = test or package == MUX_PACKAGE or rel in MUX_FILES
    for path, line in imports(toks):
        if path == "os/exec" and package not in EXEC_PACKAGES:
            yield line, "exec", "os/exec imported by " + (package or ".")
    for head, line in argv_heads(toks):
        if forbidden_argv(head):
            yield line, "argv", repr(head)
    for kind, value, line in toks:
        if kind == "string":
            m = MUX.search(value)
            if m and not mux_ok:
                yield line, "mux", repr(m.group())
            if not test and bad_path(value, client):
                yield line, "path", repr(value)
        if kind in ("string", "ident") and not test and PIN.search(value):
            yield line, "pin", "%r in %s" % (PIN.search(value).group(), kind)
        if kind in ("string", "ident"):
            word = a10_word(value, kind == "ident")
            if word:
                yield line, "word", "%r in %s %r" % (word, kind, value)


def scan(root):
    """The hits under root, and the number of files read."""
    hits, count = [], 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in ("vendor", "testdata", "dist"))
        for name in sorted(files):
            if not name.endswith(".go"):
                continue
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, encoding="utf-8", errors="replace") as f:
                source = f.read()
            count += 1
            hits.extend((rel, line, rule, what) for line, rule, what in scan_file(rel, source))
    return hits, count


def selftest():
    # (rule, file, source): each must give at least one hit of that rule.
    planted = [
        ("mux", "internal/x/a.go", 'var v = "%s"' % w) for w in ("tmux", "psmux", "pmux", "wezterm")
    ] + [
        ("mux", "internal/attach/other.go", "var v = `run tmux now`"),
        ("mux", "internal/x/a.go", r'var v = "t\x6dux"'),
        # The relaxations end where the ruling says: one file, one package, _test.go only.
        ("mux", "internal/stemd/client.go", 'var v = "tmux"'),
        ("mux", "internal/stemd/sub/mux.go", 'var v = "tmux"'),
        ("mux", "internal/fakestemd2/a.go", 'var v = "psmux"'),
        ("path", "internal/fakestemd/a.go", 'var v = "/api/pane/x"'),
        ("path", "internal/stemd/mux.go", 'var v = "/api/press"'),
        # The unrelaxed rules hold in the relaxed places too.
        ("exec", "internal/fakestemd/a_test.go", 'import "os/exec"'),
        ("argv", "internal/x/a_test.go", 'var v = []string{"gb"}'),
        ("word", "internal/fakestemd/a.go", 'var v = "artifact"'),
        ("word", "internal/x/a_test.go", "var digest = 1"),
        ("exec", "internal/x/a.go", 'import "os/exec"'),
        ("exec", "cmd/eye-go/a.go", 'import (\n"fmt"\nx "os/exec"\n)'),
        ("exec", "internal/attach/sub/a.go", 'import "os/exec"'),
        ("argv", "internal/x/a.go", 'var v = []string{"stem-send", "x"}'),
        ("argv", "internal/x/a.go", 'var v = []string{"cockpit"}'),
        ("argv", "internal/x/a.go", 'var v = []string{"gb ", "peers"}'),
        ("argv", "internal/x/a.go", 'var v = exec.Command("fab", "x")'),
        ("argv", "internal/x/a.go", 'var v = exec.CommandContext(context.TODO(), "/usr/bin/gb")'),
        ("path", "internal/x/a.go", 'var v = "/api/press"'),
        ("path", "internal/x/a.go", 'var v = "/api/screen/x/keys"'),
        ("path", "internal/stemd/a.go", 'var v = "/transcript"'),
        ("word", "internal/x/a.go", "var statusPage = 1"),
        ("word", "internal/x/a.go", "var boardFeedURL = 1"),
        ("pin", "internal/stemd/types.go", 'type H struct {\nX bool `json:"lan_suppressed"`\n}'),
        ("pin", "internal/stemd/types.go", 'type R struct {\nX string `json:"overview_origin,omitempty"`\n}'),
        ("pin", "internal/x/a.go", "var v = h.LanSuppressed"),
        ("pin", "internal/x/a.go", "var v = r.OverviewOrigin"),
        ("pin", "internal/fakestemd/a.go", 'var v = "lan_suppressed"'),
        ("pin", "cmd/eye-go/a.go", 'var v = m["overview_origin"]'),
    ] + [("word", "internal/x/a.go", 'var v = "x %s y"' % w) for w in A10_WORDS]
    clean = {
        "internal/attach/argv.go": 'import "os/exec"\nvar v = []string{"tmux", "attach"}',
        "internal/stemd/mux.go": 'const a, b, c, d = "tmux", "psmux", "pmux", "wezterm"',
        "internal/fakestemd/a.go": 'var v = "tmux"',
        "internal/x/a_test.go": 'var v = []string{"tmux", "/api/press", "/api/pane/x"}',
        "internal/pty/a.go": 'import "os/exec"',
        "internal/slot/a.go": 'import "os/exec"',
        "internal/opener/a.go": 'import "os/exec"\nvar v = []string{"xdg-open"}',
        "internal/x/a.go": '// tmux artifact digest\n/* os/exec "psmux" */\n'
                           'var v = []string{"fabric", ".cockpit", "/api/fleet", "/api/dialog/", '
                           '"/api/screen/a/stream", "/api/requests/a/respond", "/events", "Ptmux;"}\n'
                           "var r = '\"'",
        "internal/y/a_test.go": 'var v, LanSuppressed, OverviewOrigin = "lan_suppressed overview_origin", 1, 2',
        "internal/y/a.go": '// lan_suppressed overview_origin\nvar v = 1',
        "internal/y/testdata/a.go": 'var v = "overview_origin"',
        "vendor/v/a.go": 'var v = "tmux artifact"',
        "internal/x/testdata/a.go": 'var v = "tmux artifact"',
    }
    bad = []
    for rule, rel, source in planted:
        if not any(r == rule for _, r, _ in scan_file(rel, source)):
            bad.append("missed %s: %s: %r" % (rule, rel, source))
    with tempfile.TemporaryDirectory() as root:
        for rel, source in clean.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write(source + "\n")
        hits, count = scan(root)
        bad += ["false hit: %s:%d: %s: %s" % h for h in hits]
        if count != len(clean) - 3:
            bad.append("scanned %d files, want %d" % (count, len(clean) - 3))
    for b in bad:
        print(b)
    print("selftest %s: %d planted violations" % ("FAIL" if bad else "ok", len(planted)))
    return 1 if bad else 0


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=os.path.join(here, "..", "minds-eye", "eye-go"))
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    hits, count = scan(args.root)
    for h in hits:
        print("%s:%d: %s: %s" % h)
    print("eye_grep_gate: %d hit(s) in %d file(s)" % (len(hits), count))
    if count == 0:
        return 1
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
