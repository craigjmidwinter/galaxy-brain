"""Every relative link and file citation in this repo must resolve.

WHY THIS EXISTS, specifically. On 2026-08-25 nineteen working papers moved from the repo root
to `docs/notes/`. Before moving them the citations were counted with a regex for the *new*
path shape — which structurally cannot find a link that was never rewritten — and the count
came back "one link, safe to move". Four links in `docs/README.md` were written as
`../PROPOSALS-*.md`, the rewrite skipped them by design, and the narrow check could not see
them. They broke, and were found only by throwing the targeted check away and running a
repo-wide one.

That is the general failure and it recurred three times in one session: **verifying the part
you just touched instead of the whole class.** A one-off script that has to be remembered is
the same mistake with extra steps, so the repo-wide check lives here now.

Three classes, each a real defect that occurred:

  * relative markdown links resolve to a file that exists (the four above);
  * a link's `#anchor` into another markdown file matches a real heading there — a renamed
    heading makes the link a silent no-op that loads the page and reports nothing;
  * `docs/notes/*.md` citations in CODE resolve, in the repo-relative form the code
    convention uses. D-numbers and every measured hardware fact are cited from
    `galaxybrain/`, `bin/` and `install/` — so a future reorganisation breaks the code's own
    provenance trail, where no markdown link checker would ever look. (This docstring first
    wrote those two citations in the `docs/`-relative form that only works from inside
    `docs/`, and the test caught itself. Left recorded because that is the test working.)
"""
from __future__ import annotations

import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".install-stamps"}

MD_LINK = re.compile(r"\[[^\]]*\]\(\s*<?([^)>\s]+?)>?\s*(?:\"[^\"]*\")?\s*\)")
NOTE_CITATION = re.compile(r"(?<![\w/.-])((?:docs/)?notes/[A-Za-z0-9._-]+\.md)")
CODE_SUFFIXES = (".py", ".sh", ".yml", ".toml")
CODE_NAMES = ("gb", "gbd", "gb-mcp", "fab")


def walk(predicate):
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if predicate(name):
                yield os.path.join(root, name)


def read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def github_slug(heading):
    """GitHub's heading-anchor rule, enough of it for the links this repo actually writes."""
    text = heading.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    return re.sub(r"[\s_]+", "-", text)


def headings_of(path):
    slugs = set()
    for line in read(path).splitlines():
        if line.startswith("#"):
            slugs.add(github_slug(line.lstrip("#")))
        # Explicit anchors, which several docs use for stable deep links.
        for m in re.finditer(r'<a\s+(?:id|name)="([^"]+)"', line):
            slugs.add(m.group(1))
    return slugs


class RelativeLinksResolveTest(unittest.TestCase):

    def test_every_relative_markdown_link_points_at_something_that_exists(self):
        broken = []
        checked = 0
        for path in walk(lambda n: n.endswith(".md")):
            for m in MD_LINK.finditer(read(path)):
                href = m.group(1)
                if href.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target = href.split("#", 1)[0]
                if not target:
                    continue
                checked += 1
                resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
                if not os.path.exists(resolved):
                    broken.append("%s -> %s" % (os.path.relpath(path, REPO), href))
        self.assertTrue(checked > 50, "only %d links found — the extractor is probably wrong, "
                                      "which would make this test pass by seeing nothing" % checked)
        self.assertEqual([], broken, "broken relative links:\n  " + "\n  ".join(broken))

    def test_every_anchor_into_another_markdown_file_is_a_real_heading(self):
        broken = []
        checked = 0
        for path in walk(lambda n: n.endswith(".md")):
            for m in MD_LINK.finditer(read(path)):
                href = m.group(1)
                if href.startswith(("http://", "https://", "mailto:")) or "#" not in href:
                    continue
                target, anchor = href.split("#", 1)
                if not target or not target.endswith(".md") or not anchor:
                    continue
                resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
                if not os.path.exists(resolved):
                    continue                      # the other test owns that failure
                checked += 1
                if anchor not in headings_of(resolved):
                    broken.append("%s -> %s (no such heading in %s)"
                                  % (os.path.relpath(path, REPO), href,
                                     os.path.relpath(resolved, REPO)))
        # Only a couple of cross-file anchors exist today, so say so out loud: without this
        # the test would keep passing if the extractor ever stopped matching anything.
        self.assertTrue(checked > 0, "no cross-file anchors found — the extractor is wrong, or "
                                     "the last such link was removed; do not leave this silent")
        self.assertEqual([], broken, "links to headings that do not exist:\n  "
                                     + "\n  ".join(broken))

    def test_every_notes_citation_in_code_resolves(self):
        """Code cites repo-relative, per the convention in galaxybrain/labels.py."""
        broken = []
        checked = 0

        def is_code(name):
            return name.endswith(CODE_SUFFIXES) or name in CODE_NAMES

        for path in walk(is_code):
            for m in NOTE_CITATION.finditer(read(path)):
                ref = m.group(1)
                checked += 1
                if not os.path.exists(os.path.join(REPO, ref)):
                    broken.append("%s -> %s" % (os.path.relpath(path, REPO), ref))
        self.assertTrue(checked > 0, "no notes/ citations found in code — if the last one was "
                                     "removed deliberately, remove this assertion with it")
        self.assertEqual([], broken, "code cites files that do not exist:\n  "
                                     + "\n  ".join(broken))


