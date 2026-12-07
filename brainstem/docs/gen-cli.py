#!/usr/bin/env python3
"""Generate docs/CLI.md from every command's own --help.

    python3 docs/gen-cli.py            # rewrite docs/CLI.md
    python3 docs/gen-cli.py --check    # exit 1 if it is out of date, print the drift

WHY THIS EXISTS, and it is not a nicety. `docs/CLI.md` line 3 has always said
"generated from its own `--help` so it cannot drift from the code". Nothing
generated it. It was hand-written, and on 2026-08-25 an outside acceptance run
found it missing `stem`, `stem-home` and `stem-codex-hook` — all three of which
`run-tests.sh` exercises — while documenting `cockpit`, which is a symlink to
`stem`. So the file was drifting in both directions at once behind a sentence
promising it could not.

That is this repo's own recorded failure shape, one layer out: a message
describing a vigilance the code never had. The fix is not to soften the
sentence. It is to make it true and then to check it, which is what `--check`
is for and why `run-tests.sh` calls it.

DISCOVERED, NOT LISTED — the same rule `run-tests.sh` follows, for the same
reason: a hardcoded list is a list that goes stale the first busy week, and
this file exists because one did.

  - `bin/_*` is library code, not a command.
  - **Symlinks are skipped.** Every `cockpit-*` name is a symlink onto its
    `stem-*` file, so documenting both would print the same help twice under
    two headings and imply two programs. The alias rule is stated once in the
    header instead.
  - Anything left has to answer `--help` in under ten seconds without a tmux
    server, a network or a tty. One that cannot is a bug in that tool, so it is
    reported rather than skipped quietly.
"""

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BIN = os.path.join(ROOT, "bin")
OUT = os.path.join(HERE, "CLI.md")

HEADER = """# CLI reference

Every command, generated from its own `--help` by `docs/gen-cli.py`, which
`run-tests.sh` re-runs with `--check` so this file cannot drift from the code.
Edit the tool's `--help`, not this file; a hand edit here fails the suite.

`--selftest` exists on all of them, is hidden from help, and runs against a
fake tmux and a temp state dir — no live fleet, no network, no tty.

Every command also answers to a `cockpit-` name (`cockpit-status`,
`cockpitd`, `cockpit`): those are symlinks onto the files below, not separate
programs, and they are not documented separately for that reason.
"""


def commands():
    """Every real command in bin/, in a stable order."""
    out = []
    for name in sorted(os.listdir(BIN)):
        path = os.path.join(BIN, name)
        if name.startswith("_") or name.startswith("."):
            continue
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        # Git archives and some Windows extractors materialize a Unix symlink as
        # a tiny text file containing only its relative target. Treat that as the
        # same alias the checkout intended, rather than trying to run `stem` as
        # Python and making the native-Windows docs check impossible.
        # (This and the nt branch below are ported from the Windows machine's fork of
        # gen-cli.py, job 20260928-022737-e7e79e, sha256-verified: its own
        # tree had `bin/cockpit` as a 4-byte file reading `stem`.)
        try:
            if os.path.getsize(path) < 80:
                with open(path, encoding="utf-8") as handle:
                    target = handle.read().strip()
                if target and target == os.path.basename(target) and \
                        os.path.isfile(os.path.join(BIN, target)):
                    continue
        except (OSError, UnicodeError):
            pass
        if not os.access(path, os.X_OK):
            continue
        if os.name == "nt":
            # NTFS has no Unix executable bit, so os.access(X_OK) accepts an
            # ordinary text file. These commands are invoked with Python below;
            # the Python shebang is the native-Windows executable marker.
            try:
                with open(path, encoding="utf-8") as handle:
                    if not handle.readline().startswith("#!"):
                        continue
            except (OSError, UnicodeError):
                continue
        out.append((name, path))
    return out


def _timeout():
    """Seconds one `--help` may take. stemd imports a great deal before argparse answers: 0.4 s idle, 7 s on a busy
    developer machine, 14 s on the loaded fabric host (2026-11-30), where the old fixed 10 s failed the check for no
    fault of the docs. 60 s by default; GEN_CLI_TIMEOUT overrides it, and a value that is not a positive number is
    ignored."""
    try:
        v = float(os.environ.get("GEN_CLI_TIMEOUT", ""))
        return v if v > 0 else 60.0
    except ValueError:
        return 60.0


HELP_TIMEOUT = _timeout()


