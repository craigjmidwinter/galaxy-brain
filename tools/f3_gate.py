#!/usr/bin/env python3
"""f3_gate.py: no private infrastructure ships (OSS rubric row F3), as a ratchet.

Daisy's spec, 2026-11-28 (SPEC-gb-f3-gate). Rubric row F3 says the release names no private
hostnames, IPs, home paths or domains. Until this gate F3 was kept by hand greps (15ef9e6, the
456a712 code-path list, the domain scrub, the LAN-IP scrub 743a3a5/522d941), and it regressed
twice between greps. This makes the recorded pattern a check on every push.

THE SHAPE IS tools/windows_ratchet.py's, with one rule changed on purpose:
  * every tracked text file (`git ls-files`, the tree that ships) is grepped for the pattern ids below (READABLE and DIGESTS);
  * tools/f3-allow.json exempts path globs BY DESIGN (dated history, receipts, katra, labelled
    fixtures), each entry with a reason, optionally for some pattern ids only;
  * tools/f3-allow.json also PINS single lines by content ("pinned": path, reason, sha256 of each line): for a line that
    is a legacy input being migrated from, a value another host matches byte for byte, or a real URL, where a rename is a
    migration and not a hygiene fix. A pin exempts that line only, in a file the gate reads whole; an edited line is not
    pinned, a new hit in the same file fails, and a pin whose line is gone or no longer hits is itself a failure;
  * tools/f3-baseline.json is today's remaining debt, {path: {pattern_id: count}}, owned by other
    items (F4, deploy item 6, the 456a712 code class) and never fixed here;
  * a hit above its baseline, or in a path the baseline does not list: FAIL;
  * a count BELOW its baseline: FAIL too, "lower the baseline to N". windows_ratchet.py passes an
    improvement (its line 15); here a stale baseline would let a later regression climb back to
    the old count unseen, so the list must stay exact;
  * --update rewrites the baseline DOWNWARD only and refuses to raise anything.

Output names path:line:pattern-id, with the matched text cut to 40 characters.

THE FLEET TERMS ARE DIGESTS (spec Correction 2). A plain list of the fleet's addresses, hosts
and host-key fingerprint in a shipped file would itself be an F3 leak, so fleet-ip, fleet-host
and fingerprint are stored as sha256 digests of the lower-cased term, and each candidate token
(every IPv4 literal, every word and hyphenated word, every 43-character base64 run) is hashed
and looked up. This is obscurity, not secrecy: a private address range can be enumerated. It
keeps the terms out of grep and out of the published tree. domain and handle stay readable
because both are public identity. To add a fleet term, append the digest of its lower-case form:
    python3 -c 'import hashlib,sys;print(hashlib.sha256(sys.argv[1].lower().encode()).hexdigest())' TERM

Usage:
  python3 -I tools/f3_gate.py              check (exit 1 on any finding)
  python3 -I tools/f3_gate.py --update     lower the baseline to what is measured
  python3 -I tools/f3_gate.py --line-digest FILE:LINE   the sha256 a pin of that line needs
  python3 -I tools/f3_gate.py --selftest   the fault test: every pattern and rule fires
Standard library only.
"""
import argparse
import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize

ALLOW = "tools/f3-allow.json"
BASELINE = "tools/f3-baseline.json"
MAX_BYTES = 2 * 1024 * 1024
SHOW = 40