class PublishedInterfaceIsDocumentedTest(unittest.TestCase):
    """`docs/EVENTS.md` and `docs/API.md` are consumed by a UI in ANOTHER repo.

    Both say so in their own opening lines — EVENTS.md is "the interface the cockpit's UI half
    is built from, in a different repo, by someone who cannot ask questions here". That makes a
    missing state or route a defect with a remote victim who has no way to notice except at
    runtime.

    It had already happened. `events.ALL_STATES` grew a fourth family — `envelope-admitted` and
    `envelope-refused`, the admission envelope's audit trail — and EVENTS.md documented three
    families for as long as that was true. A consumer built from the page would have met two
    states it had no case for. Found 2026-08-25 by diffing the module against the document,
    which is what this test now does on every run.
    """

    def test_every_event_state_appears_in_the_event_reference(self):
        from galaxybrain import events

        doc = read(os.path.join(REPO, "docs", "EVENTS.md"))
        missing = [state for state in events.ALL_STATES if state not in doc]
        self.assertEqual([], missing,
                         "states a consumer can receive but docs/EVENTS.md never names: %s. "
                         "That file's whole claim is 'complete enough to write a consumer "
                         "against without reading the code'." % missing)

    def test_every_served_route_appears_in_the_api_reference(self):
        from galaxybrain import api

        doc = read(os.path.join(REPO, "docs", "API.md"))
        missing = [r.path for r in api.ROUTES if r.path not in doc]
        self.assertEqual([], missing,
                         "routes served but absent from docs/API.md: %s" % missing)



    #: Read by the code but NOT this project's configuration surface, so absence from CLI.md
    #: is correct rather than a gap. Listed explicitly so the exclusion is a decision someone
    #: made, not a regex that happened to miss them.
    NOT_OUR_CONFIG = ("TERM", "TMUX", "TMUX_TMPDIR")

    def test_every_environment_variable_the_code_reads_is_documented(self):
        """`docs/CLI.md` §0.4 is where a reader goes to configure this thing.

        It listed FIVE variables while the code read nineteen — and one of the omissions was
        `GB_TMUX_SOCKET`, whose *legacy* spelling `FABRIC_TMUX_SOCKET` was the one documented.
        That is the same shape as the `gb selftest` bug that opened 2026-08-25: `GB_*` wins
        over `FABRIC_*`, so documenting only the legacy name tells a reader to set the one that
        loses.

        Scanned from source, excluding `tests/` — a test's own fixtures are not a configuration
        surface.
        """
        names = set()
        for path in walk(lambda n: n.endswith(".py") or n in CODE_NAMES):
            if os.path.relpath(path, REPO).startswith("tests" + os.sep):
                continue
            names |= set(re.findall(
                r"environ(?:\.get)?[\(\[][\"\']([A-Z][A-Z0-9_]+)[\"\']", read(path)))
        names -= set(self.NOT_OUR_CONFIG)
        self.assertTrue(len(names) > 10,
                        "found only %d environment variables — the extractor is probably "
                        "wrong, which would make this pass by seeing nothing" % len(names))
        doc = read(os.path.join(REPO, "docs", "CLI.md"))
        # Word-boundary, not substring: `n in doc` is satisfied by any LONGER name that
        # contains it, so a table row renamed to `FAB_WORKSPACE_ROOT_TYPO` would still pass
        # while documenting nothing. Found by trying exactly that against the first draft.
        missing = sorted(n for n in names
                         if not re.search(r"\b%s\b" % re.escape(n), doc))
        self.assertEqual([], missing,
                         "environment variables the code reads that docs/CLI.md §0.4 never "
                         "names: %s" % missing)

    def test_every_cli_subcommand_appears_in_the_cli_reference(self):
        """`docs/CLI.md` §0 calls itself "the exhaustive reference: every subcommand".

        It documented 15 of 19 until 2026-08-25. The four missing were `up`, `down`, `session`
        and `submit` — and `submit` is the entire admission-envelope door, so the CLI reference
        omitted the one command that decides whether a session may post at all.

        Read from `bin/gb`'s own parser rather than from a list here: a list would have to be
        updated by the same person who forgot to update the document.
        """
        source = read(os.path.join(REPO, "bin", "gb"))
        subcommands = sorted(set(re.findall(r'subs\.add_parser\("([a-z-]+)"', source)))
        self.assertTrue(len(subcommands) > 10,
                        "found only %d subcommands — the extractor is probably wrong, which "
                        "would make this test pass by seeing nothing" % len(subcommands))
        doc = read(os.path.join(REPO, "docs", "CLI.md"))
        missing = [c for c in subcommands if ("gb %s" % c) not in doc]
        self.assertEqual([], missing,
                         "subcommands `gb --help` advertises but docs/CLI.md never shows: %s"
                         % missing)

    def test_every_mcp_tool_appears_in_the_mcp_reference(self):
        """The MCP surface is consumed by agents in other processes, same as EVENTS.md's.

        Clean when checked on 2026-08-25 — all eight present, and the doc's "eight read tools"
        count matched. Asserted anyway: the value of these guards is on the day someone adds a
        ninth, not on the day they are written.
        """
        import importlib.machinery
        import importlib.util

        path = os.path.join(REPO, "bin", "gb-mcp")
        loader = importlib.machinery.SourceFileLoader("gb_mcp_for_docs", path)
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_loader("gb_mcp_for_docs", loader))
        loader.exec_module(module)
        names = [getattr(t, "name", None) or t["name"] for t in module.TOOLS]
        self.assertTrue(names, "no MCP tools found — the extractor is wrong")
        doc = read(os.path.join(REPO, "docs", "MCP.md"))
        missing = [n for n in names if n not in doc]
        self.assertEqual([], missing,
                         "MCP tools served but absent from docs/MCP.md: %s" % missing)

    def test_the_state_families_are_all_reachable_from_ALL_STATES(self):
        """The bug's actual shape: a new family added to the module and nowhere else.

        `ALL_STATES` is the concatenation the rest of the code and both guards above trust. A
        family defined but left out of it would be emitted, accepted by nothing, and invisible
        to the two tests above — so the concatenation itself is asserted rather than assumed.
        """
        from galaxybrain import events

        families = (events.JOB_STATES + events.SESSION_STATES
                    + events.FABRIC_STATES + events.ENVELOPE_STATES
                    + events.PROJECT_STATES + events.LANE_STATES
                    + events.LINK_STATES + events.KEY_STATES
                    + events.DEVICE_STATES)
        self.assertEqual(sorted(families), sorted(events.ALL_STATES),
                         "a state family is defined but not part of ALL_STATES (or vice "
                         "versa); everything downstream reads ALL_STATES")