def help_text(name, path):
    try:
        # UTF-8 both ways (fork, for Windows): every --help here carries an em
        # dash, and a cp1252 console garbles it into a false --check failure.
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        p = subprocess.run([sys.executable, path, "--help"],
                           capture_output=True, text=True, encoding="utf-8",
                           env=env, timeout=HELP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise SystemExit("gen-cli: %s --help did not answer in %gs (a loaded machine: set GEN_CLI_TIMEOUT higher)"
                        % (name, HELP_TIMEOUT))
    if p.returncode != 0:
        raise SystemExit("gen-cli: %s --help exited %d:\n%s"
                         % (name, p.returncode, p.stderr.strip()[:400]))
    return p.stdout.rstrip("\n")


# Python 3.13 changed how argparse prints an option with a short and a long
# form: `-n, --lines LINES` where 3.12 prints `-n LINES, --lines LINES`, and
# re-wraps the column to fit. CI generates this file on 3.14; fabric runs
# 3.12.3. Byte equality made the check fail on every 3.12 host for a change
# in layout rather than content, so --check falls back to comparing the text
# with that one form folded and all whitespace dropped. The words, the
# options, the metavars and their order still have to match.
_INVOCATION = re.compile(r"(?<!\S)(-\w) (\S+), (--[\w-]+) \2(?!\S)")
_STAR_NARGS = re.compile(r"\[([\w-]+) \[\1 \.\.\.\]\]")


def neutral(text):
    """`text` with Python-version help layout removed — see _INVOCATION."""
    # Python < 3.10 heads the section "optional arguments:"; 3.10 renamed it.
    text = text.replace("optional arguments:", "options:")
    # Python < 3.9 prints a nargs='*' positional as `[x [x ...]]`; 3.9+ as `[x ...]`.
    text = _STAR_NARGS.sub(r"[\1 ...]", text)
    return re.sub(r"\s+", "", _INVOCATION.sub(r"\1, \3 \2", text))


def render():
    parts = [HEADER]
    for name, path in commands():
        parts.append("\n## `%s`\n\n```\n%s\n```\n" % (name, help_text(name, path)))
    return "".join(parts)


def _selftest():
    """A verifier nobody verifies is the defect it exists to prevent.

    `--check` is what makes docs/CLI.md's promise true, and a mutation campaign
    on 2026-08-25 replaced its comparison with `if True:` — every suite stayed
    green, because nothing here had a test at all. So: a temp bin/ with two
    real commands, a symlink onto one, a `_library.py` and a non-executable
    file, driven through the same main() the suite calls."""
    import shutil
    import tempfile
    global BIN, OUT
    real_bin, real_out = BIN, OUT
    tmp = tempfile.mkdtemp(prefix="gen-cli-selftest-")
    try:
        BIN = os.path.join(tmp, "bin")
        OUT = os.path.join(tmp, "CLI.md")
        os.makedirs(BIN)
        for name in ("stem-alpha", "stem-beta"):
            p = os.path.join(BIN, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env python3\nimport sys\n"
                        "print('usage: %s [-h]\\n\\ndoes %s')\n"
                        % (name, name))
            os.chmod(p, 0o755)
        try:
            os.symlink(os.path.join(BIN, "stem-alpha"),
                       os.path.join(BIN, "cockpit-alpha"))
        except OSError:
            # Ordinary Windows accounts cannot create symlinks unless Developer
            # Mode is enabled. The extracted-archive representation exercises
            # the same discovery branch there.
            with open(os.path.join(BIN, "cockpit-alpha"), "w", encoding="utf-8") as f:
                f.write("stem-alpha")
        # A MATERIALISED symlink: what an archive extractor leaves for one.
        # Made EXECUTABLE on purpose, so it is the alias test that excludes it
        # and not the missing X bit -- on Linux the latter would pass this
        # vacuously, which is exactly how the branch would rot untested.
        with open(os.path.join(BIN, "cockpit-beta"), "w", encoding="utf-8") as f:
            f.write("stem-beta")
        os.chmod(os.path.join(BIN, "cockpit-beta"), 0o755)
        with open(os.path.join(BIN, "_library.py"), "w") as f:
            f.write("x = 1\n")
        os.chmod(os.path.join(BIN, "_library.py"), 0o755)
        with open(os.path.join(BIN, "notes.txt"), "w") as f:
            f.write("not a command\n")

        assert [n for n, _p in commands()] == ["stem-alpha", "stem-beta"], \
            "aliases, a _library and a plain file are not commands: %r" \
            % [n for n, _p in commands()]

        #    ...the negative control: a small file naming something that is
        #    NOT a command beside it is not an alias, and stays a command.
        stray = os.path.join(BIN, "stem-gamma")
        with open(stray, "w", encoding="utf-8") as f:
            f.write("stem-nothing")
        os.chmod(stray, 0o755)
        assert "stem-gamma" in [n for n, _p in commands()], \
            "an alias must name a real file beside it"
        #    ...and on nt, where X_OK is true of any file, only a shebang makes
        #    a command. os.name is flipped around commands() alone.
        with open(stray, "w", encoding="utf-8") as f:
            f.write("print('no shebang, and long enough not to read as an "
                    "alias')\n")
        real_name = os.name
        try:
            os.name = "nt"
            on_nt = [n for n, _p in commands()]
        finally:
            os.name = real_name
        assert on_nt == ["stem-alpha", "stem-beta"], on_nt
        if real_name != "nt":
            assert "stem-gamma" in [n for n, _p in commands()], \
                "off nt the X bit decides, as before"
        os.remove(stray)

        assert main([]) == 0
        body = open(OUT, encoding="utf-8").read()
        assert "## `stem-alpha`" in body and "does stem-beta" in body, body
        assert "cockpit-alpha" not in body and "cockpit-beta" not in body, \
            "an alias was documented twice"
        assert main(["--check"]) == 0, "freshly generated and already stale"

        # THE FAILURE PATH, which is the whole point and was the untested half.
        with open(OUT, "a", encoding="utf-8") as f:
            f.write("\n## `stem-invented`\n")
        assert main(["--check"]) == 1, "a hand-added heading passed --check"

        os.remove(os.path.join(BIN, "stem-beta"))
        # Its materialised alias goes with it: one naming a missing target is,
        # by the rule above, not an alias — the fork's behaviour, kept.
        os.remove(os.path.join(BIN, "cockpit-beta"))
        assert main(["--check"]) == 1, "a removed command passed --check"
        assert main([]) == 0 and main(["--check"]) == 0, "regenerate must settle"

        # A DRIFTED --help IS DRIFT TOO, not just a missing name: the same set
        # of commands with different text has to fail, or the file can rot in
        # place while every heading still matches.
        with open(os.path.join(BIN, "stem-alpha"), "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\n"
                    "print('usage: stem-alpha [-h]\\n\\ndoes something ELSE')\n")
        assert main(["--check"]) == 1, "a changed --help passed --check"

        # LAYOUT IS NOT DRIFT: the 3.12 and 3.13+ renderings of one option
        # are the same content, and a renamed metavar is not.
        new = "  -n, --lines LINES  lines to capture"
        old = "  -n LINES, --lines LINES\n                        lines to capture"
        assert neutral(new) == neutral(old), (neutral(new), neutral(old))
        assert neutral(new) != neutral(old.replace("LINES,", "ROWS,")
                                       .replace("--lines LINES", "--lines ROWS"))
        assert neutral("  -k {a,b}, --kind {a,b}  x") == neutral("  -k, --kind {a,b}  x")
    finally:
        BIN, OUT = real_bin, real_out
        shutil.rmtree(tmp, ignore_errors=True)
    # the --help time limit: 60 s by default, GEN_CLI_TIMEOUT overrides it, junk and non-positive values are ignored
    _was = os.environ.pop("GEN_CLI_TIMEOUT", None)
    try:
        assert _timeout() == 60.0
        os.environ["GEN_CLI_TIMEOUT"] = "120"
        assert _timeout() == 120.0
        for bad in ("abc", "0", "-5", ""):
            os.environ["GEN_CLI_TIMEOUT"] = bad
            assert _timeout() == 60.0, bad
    finally:
        os.environ.pop("GEN_CLI_TIMEOUT", None)
        if _was is not None:
            os.environ["GEN_CLI_TIMEOUT"] = _was
    print("gen-cli: selftest ok")
    return 0


def main(argv):
    if "--selftest" in argv:
        return _selftest()
    want = render()
    if "--check" not in argv:
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(want)
        print("gen-cli: wrote %s (%d commands)" % (OUT, len(commands())))
        return 0
    try:
        with open(OUT, encoding="utf-8") as f:
            have = f.read()
    except OSError:
        have = ""
    if have == want:
        print("gen-cli: CLI.md is current (%d commands)" % len(commands()))
        return 0
    if neutral(have) == neutral(want):
        print("gen-cli: CLI.md is current (%d commands) — differs only in this "
              "Python's argparse layout; regenerate on CI's Python, not here"
              % len(commands()))
        return 0
    # Name the drift rather than only reporting inequality: "the docs are
    # stale" is not actionable and "stem-home is undocumented" is.
    documented = set(l[4:].strip("`\n") for l in have.splitlines()
                     if l.startswith("## `"))
    actual = set(n for n, _ in commands())
    missing = sorted(actual - documented)
    extra = sorted(documented - actual)
    if missing:
        print("gen-cli: UNDOCUMENTED: %s" % ", ".join(missing))
    if extra:
        print("gen-cli: documented but not a command: %s" % ", ".join(extra))
    if not missing and not extra:
        print("gen-cli: same commands, but a --help text has changed")
    print("gen-cli: run `python3 docs/gen-cli.py` to regenerate")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