# The recorded pattern. Each id is separate so an allowlist entry can scope to it (the GitHub
# handle has its own id for the publication-shape item). Deliberately NOT here: generic RFC1918
# addresses and the bare word "fabric", which are example ranges and a product word.
READABLE = (
    ("domain", re.compile(r"midwinter\.dev|walnut\.blue", re.I)),
    ("handle", re.compile(r"craigj?midwinter", re.I)),
    ("home", re.compile(r"(?:/Users|/home)/(?!(?:runner|you)(?![A-Za-z0-9._-]))[a-z][A-Za-z0-9._-]*"
                        r"|[A-Za-z]:\\{1,2}Users\\{1,2}(?!(?:runner|Public|Default|you|<[^>]*>)(?![A-Za-z0-9._~-]))"
                        r"[A-Za-z][A-Za-z0-9._~-]*")),
)
# DOCS-ONLY classes (tier 0, slice 2b, SPEC-gb-tier0-slice2 Amendment 1): shipped docs describe
# primitives, not one fleet's hierarchy. Counted in *.md only; code names are the person/2c work.
#   fleet-role  this fleet's role and policy names (public words, so readable)
#   steward     the word outside the kept identifiers (stem-steward, steward-observability,
#               steward-note, steward_notes, --steward). What remains is the S6 task role
#               ("the task's steward"), which the baseline holds; a new use fails.
DOCS_ONLY = (
    ("fleet-role", re.compile(r"\b(?:bosun|daisy|conductor-clerk|opal|stasis|oss-steward)\b", re.I)),
    ("steward", re.compile(r"(?<![\w-])stewards?(?![\w-])", re.I)),
)
DIGESTS = {
    "fleet-ip": frozenset((
        "9d04b511e8274fde18fc6a0b490a19fba6cee2b89d271bc97da723a3ad4b1a10",
        "c7c45ecc70fe9334bf35ca95a073ce1c7c651feb5a2fa5c0b578f969051e49b4",
        "6f9297fe5b1f3306f7d69fce5a714c2aa9081e509051f7bac3a8ee1af0786c17",
        "6cb8f1f12aeee502d321c24f86f409f86e39b46b9c4e819e6d2410cfb3c03740",
        "6aae6ede9b713777525ed6ac7ccbc28db1a402b0fecd3936036ff83813cd6551",
        "652ebb4a1c8757b63ce1518746daec032b856075fa8ce2c309e138b34cefe83d",
        "eb46c4a61ea387fa260cf011ad6444f7a3af3da67786b1616522641e98699813",
        "ad3e8e06715073dd6ee0aed3f245f10afedbf16e3d1aa4e50df113888ac64c07",
    )),
    "fleet-host": frozenset((
        "856328aa9f40e9a3153cd21f4de9c13128a644fed1ec85b453879d143f661a29",
        "3dea5c809fe05ea0250ae2c6d2e070e41e7dc3def765351e2697eabaa4076a25",
        "903684c0046dff03738184b316c9d6407e3e913099e2fb5c39d2c664267b4e4b",
        "8bae312750b880231803e870e6a9c1983d4305cccde7c2b1f32dbeff65ff5564",
        "1036c5bc2c3679fe9cb21a401d147bc43f90eef8005d35ef026a55b3cf36e258",
        "478c94910b6862f6dcaacf52b06bf2e9c1387e28a04eb6ac3b0a7164cf79cc78",
        "4628cdfe6b8900416723b6c9e6fe808333b9e48ad1f363f2db8eccacf1ea98ee",
        "4de6fd231c0c8be404a449614dc8dab5e184dd7e4693ce015bcd8d6003ef3777",
        "8c78cc075fcbcfe4763deb22db1393f6b544f88dee5bfc62cf5f05e2d07468f2",
        "b4c27708df6c0676f33b54b914ddc9d4e29612c78cce10a4dd535d9f3e4bbde9",
        "9bcbca383d690b38d468d3635c903552ef6f878746589a038083d8b6dd3b658d",
        "314e4e32fa46f91c316e040c03e88595e3bb4dce235af48676cc0b8667af2c95",
        "90bd3e03369629e2dbdada5db554c628392cc9d456217ba25f2db0ff0c24fa37",
        "d309fe8d5833d080566129ee08d57883752d61b9ff274c11063995113c82a8b8",
        "4e8ff5bd7ff87fe64023989bffa734211cbe7e84488092fd621d5750e89b68c8",
        "19e081facff291a6d231e543d7aaee68e6104ba75ab75c247d897fc5f044de81",
    )),
    "fingerprint": frozenset((
        "1c90d1758c65500c9d76c0432548f9a89a44f8cf4b0badb1badc333fd0446db9",
    )),
    # tier 0, slice 2c: the owner's first name as a whole word (or a part of a hyphenated word).
    # Shipped surfaces say "the operator" (code, design docs) or "you" (user docs). LICENSE files
    # are allowlisted, and a line naming a copyright is skipped: whether the author's name stays
    # there is open question G2 (item G, the publication shape, is decided), not decided here.
    "person": frozenset((
        "c157a0b0d40f9d9506c72fae584069d1692b816da16cd76c648d5761c588057a",
        # the owner's Windows account name (23cf1e8): what a C:\Users\<name> path or a PS prompt
        # carries, matched as a whole word wherever it appears
        "a920828e988a11e122ff65a78ae24d9c5565283d44c851130111cde32a35ae50",
    )),
    # The fleet's private (not open source) project names, as whole tokens. Ruled by Bosun 2026-12-22
    # (RULING-gb-private-names-and-sigdomain): an example handoff block published one. Not here: a
    # project name that is also the tree's stock example word (until a rename sweep retires it) and
    # midwinter.io, which is this project's own public site. A hyphenated name
    # matches only whole, never by its parts, so a generic part ("dashboard") is not a finding. A public
    # project's name is never added here.
    "project": frozenset((
        "7a99c7e729eb62fe240dae896bef1be5ea01bd86a21901e51672b744c0817be3",
        "97f6675a35eb6c220e6d1dcfe800cd6eb8d1bf23ceccd0884a74bcbd2c993391",
        "d892142a1c12426fe5799114bb39215b4bc8e3f8922c53929ba53579050db6ab",
        "feb9812f9a44ee701bc38bf45f22dc6f05001db20a1801a6daab0f3bc074f25a",
        "647f34eed755416c831b1eddf59f2065460827a4330b8e6191bf56e5f9a1d4ad",
        "d2bde17f266d1f75135098fd333d404eaa3bb32613149da0a074ba9d7401fe15",
        "0ca95ecd01f8f3c387c1528e3285665a5406a15b8fe0b4058b4549077a8e2f5f",
        "1e751767ae7ab6a20dc26c87d66b1ef580a050062ee9debacb4bfcaec6569bb4",
        "25854cc4191c9bdce2bf5ab8dad47f3b82f316eac5e8a6962234ad4f760908c7",
        "2acf43053a9ae40d1977a4beb6ef4a3328740cecb04e04af9eff6f0b1a8fc491",
        "32419b2de267cff49eb97c22ebb92cfb26b070245558cc2b015f3d2852f1f2fe",
        "55b7ef43eceaeed04a9c98fb363a3651e554cdd73f7604266f1a5634e4e1f1d3",
        "6e3685a600e623758a83d019a8bd6f6a4411a7eed68b6d6c5ebe74bbb003a2b4",
        "71f3626973b859a6366da6afecf8f4709fd429c961b716d775699cefcc4e4a01",
        "74fdf68d9cf46c8abd35d839c72ab690aa1ab5018587108625f6c58be83b01a1",
        "aa04f73fbbe0f4a2c1c14e3af306d1a77a42b6f8a6350a865b48548ac06e5a68",
        "bd27e3780e59e9c96b0fc41c97b4cb614db6d204cd8534bff0ee9ca5818c75d0",
        "c92f8531c5fb900d55460381b45e406781079c42daf617bf08e8bfd7acdff02f",
        "d275864c547033f3b46e63e8b399588428c246912bf5f855440057c904d024e2",
        "ea22f667240a880b9d3125b37624c54c35878af4a6382eee5b0fa6e2e7c8fb01",
        "f8357c2b4175d65e77bd4622d8b069fd4d9596829e32d0eee943476a06481a85",
    )),
}
COPYRIGHT = re.compile(r"copyright|\(c\)|©|spdx-", re.I)
# A Windows default hostname is a generic shape, not a term, so it stays a readable pattern.
DESKTOP = re.compile(r"\bDESKTOP-[A-Z0-9]{5,}\b", re.I)
IPV4 = re.compile(r"(?<![0-9.])[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?![0-9]|\.[0-9])")
WORD = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
B64 = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{43}(?![A-Za-z0-9+/])")
IDS = ("domain", "handle", "home", "fleet-ip", "fleet-host", "fingerprint", "fleet-role", "steward",
       "person", "project")
_HCACHE = {}


def _h(s):
    v = _HCACHE.get(s)
    if v is None:
        v = _HCACHE[s] = hashlib.sha256(s.lower().encode("utf-8")).hexdigest()
    return v


#: The file kinds a reader meets as prose or as a config they edit, where a fleet role named in a comment is a
#: mistake and not a record: docs, YAML, deploy and service templates, page and style sources, env examples.
PROSE_SUFFIXES = (".md", ".yml", ".yaml", ".template", ".service", ".timer", ".plist", ".example", ".html",
                  ".svg", ".css", ".toml", ".env")
#: Recorded or vendored data is not prose even when its name looks like it: editing a fixture can move its
#: recorded hash, and vendored code is not ours to reword. (.md keeps its old behaviour everywhere.)
DATA_DIRS = ("/fixtures/", "/vendor/")