class TestIsolationSetsBothSpellingsTest(unittest.TestCase):
    """Every test that redirects state must redirect BOTH spellings. CONTRACT §0 rule 2.

    THE MEASURED FAILURE. On 2026-08-25 `tests/test_dispatch.py` was fixed to set `GB_STATE`
    and `GB_BUS` alongside the legacy `FABRIC_*` pair, because `GB_*` wins and a developer who
    exported the current names silently defeated the sandbox. That fix was applied to ONE file.
    Twenty more had the identical hole, and it was not hypothetical: running
    `tests.test_placement` with `GB_STATE`/`GB_BUS` exported wrote `events.jsonl` and its lock
    file into the directory they pointed at. On a real machine those point at the live,
    append-only cockpit bus — the one thing §0 rule 2 says there is no second warning about.

    Fixing one instance and declaring the class closed is the recurring mistake of that
    session. This is the class, asserted.

    It covers CHILD processes too, for a reason worth keeping: mirroring only the parents broke
    twelve subprocess tests at once. A child configured with `FABRIC_*` while it INHERITS the
    parent's `GB_*` reads the PARENT's state, because `GB_*` still wins across the fork. Same
    trap, other direction.
    """

    #: Assignment, not read-back. `os.environ["FABRIC_BUS"]` inside an assertion reads what
    #: setUp wrote, and both spellings now name the same path.
    ASSIGN = re.compile(
        r'^[ \t]*(?:self\.env|env|os\.environ)\[(["\'])FABRIC_(STATE|BUS)\1\][ \t]*=',
        re.M)

    def test_no_test_file_redirects_only_the_legacy_spelling(self):
        offenders = []
        for path in walk(lambda n: n.startswith("test_") and n.endswith(".py")):
            text = read(path)
            if not self.ASSIGN.search(text):
                continue
            for kind in ("STATE", "BUS"):
                legacy = re.compile(
                    r'\[(["\'])FABRIC_%s\1\][ \t]*=' % kind).findall(text)
                current = re.compile(
                    r'\[(["\'])GB_%s\1\][ \t]*=' % kind).findall(text)
                if legacy and len(current) < len(legacy):
                    offenders.append("%s: %d FABRIC_%s assignment(s), %d GB_%s"
                                     % (os.path.relpath(path, REPO), len(legacy), kind,
                                        len(current), kind))
        self.assertEqual([], offenders,
                         "these redirect state with the LOSING spelling only, so a developer "
                         "with GB_STATE/GB_BUS exported runs them against real state "
                         "(CONTRACT §0 rule 2):\n  " + "\n  ".join(offenders))


class LegacyEnvNamesAreAlwaysPairedTest(unittest.TestCase):
    """Production code must read `GB_*` wherever it reads `FABRIC_*`. `GB_*` wins.

    THE CLASS, not an instance. `gb selftest` redirected only the legacy pair and failed on a
    clean install (`c5f8908`). Twenty-one test files did the same and could write to a real bus
    (`3831b09`). Then PRODUCTION code turned out to do it too: `runner.py` and `tui/observe.py`
    read only `FABRIC_TMUX_SOCKET` while `sessions.tmux_socket()` resolved `GB_TMUX_SOCKET`
    first — so an operator who set the CURRENT, documented spelling got sessions created on a
    labelled tmux server that the daemon's census and the TUI never looked at. Split brain on
    one variable, and the documentation I wrote the day before made setting that spelling more
    likely, not less.

    Both are fixed by calling one resolver instead of re-reading the environment, which is why
    this test looks for the raw read rather than for a missing pair: the correct shape is
    usually "do not read it here at all".
    """

    #: Read with no `GB_` twin, ON PURPOSE, with the reason. An exception nobody wrote down is
    #: indistinguishable from an oversight, which is how the ones above survived.
    ALLOWED_UNPAIRED = {
        "FABRIC_SESSION": (
            "injected, not configured: sessions.create() sets it inside each session's own "
            "environment and `gb submit` reads it back. One writer, one reader, no precedence "
            "to get wrong — and a running session may already reference it, so renaming is its "
            "own act (same deferred class as the fabric_* MCP tool names)."),
    }

    READ = re.compile(
        r'environ(?:\.get)?[\(\[][\"\'](FABRIC_[A-Z0-9_]+)[\"\']')

    def test_no_production_module_reads_only_the_legacy_spelling(self):
        offenders = []
        for path in walk(lambda n: n.endswith(".py") or n in CODE_NAMES):
            rel = os.path.relpath(path, REPO)
            if rel.startswith("tests" + os.sep):
                continue          # covered by TestIsolationSetsBothSpellingsTest
            text = read(path)
            for name in set(self.READ.findall(text)):
                if name in self.ALLOWED_UNPAIRED:
                    continue
                twin = "GB_" + name[len("FABRIC_"):]
                if not re.search(
                        r'environ(?:\.get)?[\(\[][\"\']%s[\"\']' % twin, text):
                    offenders.append("%s reads %s with no %s" % (rel, name, twin))
        self.assertEqual([], offenders,
                         "GB_* wins over FABRIC_*, so reading only the legacy name silently "
                         "ignores the spelling the docs tell operators to set:\n  "
                         + "\n  ".join(offenders))

    def test_the_allowed_list_is_still_accurate(self):
        """An exception that stops being true is worse than no exception."""
        source = read(os.path.join(REPO, "bin", "gb"))
        self.assertIn("FABRIC_SESSION", source,
                      "FABRIC_SESSION is on the allowed-unpaired list but nothing reads it "
                      "any more — delete the entry rather than leaving a stale excuse")


