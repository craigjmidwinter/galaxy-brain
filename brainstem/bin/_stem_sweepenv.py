"""_stem_sweepenv.py: <state>/sweep.env, the ONE reader (stem-sweep and stem-place share it).

cron gives a program no environment, so a deploy writes this file instead of editing a crontab. Plain
KEY=VALUE lines, `#` starts a comment, NOTHING ELSE: no `export`, no quotes, no $VAR or command
expansion, never passed to a shell or eval'd. Only the names STEM_[A-Z0-9_]+ count; any other line is
ignored. A variable already in the environment WINS. The file is read only when it is owner-only (the
trust files' test, _stem_winacl.trust_problem: group/other-writable or another user's is refused with
one stderr line and nothing is applied). A leading ~ in a value is the home directory, as for the paths
it names.
"""
import os
import re
import stat
import sys

FILE = "sweep.env"
NAME_RE = re.compile(r"STEM_[A-Z0-9_]+$")


def load(home=None, prog="stem"):
    """Apply <state>/sweep.env to os.environ (env wins). Returns the names it set, [] when the file is
    absent, unsafe or empty."""
    import _stem as C
    import _stem_winacl as WACL
    path = os.path.join(home or C.state_home(), FILE)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return []                          # absent is the normal case: say nothing
    try:
        st = os.fstat(fd)
        why = None if stat.S_ISREG(st.st_mode) else "not a regular file"
        why = why or WACL.trust_problem(st, path)
        if why:
            sys.stderr.write("%s: %s ignored (%s)\n" % (prog, path, why))
            return []
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
            fd = None
            text = f.read(65536 + 1)
    except OSError:
        return []
    finally:
        if fd is not None:
            os.close(fd)
    if len(text) > 65536 or st.st_size > 65536:   # BYTES too (text mode counts characters); a cut VALUE: refuse the file, never apply part
        sys.stderr.write("%s: %s ignored (over 64 KiB; refused)\n" % (prog, path))
        return []
    applied = []
    for line in text.splitlines():
        key, eq, val = line.split("#", 1)[0].partition("=")
        key, val = key.strip(), val.strip()
        if eq and NAME_RE.match(key) and key not in os.environ:
            os.environ[key] = os.path.expanduser(val) if val.startswith("~") else val
            applied.append(key)
    return applied


def selftest():
    import shutil
    import tempfile
    d = tempfile.mkdtemp()
    try:
        return _selftest(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _selftest(d):
    p = os.path.join(d, FILE)
    names = ("STEM_SE_A", "STEM_SE_B", "STEM_SE_C", "STEM_SE_D")
    for n in names:
        os.environ.pop(n, None)
    with open(p, "w") as f:
        f.write("# c\nSTEM_SE_A=/x/a  # tail\nexport STEM_SE_B=no\nSTEM_SE_C=$HOME/c\nPATH=/evil\n"
                "STEM_se_x=1\nSTEM_SE_D=~/d\nnonsense\n")
    os.chmod(p, 0o666)
    if os.name != "nt":
        assert load(d) == [] and "STEM_SE_A" not in os.environ        # group/other-writable: refused
        os.chmod(p, 0o600)
    # Windows: owner-only as an operator's own file is; a temp dir's inherited ACL (an unresolved
    # SID's Modify) is refused by the reader (the real-Windows re-measure 8). Rewrites below keep it.
    import _stem_winacl as WACL
    WACL.fixture_owner_only(p)
    before = os.environ["PATH"]
    os.environ["STEM_SE_D"] = "exported"
    got = load(d)
    assert sorted(got) == ["STEM_SE_A", "STEM_SE_C"], got
    assert os.environ["STEM_SE_A"] == "/x/a" and os.environ["STEM_SE_C"] == "$HOME/c"   # never expanded
    assert os.environ["STEM_SE_D"] == "exported" and "STEM_SE_B" not in os.environ and os.environ["PATH"] == before
    assert load(os.path.join(d, "nope")) == []

    def straddle(head, cut, rest, cap=65536):
        gap = cap - len(head) - len(cut)          # the first `cap` bytes end INSIDE the setting cut+rest (a pad comment fills the gap)
        assert gap >= 2
        return head + "#" + "x" * (gap - 2) + "\n" + cut + rest
    for text, want in ((straddle("STEM_SE_A=/x/a\n", "STEM_SE_B=/y", "/z\n"), []),                          # byte 65536 inside '/y/z'
                       (straddle("STEM_SE_A=/x/a\n", "STEM_SE_B=/y/z\n", ""), ["STEM_SE_A", "STEM_SE_B"])):   # exactly the cap
        with open(p, "w", newline="") as f:     # LF exactly: a CRLF on Windows would move the cap's byte
            f.write(text)
        os.chmod(p, 0o600)
        WACL.fixture_owner_only(p)
        for n in names:
            os.environ.pop(n, None)
        got = load(d)
        assert got == want, (want, got)
        assert os.environ.get("STEM_SE_B") in (None, "/y/z"), "never the cut value /y"
    for n in names:
        os.environ.pop(n, None)
    print("_stem_sweepenv selftest ok")
    return 0


if __name__ == "__main__":
    sys.exit(selftest() if "--selftest" in sys.argv else 2)