#: SOURCE FILES SWEPT OF FLEET ROLES (checklist 9b, post-rc1 work started early). Source code is not prose and the
#: role classes do not read it, so a file is added here once its comments are clean: it then joins the role scan at
#: baseline 0 and cannot regress (the `fleet-role` class only: `steward` is a real role of the task ledger and the
#: word stays in code). The list only grows, in slices of about ten files; when it holds every source file
#: with a hit, source code joins PROSE_SUFFIXES and this list goes.
SWEPT_CODE = (
    "brainstem/bin/_stem_observe.py", "brainstem/bin/_stem_opscheck.py", "brainstem/bin/_stem_project.py",
    "brainstem/bin/_stem_scope.py", "brainstem/bin/_stem_winacl.py", "brainstem/bin/stem-ops",
    "brainstem/bin/stem-recall", "brainstem/secretsync/secretsync.py", "brainstem/tools/cmd_quote_test.py",
    "brainstem/tools/monorepo/fleetcount.py", "tools/monorepo/fleetcount.py",
    # slice 2
    "brainstem/bin/_stem_router.py", "brainstem/bin/stem-opsd", "brainstem/bin/stem-request",
    "brainstem/bin/stem-sessions", "brainstem/bin/stem-skill", "brainstem/secretsync/secretsync_selftest.py",
    "galaxy-brain/bin/gb", "galaxy-brain/galaxybrain/events.py", "galaxy-brain/galaxybrain/submit.py",
    "galaxy-brain/tests/test_tui_busindex.py", "minds-eye/tests/test_tmux_isolation.py",
    # slice 3
    "brainstem/bin/stem-open", "brainstem/bin/stem-status", "brainstem/run-tests.sh", "tools/timed_a3a.sh",
    # slice 5: files whose only mention was one docstring line
    "brainstem/bin/_stem_askwake.py", "brainstem/bin/_stem_wezterm.py", "brainstem/tools/psmux_ids_test.py",
    "galaxy-brain/galaxybrain/bus.py", "galaxy-brain/galaxybrain/preflight.py", "galaxy-brain/galaxybrain/tui/busindex.py",
    "galaxy-brain/tests/test_envelope.py", "galaxy-brain/tests/test_jobbodies.py",
    "galaxy-brain/tests/test_powershell_scripts.py", "galaxy-brain/tests/test_spec.py", "galaxy-brain/tests/test_submit.py",
    "minds-eye/tests/private_tmux.py",
    # slice 6
    "brainstem/bin/_stem_answersig_testkit.py",
    "brainstem/bin/_stem_secret.py",
    "brainstem/tools/boundaries.py",
    "brainstem/tools/h1_send_win.py",
    "brainstem/tools/release.py",
    "galaxy-brain/tests/test_bus_durability.py",
    "galaxy-brain/tests/test_transport.py",
    "galaxy-brain/tools/gbd_win_job.py",
    "galaxy-brain/tools/sessions_win_job.py",
    "tools/boundaries.py",
    "tools/linkcheck.py",
    "tools/peercreds_parity.py",
    "tools/release.py",
    "tools/windows_ratchet.py",
    # slice 7
    "brainstem/bin/_stem_fedbearer.py",
    "galaxy-brain/galaxybrain/dispatch.py",
    "galaxy-brain/galaxybrain/jobbodies.py",
    "galaxy-brain/galaxybrain/runner.py",
    "galaxy-brain/galaxybrain/transport.py",
    "galaxy-brain/tests/test_dispatch.py",
    "galaxy-brain/tests/test_peer_tokens.py",
    "galaxy-brain/tests/test_runner.py",
    # slice 8
    "brainstem/bin/_stem.py",
    "brainstem/bin/_stem_request.py",
    "galaxy-brain/galaxybrain/api.py",
    "galaxy-brain/tests/test_api.py",
    "minds-eye/mindseye/cli.py",
    # slice 9
    "brainstem/bin/stem-stop",
    "brainstem/fixtures/sample_cadence.py",
    # slice 10
    "brainstem/bin/stem",
    "brainstem/bin/stem-install",
    "brainstem/bin/stem-router",
    "brainstem/bin/stem-wait",
    "brainstem/web/ui/app.js",
    # slice 11
    "minds-eye/tests/test_cli.py",
    # slice 12
    "brainstem/bin/stem-artifact",
    "brainstem/bin/stem-hook",
    "brainstem/bin/stem-watch-job",
    "brainstem/bin/stem-ask",
    "brainstem/bin/stem-memory",
    # slice 13
    "brainstem/tools/proc_start_windows_test.py",
    "galaxy-brain/tests/test_remote_send_intake.py",
    # slice 17
    "brainstem/bin/_stem_accounts.py",
    "brainstem/bin/stem-accounts",
    # slice 16: files whose docstring lines were the last hits outside comments
    "brainstem/bin/_stem_operator.py",
    "brainstem/bin/_stem_ops.py",
    "brainstem/bin/_stem_scrub.py",
    "brainstem/bin/_stem_sessions.py",
    "brainstem/bin/stem-project",
    "galaxy-brain/tests/test_preflight.py",
    "brainstem/tools/monorepo/assemble.py",
    "tools/monorepo/assemble.py",
    # slice 19
    "brainstem/bin/stem-send",
    "brainstem/bin/stem-notify",
    "brainstem/bin/_stem_workerpanes.py",
    "brainstem/bin/_stem_hostrecords.py",
    # slice 20
    "brainstem/bin/stem-events",
    # slice 21
    "tools/timed_a3b.sh",
    # slice 22 (first part): check_i1_systemd.sh, whose one remaining line was an echo naming a reviewer
    "tools/check_i1_systemd.sh",
    # slice 23: stem-codex-hook, whose list of people a lane waits on is now config (waiting-people)
    "brainstem/bin/stem-codex-hook",
)
#: SOURCE FILES WHOSE COMMENTS ARE SWEPT but which still name a fleet role in a docstring or a string (the next kind
#: of slice: a docstring can feed `--help` and CLI.md, a string can be data). Only their COMMENT lines are read for
#: fleet roles, at baseline 0; a file moves to SWEPT_CODE when the rest is clean. The list only grows.
SWEPT_COMMENTS = (
    "brainstem/bin/_stem_records.py", "galaxy-brain/galaxybrain/spec.py", "galaxy-brain/tests/test_federation_e2e.py",
    "minds-eye/mindseye/workspace.py", "minds-eye/tests/test_workspace.py", "tools/psmux_state_probe.py",
    # slice 4
    "brainstem/bin/_stem_task.py",
    "brainstem/bin/stem-task",
    # slice 13: stemd, comments only
    "brainstem/bin/stemd",
    # slice 18
    "brainstem/bin/stem-sweep",
    # slice 24: stem-grant, comments and docstrings; its 4 lines naming the legacy reason code stay unread until pinned
    "brainstem/bin/stem-grant",
)


def comment_lines(path, text):
    """{line number: the comment text} of a source file: the COMMENT tokens of a Python file (a `.py`, or a script
    with a python shebang), else every line whose first non-blank character is `#`. A file that does not tokenize
    falls back to the second rule. Docstrings and strings are not comments and are not returned."""
    out = {}
    if path.endswith(".py") or text.startswith(("#!/usr/bin/env python", "#!/usr/bin/python")):
        try:
            for t in tokenize.generate_tokens(io.StringIO(text).readline):
                if t.type == tokenize.COMMENT:
                    out[t.start[0]] = t.string
            return out
        except (tokenize.TokenError, IndentationError, SyntaxError):
            out = {}
    for i, line in enumerate(text.split("\n"), 1):
        if line.lstrip().startswith("#"):
            out[i] = line
    return out