class DocProseNamesTheWinningSpellingTest(unittest.TestCase):
    """Doc PROSE must not tell a reader to set a variable that loses.

    THE ROOT CAUSE, found 2026-08-25 one layer above where it was being fixed. CONTRACT §0
    rule 2 — the authoritative statement of the isolation invariant — read "Every test sets
    `FABRIC_STATE` (and `FABRIC_BUS` where relevant)". `GB_*` wins wherever both are read.

    So the twenty-one test files that redirected only the legacy pair were not sloppy: they
    were **compliant with the rule as written**. The instruction generated the bug class, and
    fixing the twenty-one files (3831b09) without fixing the instruction would have left the
    generator in place. AGENTS.md's copy of the same rule said `GB_STATE` — two documents,
    contradictory instructions, and the authoritative one was wrong.

    FENCED BLOCKS ARE EXCLUDED. A ``` capture records what one run printed and must not be
    edited to match a later build — that rule is stated in EVENTS.md, QUICKSTART.md and CLI.md
    and was nearly broken here earlier the same day. Only prose is asserted, because only prose
    instructs.
    """

    VARS = ("STATE", "BUS", "TMUX_SOCKET", "TMUX", "AGENT_CREDENTIALS",
            "RUNNER_NAME", "CONDUCTOR")

    #: Prose that says `GB_*` (the wildcard) is pairing correctly even though no literal
    #: `GB_STATE` appears. Counting only exact names would flag correct sentences — the first
    #: draft of this test did exactly that on docs/HARNESS-PARITY-NOTES.md.
    WILDCARD = "GB_*"
    #: How far either side counts as "paired for a reader". A whole file is too coarse (see
    #: the comment in the loop); a single line is too tight for a sentence that wraps.
    WINDOW = 400

    @staticmethod
    def prose_of(text):
        return re.sub(r"```.*?```", "", text, flags=re.S)

    #: Deployment artifacts carry prose too, and it instructs. The systemd unit and the
    #: launchd plist each described their log as living "under FABRIC_STATE" while setting
    #: `GB_STATE` a few lines above — found 2026-08-25, after the .py/bin sweep, because that
    #: sweep only looked at code. A comment beside a setting that contradicts it is the same
    #: defect as a doc that contradicts the code.
    EXTRA_SUFFIXES = (".service", ".plist", ".ps1", ".sh")

    def test_no_doc_prose_names_a_legacy_variable_alone(self):
        offenders = []
        for path in walk(lambda n: n.endswith(".md") or n.endswith(self.EXTRA_SUFFIXES)):
            rel = os.path.relpath(path, REPO)
            if rel.startswith("docs" + os.sep + "notes" + os.sep):
                continue          # working papers record what was proposed, not what to do
            text = self.prose_of(read(path))
            for var in self.VARS:
                for m in re.finditer(r"\bFABRIC_%s\b" % var, text):
                    # LOCAL pairing, not file-wide. The first draft skipped a whole file if
                    # `GB_*` appeared anywhere in it, so one correct sentence disabled the
                    # check for every other paragraph — and reverting a real fix in
                    # CONTRACT.md did not fail the test. A reader pairs what is in front of
                    # them, so the window is what is in front of them.
                    lo = max(0, m.start() - self.WINDOW)
                    near = text[lo:m.end() + self.WINDOW]
                    if re.search(r"\bGB_%s\b" % var, near) or self.WILDCARD in near:
                        continue
                    offenders.append("%s: FABRIC_%s at char %d with no GB_%s nearby"
                                     % (rel, var, m.start(), var))
        self.assertEqual([], offenders,
                         "prose naming only the spelling that LOSES — a reader who follows it "
                         "sets the variable that is ignored:\n  " + "\n  ".join(offenders))


class TheIsolationRuleIsStatedTheSameWayEverywhereTest(unittest.TestCase):
    """`AGENTS.md` and `CONTRACT.md` both state CONTRACT §0 rule 2. They must not disagree.

    This rule is the one place where naming EITHER spelling alone is wrong, which is why the
    general prose guard cannot cover it. That guard catches `FABRIC_X` with no `GB_X` nearby —
    the reader-sets-the-losing-name failure. The isolation rule fails the OTHER way too:

      * CONTRACT said only `FABRIC_STATE`. Twenty-one test files complied with it and had a
        hole that could write to a live append-only bus (fixed 3831b09, c3dd748).
      * Fixing CONTRACT to say both then left AGENTS.md saying only `GB_STATE` — a fresh
        contradiction in the opposite direction, created by the fix, and AGENTS.md is the file
        every Claude or Codex session reads first.

    Two documents, one rule, and it has now been wrong in both directions inside two days. So:
    wherever the rule is stated, both spellings appear.
    """

    #: (path, a phrase unique to that file's statement of the rule)
    STATEMENTS = (
        (os.path.join("docs", "CONTRACT.md"), "Never write to real state during tests"),
        ("AGENTS.md", "Never touch real state from a test"),
    )
    WINDOW = 700

    def test_both_documents_require_both_spellings(self):
        missing = []
        for rel, phrase in self.STATEMENTS:
            text = read(os.path.join(REPO, rel))
            idx = text.find(phrase)
            self.assertNotEqual(-1, idx,
                                "%s no longer states the isolation rule with the phrase this "
                                "test anchors on (%r) — if it moved, move the anchor; if it "
                                "was deleted, that is the finding" % (rel, phrase))
            near = text[idx:idx + self.WINDOW]
            for name in ("GB_STATE", "FABRIC_STATE"):
                if not re.search(r"\b%s\b" % name, near):
                    missing.append("%s states the isolation rule without naming %s"
                                   % (rel, name))
        self.assertEqual([], missing,
                         "the isolation rule must name BOTH spellings wherever it is stated — "
                         "either one alone leaves the other pointing at real state:\n  "
                         + "\n  ".join(missing))


class StateDirectoryLayoutIsDocumentedTest(unittest.TestCase):
    """Every file this code creates under `$GB_STATE` appears in the documented layout.

    `docs/INSTALL.md` §2's tree is what an operator reads during recovery — `docs/TASKS.md`
    §12 sends them there — and an undocumented file in a 0700 state directory reads as cruft,
    which is how something load-bearing gets deleted.

    Three were missing until 2026-08-25: `observed.json` (the census of plain-tmux sessions
    this node did NOT create), `admission.lock` (the envelope's cross-process lock), and
    `events.jsonl.lock` (the bus lock, created beside whichever bus is in use — and on READS
    as well as writes, so it appears next to `~/.cockpit/events.jsonl` on a conductor too).

    Names are read from the modules that define them, so the test cannot pass by someone
    updating a list in a test file instead of the document.
    """

    #: Written by this code but NOT under our state directory, so absence from our layout is
    #: correct. Named rather than pattern-excluded: the whole point of these guards is that an
    #: exclusion nobody wrote down is indistinguishable from an oversight.
    NOT_OUR_STATE = {
        "auth.json": "~/.codex/auth.json — the Codex CLI's credentials, probed by "
                     "agents.py, never written or owned by us",
        "credentials.json": "~/.claude/.credentials.json — same, for Claude",
        "foreign-scan.json": "gb-actions' ownership-scan cache on a runner host, <runner root>/state/ "
                             "(docs/ACTIONS-RUNNERS.md), never under $GB_STATE",
        "slots.json": "gb-actions' slot map on a runner host, <runner root>/state/ (docs/ACTIONS-RUNNERS.md), "
                      "never under $GB_STATE",
        "helper.lock": "gb-actions' register/remove lock on a runner host, <runner root>/state/ "
                       "(docs/ACTIONS-RUNNERS.md), never under $GB_STATE",
        "uid-census.json": "gb-actions' daily uid/gid census on a runner host, <runner root>/state/ "
                           "(docs/ACTIONS-RUNNERS.md), never under $GB_STATE",
        "config.json": "gb-actions' own config, /etc/gb-actions/config.json or %ProgramData%\\gb-actions\\config.json "
                       "(docs/ACTIONS-RUNNERS.md), never under $GB_STATE",
        "credentials-file": "a VERDICT SOURCE label from creds.py (beside 'macos-keychain' "
                            "and 'none'), not a path. Matched only because the constant is "
                            "named SOURCE_FILE.",
        "bus.jsonl": "shard.py's planner points GB_BUS at a bus.jsonl in its own mkdtemp while it "
                     "discovers a suite, so an imported test module cannot reach real state; "
                     "never under $GB_STATE, deleted after",
        "counts.json": "the gb shard wrapper's per-shard counts, in that shard's private TMPDIR "
                       "on the runner; never under $GB_STATE, deleted after",
    }

    #: Filename constants, for state files an extension match cannot see. `fab-pins` has no
    #: extension at all and slipped past the first version of this test entirely — it lives
    #: under `state_home()` and was documented nowhere. A file with no extension is exactly
    #: the one a reader is least able to identify while recovering a runner.
    #: FILENAME / _FILE only. `_NAME` was too broad and matched `SERVER_NAME =
    #: "agent-fabric"` in bin/gb-mcp — the MCP WIRE identifier, deliberately deferred and not
    #: a file at all. `LOCK_NAME = "admission.lock"` needs no help from this pattern; the
    #: extension match above already sees it.
    NAME_CONSTANT = re.compile(r'^[A-Z_]*(?:FILENAME|_FILE)\s*=\s*"([^"]+)"', re.M)

    #: DIRECTORY constants. State is not only files, and this guard could not see a directory
    #: at all: `DEFAULT_DIRNAME = "envelopes"` in envelope.py has no extension to match and is
    #: not a `*_FILE`, so `$GB_STATE/envelopes/` — where the ADMISSION ENVELOPES live, the
    #: files that decide which session subjects may post what (CONTRACT §4.1) — was documented
    #: nowhere, while `admission.lock`, the lock that protects it, was. The lock for the thing
    #: without the thing.
    #:
    #: Third structural blind spot in this one test: first a file with no extension
    #: (`fab-pins`), then a pattern so broad it matched a wire identifier (`SERVER_NAME`), now
    #: a category it never modelled. Each time the fix was "widen it", and each time the miss
    #: was a KIND of thing rather than an instance — which is the argument for asking what
    #: shape of state a guard cannot express, not just which names it missed.
    DIR_CONSTANT = re.compile(r'^[A-Z_]*(?:DIRNAME|_DIR|_SUBDIR)\s*=\s*"([^"]+)"', re.M)

    def test_every_state_file_the_code_names_is_in_the_layout(self):
        # The PACKAGE only. `tools/` holds dev scripts whose sample job artifacts are named
        # like state files ("audit.json", "metrics.json" in the TUI demo fixture) and are
        # nothing of the kind — the first draft scanned them and reported three phantoms.
        # State is created by galaxybrain/ and bin/, so that is the scope.
        names = set()
        for path in walk(lambda n: n.endswith(".py") or n in CODE_NAMES):
            rel = os.path.relpath(path, REPO)
            if not (rel.startswith("galaxybrain" + os.sep) or rel.startswith("bin" + os.sep)):
                continue        # includes galaxybrain/tui/, which is where fab-pins lives
            text = read(path)
            names |= set(re.findall(
                r'"([a-z][a-z0-9._-]*\.(?:json|jsonl|log|env|lock))"', text))
            names |= set(self.NAME_CONSTANT.findall(text))
            # A directory is documented with its trailing slash in the layout block, so it is
            # checked in that form — `envelopes` alone would match the prose around it.
            names |= set(d + "/" for d in self.DIR_CONSTANT.findall(text))
        names -= set(self.NOT_OUR_STATE)
        self.assertTrue(names, "no state filenames found — the extractor is wrong")

        layout = read(os.path.join(REPO, "docs", "INSTALL.md"))
        missing = sorted(n for n in names if n not in layout)
        self.assertEqual([], missing,
                         "files and directories created under $GB_STATE that "
                         "docs/INSTALL.md's layout never names — an operator recovering a "
                         "runner sees them and cannot tell them from cruft: %s" % missing)

    def test_the_exclusions_are_still_real(self):
        """An exclusion that stops being true is a lie with a comment attached."""
        agents = read(os.path.join(REPO, "galaxybrain", "agents.py"))
        self.assertIn(".codex", agents,
                      "auth.json is excluded as the Codex CLI's own file, but agents.py no "
                      "longer references ~/.codex — re-check whether it is ours now")