#: Files whose DOCSTRINGS are swept too (a subset of SWEPT_COMMENTS files, or of SWEPT_CODE): read for fleet roles in
#: their comments AND their docstrings, at baseline 0; their strings (which can be data) are not read. DECIDED
#: 2026-11-29: yes, docstrings are swept: a docstring is prose a reader meets (pydoc, an editor, and for a command's
#: module docstring `--help` and the generated CLI.md), unlike a string, which can be a wire value the code reads.
#: A docstring that feeds `--help` needs CLI.md regenerated in the same change. The list only grows.
SWEPT_DOCSTRINGS = (
    "brainstem/bin/_stem_records.py", "galaxy-brain/galaxybrain/spec.py", "galaxy-brain/tests/test_federation_e2e.py",
    "minds-eye/mindseye/workspace.py", "minds-eye/tests/test_workspace.py", "tools/psmux_state_probe.py",
    # slice 14: stemd, comments and docstrings; its 18 string lines (a path the code reads, selftest data) are not swept yet
    "brainstem/bin/stemd",
    # slice 18: stem-sweep, comments and docstrings; two lines name the wire value sweep:seed-<role>-placement (a ruling)
    "brainstem/bin/stem-sweep",
    # slice 24
    "brainstem/bin/stem-grant",
)


def docstring_lines(text):
    """{line number: the line} of every line of every docstring (module, class, function) of a Python source; {} when
    it does not parse."""
    out = {}
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return out
    lines = text.split("\n")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            b = node.body
            if b and isinstance(b[0], ast.Expr) and isinstance(getattr(b[0], "value", None), ast.Constant) \
                    and isinstance(b[0].value.value, str):
                for i in range(b[0].lineno, b[0].end_lineno + 1):
                    out[i] = lines[i - 1]
    return out


def swept_lines(path, text):
    """The {line number: text} that the role scan reads in a partly swept file, or None when the whole file is read
    (or not read at all). SWEPT_COMMENTS files give their comments; SWEPT_DOCSTRINGS adds their docstrings."""
    if path not in SWEPT_COMMENTS and path not in SWEPT_DOCSTRINGS:
        return None
    out = dict(comment_lines(path, text))
    if path in SWEPT_DOCSTRINGS:
        out.update(docstring_lines(text))
    return out


def prose_path(path):
    """True for the paths whose words are prose a reader meets, where the DOCS_ONLY classes apply: a .github
    directory at ANY depth (workflow comments, issue templates), and the suffixes in PROSE_SUFFIXES except
    under fixtures/ or vendor/. Source code (.py .sh .js .ps1, the extensionless bin/ scripts) keeps its own
    comments out of this by ruling for rc1: what a user sees of it (`--help`) is scanned through the generated
    CLI.md, and the output check covers install and preflight."""
    p = "/" + path
    if path in SWEPT_CODE or "/.github/" in p:
        return True
    if path.endswith(".md"):
        return True
    return path.endswith(PROSE_SUFFIXES) and not any(d in p for d in DATA_DIRS)


#: A string escape written in source (`\n`, `\t`) glues its letter to the word after it: `"\ndaisy"` has no word
#: boundary before `daisy`, so neither the role pattern nor the word scan saw it (found 2026-11-30 in a test's
#: fixture lines). `find` therefore also reads the line with each such escape turned into a space.
_ESCAPE = re.compile(r"\\[ntrfv]")


def find(line, digests=DIGESTS, docs=False):
    """[(pattern id, matched text)] in one line; docs=True adds the DOCS_ONLY classes. The raw line is read first;
    when it holds a string escape the line with the escapes blanked is read too and its extra hits are added (the
    raw reading stays, so a Windows path like C:\\Users\\ted keeps its hit)."""
    out = _find(line, digests, docs)
    if "\\" in line:
        blanked = _ESCAPE.sub(" ", line)
        if blanked != line:
            left = list(out)
            for hit in _find(blanked, digests, docs):
                if hit in left:
                    left.remove(hit)
                else:
                    out.append(hit)
    return out


def _find(line, digests=DIGESTS, docs=False):
    """[(pattern id, matched text)] in one line, read as it stands."""
    out = [(pid, m.group(0)) for pid, rx in READABLE for m in rx.finditer(line)]
    if docs:
        out += [(pid, m.group(0)) for pid, rx in DOCS_ONLY for m in rx.finditer(line)]
    out += [("fleet-ip", m.group(0)) for m in IPV4.finditer(line) if _h(m.group(0)) in digests["fleet-ip"]]
    person = digests.get("person", frozenset())
    if person and not COPYRIGHT.search(line):
        for m in WORD.finditer(line):
            tok = m.group(0)
            if _h(tok) in person or ("-" in tok and any(_h(p) in person for p in tok.split("-"))):
                out.append(("person", tok))
    project = digests.get("project", frozenset())
    if project:
        out += [("project", m.group(0)) for m in WORD.finditer(line) if _h(m.group(0)) in project]
    for m in WORD.finditer(line):
        tok = m.group(0)
        if _h(tok) in digests["fleet-host"] or ("-" in tok and any(
                _h(p) in digests["fleet-host"] for p in tok.split("-"))):
            out.append(("fleet-host", tok))
        elif DESKTOP.fullmatch(tok):
            out.append(("fleet-host", tok))
    out += [("fingerprint", m.group(0)) for m in B64.finditer(line)
            if hashlib.sha256(m.group(0).encode()).hexdigest() in digests["fingerprint"]]
    return out


def glob_match(path, pattern):
    """fnmatch with `**` meaning any number of directories, including none."""
    rx, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            rx += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            rx += ".*"
            i += 2
        elif pattern[i] == "*":
            rx += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            rx += "[^/]"
            i += 1
        else:
            rx += re.escape(pattern[i])
            i += 1
    return re.fullmatch(rx, path) is not None