class EveryInstalledBinaryIsDocumentedTest(unittest.TestCase):
    """Anything `install.sh` puts on a user's PATH must be named somewhere under `docs/`.

    `fab` was installed by `REQUIRED_BINS` and documented NOWHERE — not in CLI.md, which calls
    itself the exhaustive reference and has a section for `gbd`, and not in `docs/README.md`'s
    index. A binary on someone's PATH that no document mentions is discoverable only by running
    it — and its own `--help` was telling users about `gb up`'s dead spelling `fabric up`,
    which is what an undocumented surface drifts into when nobody is reading it.

    Read from `install/install.sh`'s own lists, so adding a binary to the installer without
    documenting it fails here rather than shipping.
    """

    def test_each_installed_binary_has_a_documented_home(self):
        script = read(os.path.join(REPO, "install", "install.sh"))
        names = []
        for var in ("REQUIRED_BINS", "OPTIONAL_BINS"):
            m = re.search(r'^%s="([^"]*)"' % var, script, re.M)
            self.assertIsNotNone(
                m, "%s not found in install.sh — the extractor is wrong, which would make "
                   "this test pass by seeing nothing" % var)
            names.extend(m.group(1).split())
        self.assertTrue(len(names) >= 3,
                        "only %d binaries found: %s" % (len(names), names))

        docs = []
        for path in walk(lambda n: n.endswith(".md")):
            if os.path.relpath(path, REPO).startswith("docs" + os.sep):
                docs.append(read(path))
        blob = "\n".join(docs)
        # COMMAND-SHAPED, not a bare name. `fab` also names the `fab` PAYLOAD KEY in
        # EVENTS.md (one of job/sess/fab/env), so a bare-name search was satisfied by an
        # unrelated coincidence and passed while the binary was genuinely undocumented. A
        # binary is documented when a doc shows it being RUN, or names its path.
        missing = [n for n in names
                   if not re.search(r"`%s [^`]" % re.escape(n), blob)
                   and ("bin/" + n) not in blob]
        self.assertEqual([], missing,
                         "installed onto a user's PATH but named in no doc under docs/: %s"
                         % missing)


class WindowsInstallerIsAsciiAndDocumentedTest(unittest.TestCase):
    """`install/install.ps1` stays pure ASCII, and its refusals are quoted accurately.

    The ASCII rule is not style. A Windows console still runs a legacy code page in plenty of
    setups, so a UTF-8 em dash inside a refusal renders as mojibake exactly when somebody is
    reading an error — and it breaks the thing `docs/ERRORS.md` exists for, which is pasting in
    a string you saw and finding the row that explains it.

    Measured 2026-08-25: `install.ps1` had ZERO bytes above 0x7F while `install.sh` had 53, so
    the property was already being held deliberately and was written down nowhere. ERRORS.md
    §9.3 meanwhile quoted `missing <src>\\bin\\<name> — this checkout is incomplete` with an em
    dash, while the script prints a hyphen. Nobody grepping what they saw would have found it.

    This test checks two properties at the BYTE level and needs no PowerShell, which is why
    it runs in CI where `pwsh` is absent. Its docstring used to end "this repo cannot run
    PowerShell — the script's own header says it has never even been parsed"; that stopped
    being true on 2026-08-27 (`brew install powershell`), and `tests/test_powershell_scripts.py`
    now parses every `.ps1` with the real parser. The division of labour is deliberate: that
    module is the deeper check and SKIPS without the tool, this one is shallower and always
    runs. Keep both — a guard that can skip is not a guard CI has.
    """

    PS1 = os.path.join("install", "install.ps1")

    def test_the_windows_installer_is_pure_ascii(self):
        text = read(os.path.join(REPO, self.PS1))
        bad = sorted(set(c for c in text if ord(c) > 127))
        self.assertEqual([], bad,
                         "%s must stay pure ASCII (see its header): found %r. A legacy Windows "
                         "code page turns these into mojibake inside a refusal message."
                         % (self.PS1, bad))

    def test_every_documented_refusal_is_really_in_the_script(self):
        """ERRORS.md §9.3's rows must be greppable against the script that prints them."""
        script = read(os.path.join(REPO, self.PS1))
        #: Distinctive fragments of each documented throw, with the punctuation that matters.
        fragments = (
            "does not look like a Galaxy Brain checkout",
            "no python on PATH.",
            "Galaxy Brain requires 3.8 or newer.",
            "- this checkout is incomplete",
        )
        missing = [f for f in fragments if f not in script]
        self.assertEqual([], missing,
                         "docs/ERRORS.md §9.3 documents refusals the script does not print: "
                         "%s" % missing)

        doc = read(os.path.join(REPO, "docs", "ERRORS.md"))
        undocumented = [f for f in fragments if f not in doc]
        self.assertEqual([], undocumented,
                         "the script prints refusals ERRORS.md §9.3 does not quote: %s"
                         % undocumented)


class ShellInstallerRefusalsAreDocumentedTest(unittest.TestCase):
    """Every `die()` in `install/install.sh` has a row in `docs/ERRORS.md` §9.2.

    Extracted from the script rather than listed here, so adding a refusal without documenting
    it fails at the point of writing instead of at the point somebody hits it. That is the
    difference between this and the PowerShell guard beside it, which checks a hand-listed set
    of fragments because that script's throws are heredocs rather than single strings.

    Three were missing when this was written: `nothing to install: --only …`, `--only names an
    unknown binary`, and — the one that matters — the deploy-stamp regression refusal. That
    guard exists because an install from a branch lacking another session's work silently
    DELETED `galaxybrain/tui/observe.py` from a live PATH. Its refusal is the loudest thing
    this installer can say, and the errors reference did not mention it.

    Found because the `install.ps1` audit had a sibling I had deferred: I noticed the count
    did not match, called it "a completeness gap, not a factual error", and moved on. It was a
    completeness gap around an incident-driven safety guard.
    """

    #: Fragments of a `die` message that are pure shell expansion, not prose. Matching on them
    #: would be matching on nothing.
    IGNORE = ("$0",)

    def test_every_die_message_has_a_row_in_the_errors_reference(self):
        script = read(os.path.join(REPO, "install", "install.sh"))
        doc = read(os.path.join(REPO, "docs", "ERRORS.md"))

        messages = re.findall(r'die "([^"]+)', script)
        self.assertGreaterEqual(len(messages), 10,
                                "found only %d die() messages — the extractor is probably "
                                "wrong, which would make this pass by seeing nothing"
                                % len(messages))

        missing = []
        for message in messages:
            first = message.split("\n")[0].strip()
            # The longest run with no shell expansion in it: that is what a human would paste
            # into a search box, and what the doc has to contain.
            # POSITIONAL params too ($0..$9), not just named ones. The first draft matched
            # only $NAME, so `cannot resolve the source tree from $0` kept its `$0` in the
            # anchor and never matched the doc, which writes it `<$0>` — the same placeholder
            # convention it uses for <src> and <state>. That was the guard being wrong about
            # shell, not the doc being wrong about the message.
            runs = [r.strip() for r in re.split(r"\$(?:[A-Za-z_{][A-Za-z0-9_}]*|[0-9])", first)]
            anchor = max(runs, key=len) if runs else ""
            if len(anchor) < 12 or anchor in self.IGNORE:
                continue
            if anchor not in doc:
                missing.append(anchor)
        self.assertEqual([], missing,
                         "refusals install.sh can print that docs/ERRORS.md §9.2 never "
                         "quotes:\n  " + "\n  ".join(missing))


class ProjectFileParseErrorsAreDocumentedTest(unittest.TestCase):
    """Every `YamlError` a user can hit editing `.fabric.yml` has a row in ERRORS.md §9.4.

    That file is the one thing in this project a human hand-edits, and its parser is a strict
    SUBSET that refuses constructs ordinary YAML allows — so the refusals are not edge cases,
    they are the normal experience of writing one. ERRORS.md did not mention the family at all
    until 2026-08-25.

    Reading the parser closely enough to document it is what turned up three unreachable
    guards in it (tab indentation, block scalars, and a second document that was being merged
    rather than refused). Documenting a thing is a decent way to find out it does not work.

    Compared after stripping markdown escaping: a table cell writes `\\|` for a pipe and wraps
    code in backticks, so a raw comparison reports false gaps. The first draft of this test did
    exactly that and named two messages that were present.
    """

    @staticmethod
    def _normalise(text):
        return text.replace("\\", "").replace("`", "")

    def test_every_yaml_error_message_has_a_row(self):
        src = read(os.path.join(REPO, "galaxybrain", "yamlsubset.py"))
        doc = self._normalise(read(os.path.join(REPO, "docs", "ERRORS.md")))

        # The literal prose of each message, up to its first format placeholder.
        messages = sorted(set(
            m.strip() for m in re.findall(r'YamlError\("line %d: ([^"%%]+)', src)))
        self.assertGreaterEqual(len(messages), 10,
                                "found only %d YamlError messages — the extractor is probably "
                                "wrong, which would make this pass by seeing nothing"
                                % len(messages))

        missing = [m for m in messages if self._normalise(m).rstrip(",") not in doc]
        self.assertEqual([], missing,
                         "parse errors a user can hit in .fabric.yml that ERRORS.md 9.4 never "
                         "quotes: %s" % missing)