def read_allow(root):
    """[{glob, reason, ids}]; raises ValueError on an entry without a reason or with an unknown id."""
    try:
        with open(os.path.join(root, ALLOW), encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return []
    out = []
    for n, e in enumerate(doc.get("allow", [])):
        if not isinstance(e, dict) or not str(e.get("glob", "")).strip():
            raise ValueError("%s entry %d: no glob" % (ALLOW, n))
        if not str(e.get("reason", "")).strip():
            raise ValueError("%s entry %d (%s): no reason; every exemption says why" % (ALLOW, n, e["glob"]))
        ids = e.get("ids")
        if ids is None:
            # An entry with no ids once meant "every id", so a class added later was exempt under every old glob
            # before anyone looked (the project class, 2026-12-23). Every entry now names the ids it exempts.
            raise ValueError("%s entry %d (%s): no ids; name the pattern ids it exempts (a new class is never "
                             "exempt by default)" % (ALLOW, n, e["glob"]))
        if not isinstance(ids, list) or not ids or any(i not in IDS for i in ids):
            raise ValueError("%s entry %d (%s): ids must be a list of %s" % (ALLOW, n, e["glob"], ", ".join(IDS)))
        out.append({"glob": e["glob"], "reason": e["reason"], "ids": ids})
    return out


def exempt(path, pid, allow):
    return any(glob_match(path, e["glob"]) and pid in e["ids"] for e in allow)


def line_digest(line):
    """sha256 hex of one source line (trailing whitespace and the newline dropped): what a pin names."""
    return hashlib.sha256(line.rstrip("\r\n").rstrip().encode("utf-8")).hexdigest()


def read_pins(root):
    """{path: {line digest: reason}} from the "pinned" list of f3-allow.json. A pin exempts ONE line, by its content,
    in a file the gate reads whole; an edited line is no longer pinned, and a new hit in the same file still fails.
    ValueError on an entry without a path, a reason or a list of 64-hex digests."""
    try:
        with open(os.path.join(root, ALLOW), encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {}
    out = {}
    for n, e in enumerate(doc.get("pinned", [])):
        if not isinstance(e, dict) or not str(e.get("path", "")).strip():
            raise ValueError("%s pinned entry %d: no path" % (ALLOW, n))
        if not str(e.get("reason", "")).strip():
            raise ValueError("%s pinned entry %d (%s): no reason; every pin says why the line stays" % (ALLOW, n, e["path"]))
        lines = e.get("lines")
        if not isinstance(lines, list) or not lines or any(
                not isinstance(x, str) or not re.fullmatch(r"[0-9a-f]{64}", x) for x in lines):
            raise ValueError("%s pinned entry %d (%s): lines must be a non-empty list of sha256 hex digests"
                             % (ALLOW, n, e["path"]))
        for x in lines:
            out.setdefault(e["path"], {})[x] = e["reason"]
    return out


def pin_problems(root, digests=DIGESTS):
    """Pins that no longer earn their place: the file is gone, is not read whole, or has no line with that digest that
    still carries a hit. A pin cannot outlive the line it was made for."""
    out = []
    pins = read_pins(root)
    tracked_set = set(tracked(root))
    for path, ds in sorted(pins.items()):
        if path not in tracked_set:
            out.append("pin: %s is not a tracked file; remove its pins" % path)
            continue
        try:
            with open(os.path.join(root, path), encoding="utf-8", errors="replace") as f:
                body = f.read()
        except OSError:
            out.append("pin: %s cannot be read" % path)
            continue
        if swept_lines(path, body) is not None:
            out.append("pin: %s is read by comment or docstring only, so a pin there is never used; move it to "
                       "SWEPT_CODE or remove the pin" % path)
            continue
        live = {line_digest(l) for l in body.splitlines()
                if [1 for pid, _t in find(l, digests, prose_path(path)) if not (pid == "steward" and path in SWEPT_CODE)]}
        for d in sorted(set(ds) - live):
            out.append("pin: %s line sha256:%s... has no hit now (the line changed or went); remove the pin" % (path, d[:12]))
    return out


def tracked(root):
    r = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True)
    return [p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def scan(root, digests=DIGESTS):
    """(counts, hits, big): counts {path: {id: n}}, hits [(path, line, id, text)], allowlist
    applied; big = tracked files over MAX_BYTES, which are not read and are always named."""
    allow = read_allow(root)
    pins = read_pins(root)
    counts, hits, big = {}, [], []
    for p in tracked(root):
        if p in (ALLOW, BASELINE):
            continue
        full = os.path.join(root, p)
        try:
            if os.path.islink(full):
                continue
            if os.path.getsize(full) > MAX_BYTES:
                big.append(p)
                continue
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        body = data.decode("utf-8", "replace")
        part = swept_lines(p, body)
        if part is not None:
            items = sorted(part.items())      # only the comments (and docstrings) of these files are read
        else:
            items = enumerate(body.splitlines(), 1)
        pinned = pins.get(p, {}) if part is None else {}
        for ln, line in items:
            if pinned and line_digest(line) in pinned:
                continue                # a line a maintainer pinned by content, with a reason (f3-allow.json)
            for pid, text in find(line, digests, prose_path(p) or part is not None):
                if pid == "steward" and (p in SWEPT_CODE or part is not None):
                    continue            # `steward` is a real role of the task ledger in code; only fleet roles are swept
                if exempt(p, pid, allow):
                    continue
                counts.setdefault(p, {})
                counts[p][pid] = counts[p].get(pid, 0) + 1
                hits.append((p, ln, pid, text[:SHOW]))
    return counts, hits, big


def load_baseline(root):
    try:
        with open(os.path.join(root, BASELINE), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def write_baseline(root, base):
    os.makedirs(os.path.dirname(os.path.join(root, BASELINE)), exist_ok=True)
    with open(os.path.join(root, BASELINE), "w", encoding="utf-8") as f:
        json.dump({p: dict(sorted(base[p].items())) for p in sorted(base)}, f, indent=1)
        f.write("\n")


def judge(base, counts):
    """(over, under): over [(path, id, n, baseline)] worse than recorded; under, better."""
    over, under = [], []
    for p in sorted(set(base) | set(counts)):
        b, c = base.get(p, {}), counts.get(p, {})
        for pid in IDS:
            nb, nc = int(b.get(pid, 0)), int(c.get(pid, 0))
            if nc > nb:
                over.append((p, pid, nc, nb))
            elif nc < nb:
                under.append((p, pid, nc, nb))
    return over, under


def lowered(base, counts):
    """The baseline lowered to the measured counts; ValueError if anything would rise."""
    over, _ = judge(base, counts)
    if over:
        raise ValueError("--update only lowers the baseline; these are above it: "
                         + "; ".join("%s %s %d>%d" % o for o in over))
    out = {}
    for p, b in base.items():
        kept = {pid: int(counts.get(p, {}).get(pid, 0)) for pid in b
                if int(counts.get(p, {}).get(pid, 0)) > 0}
        if kept:
            out[p] = kept
    return out


def check(root, out=print, digests=DIGESTS):
    """0 clean, 1 a finding. Prints path:line:pattern-id for every hit beyond the baseline."""
    try:
        counts, hits, big = scan(root, digests)
    except ValueError as e:
        out("f3_gate: %s" % e)
        return 1
    for p in big:
        out("NOT SCANNED (over %d MiB): %s" % (MAX_BYTES // (1024 * 1024), p))
    base = load_baseline(root)
    over, under = judge(base, counts)
    bad = {(p, pid) for p, pid, _n, _b in over}
    for p, ln, pid, text in hits:
        if (p, pid) in bad:
            out("%s:%d:%s  %s" % (p, ln, pid, text))
    for p, pid, n, b in over:
        out("FAIL %s: %s %d hit(s), baseline %d" % (p, pid, n, b))
    for p, pid, n, b in under:
        out("FAIL %s: %s is %d, lower the baseline to %d (python3 -I tools/f3_gate.py --update)"
            % (p, pid, n, n))
    stale = pin_problems(root, digests)
    for msg in stale:
        out("FAIL " + msg)
    if over or under or stale:
        if over:
            out("f3_gate: private infrastructure beyond the baseline. Use a neutral example "
                "(example.com, 192.0.2.10, host-a), or exempt a dated record in %s with a reason." % ALLOW)
        return 1
    total = sum(sum(v.values()) for v in base.values())
    out("f3_gate: ok, %d known hits in %d files (%s)" % (total, len(base), BASELINE))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=".")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--update", action="store_true", help="lower the baseline to what is measured")
    g.add_argument("--selftest", action="store_true")
    g.add_argument("--line-digest", metavar="FILE:LINE", help="print the sha256 a pin of that line needs")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if a.line_digest:
        path, _, num = a.line_digest.rpartition(":")
        try:
            with open(os.path.join(a.root, path), encoding="utf-8", errors="replace") as f:
                text = f.read().splitlines()[int(num) - 1]
        except (OSError, ValueError, IndexError):
            print("f3_gate: cannot read line %s" % a.line_digest, file=sys.stderr)
            return 2
        print(line_digest(text))
        return 0
    if a.update:
        try:
            counts = scan(a.root)[0]
            write_baseline(a.root, lowered(load_baseline(a.root), counts))
        except ValueError as e:
            print("f3_gate: %s" % e, file=sys.stderr)
            return 1
        print("f3_gate: baseline lowered")
        return 0
    return check(a.root)


# The fault test plants made-up fleet terms and builds their digests at run time, so neither
# this file nor any test text holds a real fleet term.
TEST_FP = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789+/AbCdE"
TEST_DIGESTS = {
    "person": frozenset([hashlib.sha256(b"zedname").hexdigest(), hashlib.sha256(b"zedwin").hexdigest()]),
    "fleet-ip": frozenset([hashlib.sha256(b"10.9.8.7").hexdigest()]),
    "fleet-host": frozenset([hashlib.sha256(b"hostzed").hexdigest()]),
    "fingerprint": frozenset([hashlib.sha256(TEST_FP.encode()).hexdigest()]),
    "project": frozenset([hashlib.sha256(b"zedproj").hexdigest(), hashlib.sha256(b"zed-app").hexdigest()]),
}
PLANTS = {
    "domain": "see https://cockpit." + "midwinter" + ".dev/",
    "handle": "git clone https://github.com/" + "craigjmidwinter" + "/x",
    "home": "cd /" + "home/alice/work",
    "fleet-ip": "ssh you@10.9.8.7",
    "fleet-host": "on HostZed tonight",
    "fingerprint": "SHA256:" + TEST_FP,
    "project": "the Zed-App lane",
}
NEAR_MISSES = ("/home/runner/work is CI", "/home/you/demo and /Users/you/x are the neutral placeholder", "10.9.8.70 and 110.9.8.7 and 10.9.8.7.1", "the fabric is up",
               "example.com", "hostzeds", "/Users/Runner", "SHA256:" + TEST_FP + "x",
               "zed-app-x and x-zed-app and zed and app", "zedprojects")


def selftest():
    # 1. the patterns: each plant hits exactly its own id; the near misses hit nothing
    T = TEST_DIGESTS
    for pid, text in PLANTS.items():
        got = [i for i, _t in find(text, T)]
        assert got == [pid], (pid, got)
    # the 2026-12-22 ratchet: the two further domains are the domain id; a project name is caught whole and alone
    assert [i for i, _t in find("dns for " + "walnut" + ".blue", T)] == ["domain"]
    assert find("the site at https://example." + "midwinter" + ".io/", T) == [], "the project's own site is public"
    assert [i for i, _t in find("zedproj: ZEDPROJ, Zedproj", T)] == ["project"] * 3
    for text in NEAR_MISSES:
        assert find(text, T) == [], (text, find(text, T))
    assert [i for i, _t in find("on hostzed-job and DESKTOP-AB12CD", T)] == ["fleet-host", "fleet-host"]
    assert find("on hostzed", DIGESTS) == [], "the real digests do not hold the test term"
    assert [i for i, _t in find("ask Zedname; zedname-overview; Zedname's call", T)] == ["person"] * 3
    assert find("Copyright (c) 2026 Zedname Example", T) == [], "a copyright line is not counted"
    assert find("zednames and azedname", T) == [], "whole words only"
    # a name glued to a string escape is still a name; the raw reading is kept, so a path keeps its hit
    assert [i for i, _t in find("x = \"a\\nzedname\\n\"", T)] == ["person"], "a name after a backslash-n escape"
    assert [i for i, _t in find("\\tzedname and \\rzedname", T)] == ["person", "person"]
    assert find("a\\nb and a\\tc", T) == [], "an escape alone is nothing"
    assert [i for i, _t in find(r"C:\Users\zedwin\x", T)].count("person") == 1, "a path is read once, not twice"
    # a Windows account name rides in a profile path and a PS prompt: caught as a person, whatever
    # the separators
    got = [i for i, _t in find(r"PS C:\Users\zedwin> cd C:/Users/zedwin/x; zedwin@host", T)]
    assert got.count("person") == 3, got
    assert find("zedwinter and xzedwin", T) == [], "the account name is a whole word too"
    assert [i for i, _t in find(r"C:\Users\ZEDNAM~1\x and C:\\Users\\zed\\y", T)] == ["home", "home"]
    assert find(r"C:\Users\runner\a C:\Users\Public\b C:\Users\you\c C:\Users\<you>\d", T) == []
    roles = "the stasis policy and the bosun rung; ask a steward or two stewards"
    assert find(roles, T) == [], "docs-only classes stay out of code"
    assert [i for i, _t in find(roles, T, True)] == ["fleet-role", "fleet-role", "steward", "steward"]
    assert prose_path("README.md") and prose_path(".github/workflows/ci.yml") and prose_path(".github/ISSUE_TEMPLATE/x.yml")
    # one path per family: a .github at any depth, each suffix kind, and what stays out
    for family, paths in (("github, any depth", ("a/.github/x.yml", "brainstem/.github/workflows/t.yml", ".github/x")),
                          ("yaml", ("tools/monorepo/root/ci.yml", "policy/x.yaml")),
                          ("templates and units", ("deploy/x.conf.template", "units/x.service", "units/x.timer",
                                                   "services/x.plist", "secrets/x.example")),
                          ("page and style sources", ("site/index.html", "branding/x.svg", "web/x.css", "ruff.toml")),
                          ("env", ("examples/our-fleet/sweep.env",))):
        for path in paths:
            assert prose_path(path), (family, path)
    for path in ("brainstem/bin/stem-sweep", "galaxy-brain/bin/gbd", "x.py", "x.sh", "x.js", "x.ps1", "x.json", "x.jsonl",
                 "x.txt", "docs/.github-note.txt", "brainstem/fixtures/panes/x.yml", "brainstem/fixtures/y.html",
                 "brainstem/vendor/panel-ops/x.yml", ".gitattributes"):
        assert not prose_path(path), path
    assert prose_path("brainstem/fixtures/README.md"), ".md keeps its old behaviour under fixtures"
    assert all(prose_path(x) for x in SWEPT_CODE), "a swept source file is read for fleet roles"
    assert not prose_path("brainstem/bin/stem-grant") and not prose_path("brainstem/bin/stemd"), "an unswept one is not"
    assert not any(prose_path(x) for x in SWEPT_COMMENTS), "a comments-only file is not read whole"
    assert not set(SWEPT_COMMENTS) & set(SWEPT_CODE), "a file is in one list or the other"
    cl = comment_lines("x.py", "a = 1  # one\n\"\"\"doc # not a comment\n# in a docstring\"\"\"\n# two\nb = '# not'\n")
    assert cl == {1: "# one", 4: "# two"}, cl
    assert sorted(comment_lines("tool", "echo hi\n  # sh comment\nx=1\n")) == [2], "a script without a shebang: # lines"
    assert docstring_lines('"""mod\ndoc"""\ndef f():\n    "one"\n    x = "not a docstring"\nclass C:\n    \'\'\'c\'\'\'\n') == {
        1: '"""mod', 2: 'doc"""', 4: '    "one"', 7: "    \'\'\'c\'\'\'"}, "every line of every docstring, nothing else"
    assert docstring_lines("def (:\n") == {}, "an unparsable file has none"
    assert not set(SWEPT_DOCSTRINGS) - set(SWEPT_COMMENTS) - set(SWEPT_CODE), "a docstring-swept file is swept in the other lists too"
    _saved = SWEPT_COMMENTS
    globals()["SWEPT_COMMENTS"] = _saved + ("z/only_comments.py",)
    try:
        src = '"""the bosun rung"""\nx = "bosun"  # the bosun rung\n'
        assert sorted(swept_lines("z/only_comments.py", src)) == [2], "comments only: the docstring is not read"
        assert sorted(swept_lines(SWEPT_DOCSTRINGS[0], src)) == [1, 2], "docstring-swept: comments and docstrings, not the string"
        assert swept_lines("brainstem/bin/stem-example-never-swept", src) is None, "an unswept file is not partly read"
    finally:
        globals()["SWEPT_COMMENTS"] = _saved
    assert sorted(comment_lines("t.py", "def (:\n# still found\n")) == [2], "an untokenizable file falls back to # lines"
    assert len(set(SWEPT_CODE)) == len(SWEPT_CODE), "no path is listed twice"
    assert find("stem-steward, steward-observability.v1, steward-note, steward_notes, --steward", T, True) == []
    assert glob_match("a/b/history/x.md", "**/history/**") and glob_match("history/x", "**/history/**")
    assert glob_match("katra/e/x.md", "katra/**") and not glob_match("x/katra/e.md", "katra/**")
    assert not glob_match("docs/a.md", "*.md") and glob_match("a.md", "*.md")
    # 2. the ratchet, in a temp git repo
    d = tempfile.mkdtemp(prefix="f3-gate-selftest-")
    lines = []
    try:
        def git(*a):
            subprocess.run(["git", "-C", d] + list(a), check=True, capture_output=True)

        def put(p, text):
            full = os.path.join(d, p)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(text)
            git("add", p)

        def run():
            del lines[:]
            return check(d, lines.append, T)
        git("init", "-q")
        put("README.md", "clean\n")
        write_baseline(d, {})
        git("add", BASELINE)
        assert run() == 0, lines
        with open(os.path.join(d, "big.log"), "w") as f:              # a big file is named, not hidden
            f.write("x" * (MAX_BYTES + 1))
        git("add", "big.log")
        assert run() == 0 and "NOT SCANNED (over 2 MiB): big.log" in lines, lines
        # one hit per pattern id: each fails alone, and names path:line:id
        for pid, text in PLANTS.items():
            put("docs/plant.md", "ok\n" + text + "\n")
            assert run() == 1, (pid, lines)
            assert any(l.startswith("docs/plant.md:2:%s  " % pid) for l in lines), (pid, lines)
            assert all(len(l.split("  ", 1)[1]) <= SHOW for l in lines if l.startswith("docs/plant.md:")), lines
        # a fleet role in a workflow comment fails (the .github tree is read by contributors); the same words in
        # source code, or in a .github-named directory that is not at the root, do not
        put("docs/plant.md", "ok\n")
        put(".github/workflows/plant.yml", "name: x\n# a note: the bosun rung\n")
        assert run() == 1 and any(l.startswith(".github/workflows/plant.yml:2:fleet-role  ") for l in lines), lines
        put(".github/workflows/plant.yml", "name: x\n# a maintainer's note\n")
        assert run() == 0, lines
        put("brainstem/bin/tool", "# the bosun rung\n")
        put("x.py", "# the bosun rung\n")
        put("brainstem/fixtures/panes/x.yml", "# the bosun rung\n")
        assert run() == 0, lines
        put("brainstem/bin/tool", "ok\n")
        put("x.py", "ok\n")
        put("brainstem/fixtures/panes/x.yml", "ok\n")
        # a swept source file is read for fleet roles (a regression fails), an unswept one is not
        put(SWEPT_CODE[0], "ok\n# the bosun rung\n")
        assert run() == 1 and any(l.startswith("%s:2:fleet-role  " % SWEPT_CODE[0]) for l in lines), lines
        put(SWEPT_CODE[0], "ok\n# a reviewer's note\n")
        assert run() == 0, lines
        put(SWEPT_CODE[0], "ok\n# the task's steward is told\n")          # a real ledger role stays in code
        assert run() == 0, lines
        put(SWEPT_CODE[0], "ok\n")
        put("brainstem/bin/stem-example-never-swept", "ok\n# the bosun rung\n")
        assert run() == 0, lines
        put("brainstem/bin/stem-example-never-swept", "ok\n")
        # a comments-only file: a role in a COMMENT fails, in a docstring or a string it does not, steward never
        CF = SWEPT_COMMENTS[0]
        put(CF, "x = 1\n# the bosun rung\n")
        assert run() == 1 and any(l.startswith("%s:2:fleet-role  " % CF) for l in lines), lines
        put(CF, "x = 1\n\"\"\"the bosun rung\"\"\"\ny = 'bosun'\n# a reviewer's note\n# the task's steward\n")
        assert run() == 0, lines
        put(CF, "ok\n")
        # a docstring-swept file: a role in a DOCSTRING now fails too (path:line), in a string it still does not
        DF = SWEPT_DOCSTRINGS[0]
        put(DF, '"""the bosun rung"""\nx = 1\n')
        assert run() == 1 and any(l.startswith("%s:1:fleet-role  " % DF) for l in lines), lines
        put(DF, 'x = 1\n"""the bosun rung, but not a docstring: a string statement after code"""\n')
        assert run() == 0, lines
        put(DF, '"""a reviewer\'s rung"""\ny = "bosun"\n# the task\'s steward\n')
        assert run() == 0, lines
        put(DF, "ok\n")
        # every suffix family, planted alone, fails naming path:line:fleet-role; reworded, it passes
        for p in ("a/.github/x.yml", "tools/monorepo/root/ci.yml", "deploy/x.conf.template", "units/x.service",
                  "units/x.timer", "services/x.plist", "secrets/x.example", "site/index.html", "branding/x.svg",
                  "web/x.css", "ruff.toml", "examples/x.env", "policy/x.yaml"):
            put(p, "ok\n# the bosun rung\n")
            assert run() == 1 and any(l.startswith("%s:2:fleet-role  " % p) for l in lines), (p, lines)
            put(p, "ok\n# a maintainer's note\n")
            assert run() == 0, (p, lines)
        # the same plant under an allowlisted path passes; an entry without a reason is refused;
        # an entry scoped to other ids does not exempt
        put("docs/plant.md", "ok\n")
        put("a/history/old.md", PLANTS["fleet-host"] + "\n")
        put(ALLOW, json.dumps({"allow": [{"glob": "**/history/**"}]}))
        assert run() == 1 and any("no reason" in l for l in lines), lines
        put(ALLOW, json.dumps({"allow": [{"glob": "**/history/**", "reason": "dated", "ids": ["domain"]}]}))
        assert run() == 1, lines
        put(ALLOW, json.dumps({"allow": [{"glob": "**/history/**", "reason": "dated history"}]}))
        assert run() == 1 and any("no ids" in l for l in lines), lines
        put(ALLOW, json.dumps({"allow": [{"glob": "**/history/**", "reason": "dated history", "ids": ["fleet-host"]}]}))
        assert run() == 0, lines
        # a class the entry does not name is never exempt under it: every id but project, and a project plant fails
        put("a/history/old.md", PLANTS["project"] + "\n")
        put(ALLOW, json.dumps({"allow": [{"glob": "**/history/**", "reason": "dated history",
                                          "ids": [i for i in IDS if i != "project"]}]}))
        assert run() == 1 and any(":1:project" in l for l in lines), lines
        put("a/history/old.md", "ok\n")
        # known debt in the baseline passes; one more fails; one fewer fails with "lower the baseline"
        put("deploy/x.md", PLANTS["fleet-ip"] + "\n" + PLANTS["fleet-ip"] + "\n")
        write_baseline(d, {"deploy/x.md": {"fleet-ip": 2}})
        assert run() == 0, lines
        put("deploy/x.md", (PLANTS["fleet-ip"] + "\n") * 3)
        assert run() == 1 and any("baseline 2" in l for l in lines), lines
        try:
            lowered(load_baseline(d), scan(d, T)[0])
            raise AssertionError("--update must refuse to raise")
        except ValueError:
            pass
        put("deploy/x.md", PLANTS["fleet-ip"] + "\n")
        assert run() == 1 and any("lower the baseline to 1" in l for l in lines), lines
        write_baseline(d, lowered(load_baseline(d), scan(d, T)[0]))      # what --update does
        assert load_baseline(d) == {"deploy/x.md": {"fleet-ip": 1}}
        assert run() == 0, lines
        put("deploy/x.md", "fixed\n")
        write_baseline(d, lowered(load_baseline(d), scan(d, T)[0]))
        assert load_baseline(d) == {}, "zeros are dropped"
        assert main(["--root", d, "--update"]) == 0, "the --update entry runs"
        # content-pinned exemptions: a pin exempts exactly one line, and nothing else in the file
        try:
            with open(os.path.join(d, ALLOW), encoding="utf-8") as f:
                base_allow = json.load(f).get("allow", [])
        except FileNotFoundError:
            base_allow = []
        hit_line = "x = 1  # the bosun rung"
        other = "y = 2  # the daisy rung"
        put(SWEPT_CODE[0], "ok\n" + hit_line + "\n")
        assert run() == 1, lines                                          # a swept file with a hit fails
        pin = {"pinned": [{"path": SWEPT_CODE[0], "reason": "a legacy input kept on purpose",
                           "lines": [line_digest(hit_line)]}], "allow": base_allow}
        put(ALLOW, json.dumps(pin))
        assert run() == 0, lines                                          # the pinned line is exempt
        put(SWEPT_CODE[0], "ok\n" + hit_line + "\n" + other + "\n")
        assert run() == 1 and any(l.startswith("%s:3:fleet-role  " % SWEPT_CODE[0]) for l in lines), lines   # a NEW hit still fails
        put(SWEPT_CODE[0], "ok\n" + hit_line + " \n")
        assert run() == 0, "trailing whitespace is not part of the line"
        put(SWEPT_CODE[0], "ok\nx = 2  # the bosun rung\n")
        assert run() == 1 and any("has no hit now" in l for l in lines) and any(
            l.startswith("%s:2:fleet-role  " % SWEPT_CODE[0]) for l in lines), lines     # an edited line is not pinned, and its pin is stale
        put(SWEPT_CODE[0], "ok\n")
        assert run() == 1 and any("has no hit now" in l for l in lines), lines            # a pin on a line that went must be removed
        pin["pinned"][0]["path"] = "gone.py"
        put(ALLOW, json.dumps(pin))
        assert run() == 1 and any("not a tracked file" in l for l in lines), lines
        for bad in ({"path": SWEPT_CODE[0], "lines": [line_digest(hit_line)]},                      # no reason
                    {"path": SWEPT_CODE[0], "reason": "r", "lines": ["abc"]},                       # not a digest
                    {"path": SWEPT_CODE[0], "reason": "r", "lines": []},
                    {"reason": "r", "lines": [line_digest(hit_line)]}):                              # no path
            put(ALLOW, json.dumps({"pinned": [bad], "allow": base_allow}))
            assert run() == 1 and any("pinned entry" in l for l in lines), (bad, lines)
        put(SWEPT_CODE[0], "ok\n" + hit_line + "\n")
        put(ALLOW, json.dumps({"pinned": [{"path": "tools/f3_gate.py", "reason": "r", "lines": [line_digest(hit_line)]}], "allow": base_allow}))
        put("tools/f3_gate.py", "ok\n")
        assert run() == 1 and any("has no hit now" in l for l in lines), lines            # a pin names a file's own line only
        put(ALLOW, json.dumps({"allow": base_allow}))
        put(SWEPT_CODE[0], "ok\n")
        put("tools/f3_gate.py", "ok\n")
        assert main(["--root", d, "--line-digest", "%s:2" % SWEPT_CODE[0]]) == 2, "a missing line is refused"
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("f3_gate: selftest ok (%d pattern ids)" % len(IDS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