class DocumentedConstantsMatchTheCodeTest(unittest.TestCase):
    """Numbers quoted in prose as CURRENT behaviour must equal the constants they name.

    `docs/ATTACH.md` tells an operator how much live output they can expect to see and how
    often an idle stream produces a byte. Those are the numbers someone reasons with when a
    pane looks stuck, and all three are quoted from constants:

        sessions.RING_BYTES       256 KiB   the live tail's high-water mark
        sessions.RING_KEEP_BYTES  192 KiB   what a trim keeps
        api.KEEPALIVE_S           15 s      how long a stream waits before a keepalive

    All three matched when this was written (2026-08-25) — a negative result worth keeping,
    because the value of the test is the day someone tunes a constant and does not think of
    the document. A halved ring buffer would leave the doc promising twice the scrollback that
    exists, and nothing else in the repo would notice.

    DATED MEASUREMENTS ARE DELIBERATELY NOT COVERED. The same file records a 2026-08-17
    experiment (400 lines kept, 0 lines kept, detach seen after 2 s) — those are records of
    what happened on a day, not claims about the present, and syncing a record to the present
    is how a capture stops being evidence.
    """

    def test_attach_md_quotes_the_real_constants(self):
        from galaxybrain import api
        from galaxybrain import sessions

        doc = read(os.path.join(REPO, "docs", "ATTACH.md"))
        expected = (
            ("%d KiB" % (sessions.RING_BYTES // 1024), "sessions.RING_BYTES"),
            ("%d KiB" % (sessions.RING_KEEP_BYTES // 1024), "sessions.RING_KEEP_BYTES"),
            ("%d s" % api.KEEPALIVE_S, "api.KEEPALIVE_S"),
        )
        missing = ["%s (%s) is not quoted in docs/ATTACH.md" % (text, name)
                   for text, name in expected if text not in doc]
        self.assertEqual([], missing,
                         "ATTACH.md tells an operator what they can see and how often an idle "
                         "stream speaks; these no longer match the code:\n  "
                         + "\n  ".join(missing))


class ContractRuleCitationsResolveTest(unittest.TestCase):
    """`CONTRACT §0.4` and `§0 rule 5` are load-bearing citations. They must point at a rule.

    §0 is the rule list every other document defers to, and it is cited by NUMBER from twelve
    files. A number is the one kind of pointer that rots silently: inserting a rule renumbers
    every citation after it, and nothing about the sentence looks wrong afterwards — it just
    sends the reader to a different rule than the author meant.

    This nearly caught me twice while writing it. Enumerating §0's rules with a regex requiring
    `**bold**` found seven, and `CONTRACT.md` itself cites `§0.8` — rule 8 exists and is simply
    not bolded, so the *tool* was wrong, not the citation. And rule 8 is the one whose pointer
    I already had to correct once (`b9521dc` -> `7737b21`), which is the argument for the guard
    rather than against it.

    Only citations that NAME the contract are checked. A bare `§0.4` can belong to another
    document — `docs/CLI.md` has its own §0.4 (environment variables) and `TASKS.md` links to
    it two lines apart from its contract citation.
    """

    #: `1. **Bold rule.**` or `8. Plain rule.` — both forms appear in §0.
    RULE = re.compile(r"^(\d+)\. (?:\*\*)?(.+?)(?:\*\*)?[.:]", re.M)
    #: "CONTRACT §0.4", "CONTRACT.md §0 rule 4", "(CONTRACT §0.5)"
    CITATION = re.compile(r"CONTRACT(?:\.md)?\s+§0[.\s]*(?:rule\s+)?(\d+)")
    #: "§0 rule 5" — that phrasing belongs to the contract wherever it appears.
    RULE_PHRASE = re.compile(r"§0\s+rule\s+(\d+)")

    def contract_rules(self):
        with open(os.path.join(REPO, "docs", "CONTRACT.md"), encoding="utf-8") as handle:
            body = handle.read()
        start = body.index("\n1. ")
        end = body.index("\n## ", start)
        return dict((int(m.group(1)), m.group(2)) for m in self.RULE.finditer(body[start:end]))

    def test_the_rule_list_parses_at_all(self):
        """If this fails the guard below is vacuous, which is worse than absent."""
        rules = self.contract_rules()
        self.assertGreaterEqual(len(rules), 7, "§0's rule list did not parse: %s" % sorted(rules))
        self.assertEqual(list(range(1, len(rules) + 1)), sorted(rules),
                         "§0's rules are not numbered 1..N without gaps: %s" % sorted(rules))

    def test_every_numbered_citation_points_at_a_real_rule(self):
        rules = self.contract_rules()
        bad = []
        for path in walk(lambda n: n.endswith(".md")):
            rel = os.path.relpath(path, REPO)
            with open(path, encoding="utf-8") as handle:
                body = handle.read()
            for pattern in (self.CITATION, self.RULE_PHRASE):
                for match in pattern.finditer(body):
                    number = int(match.group(1))
                    if number not in rules:
                        bad.append("%s cites CONTRACT §0 rule %d; §0 has %d rules"
                                   % (rel, number, len(rules)))
        self.assertEqual([], bad, "\n  ".join([""] + sorted(set(bad))))


if __name__ == "__main__":
    unittest.main()
