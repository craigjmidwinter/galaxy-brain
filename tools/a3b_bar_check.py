#!/usr/bin/env python3
"""a3b_bar_check: the timed two-machine run stays inside its bar, and does what the README says.

    python3 tools/a3b_bar_check.py [ROOT]     exit 0 when both hold, 1 when one does not
    python3 tools/a3b_bar_check.py --selftest

THE BAR. The rubric allows 20 commands or fewer across both machines for the first cross-machine run (A3b). The
security reader's run of 2026-11-30 passed at exactly 20: any command added to tools/timed_a3b.sh would push the next
run over. This counts the commands the script runs, from its own text, without running it:

  on B  the README's first four commands, plus every `bstep "label" ...` call, plus the two timed steps that count
        themselves with `n=$((n+1))` (starting gbd, and the verify on A's bus);
  on A  the commands the script prints for A's operator: the `A_CMDS=` literal, which must equal the lines of the
        printed block, plus one for each `A_CMDS=$((A_CMDS+1))`.

It fails above 20, and it fails when the script has changed shape so that it can no longer count (so a human looks).

THE README. galaxy-brain/README.md, Quickstart step 4 ("Join a second machine", the README's "More machines") lists
the commands for the second machine. Every KIND of command in that block must be one the script runs, and every kind
the script runs must be in that block or on a short list of the script's own extras (the clone, the identity, the
restart of A's daemon, the probe session, the verify). A kind is a command's verb: `gb admit`, `gb peer-token create`,
`gb peer-token accept`, `gb conductor set`, `gbd --bind`, and the two `echo ... >> ~/.fabric/...` lines by the file
they write. The README names trusted-networks once for "both machines"; the script runs it on each. For the commands
that must pair up (admit, runners line, create, accept) the counts across the two machines must match too.

Stdlib only, Python 3.8.
"""
import collections
import os
import re
import sys
import tempfile

BAR = 20
SCRIPT = "tools/timed_a3b.sh"
README = "galaxy-brain/README.md"
#: kinds the script runs that step 4 does not list, on purpose
EXTRAS = {"clone", "cd", "install", "shell", "gb identity", "restart A's daemon", "gb session request", "verify"}
PAIRED = ("gb admit", "runners line", "gb peer-token create", "gb peer-token accept")


def kind(cmd):
    """The kind of one command line, or None for a line that is not a command."""
    c = cmd.strip()
    if not c or c.startswith("#"):
        return None
    if re.search(r">\s*~/\.fabric/trusted-networks", c):
        return "trusted-networks"
    if re.search(r">>\s*~/\.fabric/runners", c):
        return "runners line"
    m = re.match(r"gb (peer-token (?:create|accept)|conductor set|admit|identity|session request)\b", c)
    if m:
        return "gb " + m.group(1)
    if re.match(r"gbd --bind\b", c):
        return "gbd --bind"
    if c.startswith("git clone"):
        return "clone"
    if c.startswith("cd "):
        return "cd"
    if c.startswith("sh install.sh"):
        return "install"
    if c.startswith("exec $SHELL") or c.startswith("exec \\$SHELL"):
        return "shell"
    if c.startswith("(restart A") or c.startswith("systemctl"):
        return "restart A's daemon"
    return None


def readme_kinds(text):
    """Counter of the kinds in the first ```sh block after step 4's heading."""
    i = text.find("**4. Join a second machine**")
    if i < 0:
        raise ValueError("README step 4 ('**4. Join a second machine**') not found")
    m = re.search(r"```sh\n(.*?)```", text[i:], re.S)
    if not m:
        raise ValueError("README step 4 has no sh block")
    out, cur = collections.Counter(), ""
    for line in m.group(1).split("\n"):
        if line.startswith((" ", "\t")) and cur:      # a continuation of the line above
            cur += " " + line.strip()
            continue
        k = kind(cur)
        if k:
            out[k] += 1
        cur = line.rstrip("\\ ").rstrip() if not line.rstrip().endswith("\\") else line.rstrip()[:-1].rstrip()
    k = kind(cur)
    if k:
        out[k] += 1
    return out


def script_facts(text):
    """(b_count, a_count, b_kinds, a_kinds) read from the script's own text; raises ValueError on a shape change."""
    # B: the first four README commands, counted inside the script as `head -4`
    if "head -4" not in text:
        raise ValueError("the script no longer takes the README's first four commands with `head -4`")
    labels = re.findall(r'^\s*bstep "((?:[^"\\]|\\.)*)"', text, re.M)
    labels = [l for l in labels if l != "$cmd"]       # the loop over the README's first four is counted as 4
    if not labels:
        raise ValueError("no `bstep \"label\"` calls found")
    selfcount = len(re.findall(r"n=\$\(\(n\+1\)\)", text)) - 2      # bstep's own, and the `exec $SHELL` branch
    if selfcount != 2:
        raise ValueError("expected 2 self-counting steps (gbd and the verify) besides bstep, found %d" % selfcount)
    b_count = 4 + len(labels) + selfcount
    b_kinds = collections.Counter(["clone", "cd", "install", "shell"])
    for lab in labels:
        k = kind(lab.replace('\\"', '"'))
        if not k:
            raise ValueError("cannot classify B's command: %r" % lab)
        b_kinds[k] += 1
    b_kinds["gbd --bind"] += 1
    b_kinds["verify"] += 1
    # A: the printed block, then the literal count and the increments
    m = re.search(r"cat > \"\$T/a-steps\" <<EOF\n(.*?)\nEOF\n", text, re.S)
    if not m:
        raise ValueError("A's printed steps block (a-steps heredoc) not found")
    a_kinds = collections.Counter()
    for line in m.group(1).split("\n"):
        if line.startswith("  ") and line.strip() and not line.strip().startswith("#"):
            k = kind(line.split("   #")[0].replace("\\`", "`"))
            if k:
                a_kinds[k] += 1
    lits = set(re.findall(r"A_CMDS=(\d+)", text)) - {"0"}      # 0 is the initialiser
    if len(lits) != 1:
        raise ValueError("A_CMDS is set to different literals: %s" % sorted(lits))
    lit = int(lits.pop())
    if sum(a_kinds.values()) != lit:
        raise ValueError("A's printed block lists %d commands but A_CMDS=%d" % (sum(a_kinds.values()), lit))
    incs = len(re.findall(r"A_CMDS=\$\(\(A_CMDS\+1\)\)", text))
    a_kinds["gb session request"] += incs
    return b_count, lit + incs, b_kinds, a_kinds


def check(root, text=None, readme=None):
    """Problems, empty when both hold."""
    probs = []
    try:
        if text is None:
            with open(os.path.join(root, SCRIPT), encoding="utf-8") as f:
                text = f.read()
        if readme is None:
            with open(os.path.join(root, README), encoding="utf-8") as f:
                readme = f.read()
        b, a, bk, ak = script_facts(text)
        rk = readme_kinds(readme)
    except (OSError, ValueError) as e:
        return ["%s: cannot check (%s): update tools/a3b_bar_check.py with the script's new shape" % (SCRIPT, e)]
    if b + a > BAR:
        probs.append("%s runs %d commands (%d on B, %d on A); the bar is %d or fewer (A3b rubric; the security "
                     "reader's 2026-11-30 run passed at exactly %d)" % (SCRIPT, b + a, b, a, BAR, BAR))
    script_kinds = bk + ak
    for k in sorted(set(rk) - set(script_kinds)):
        probs.append("README step 4 lists `%s`, which %s never runs" % (k, SCRIPT))
    for k in sorted(set(script_kinds) - set(rk) - EXTRAS):
        probs.append("%s runs `%s`, which README step 4 does not list" % (SCRIPT, k))
    for k in PAIRED:
        if rk.get(k, 0) != script_kinds.get(k, 0):
            probs.append("`%s`: README step 4 has %d, %s runs %d across both machines" % (
                k, rk.get(k, 0), SCRIPT, script_kinds.get(k, 0)))
    check.counts = (b, a)
    return probs


def selftest():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, SCRIPT), encoding="utf-8") as f:
        text = f.read()
    with open(os.path.join(root, README), encoding="utf-8") as f:
        readme = f.read()
    assert check(root, text, readme) == [], check(root, text, readme)
    b, a = check.counts
    assert b + a <= BAR
    # one more command on B pushes it over the bar
    over = text.replace('  bstep "gb identity" ', '  bstep "gb identity" "gb identity"\n  bstep "gb identity" ', 1)
    assert over != text and any("the bar is 20" in p for p in check(root, over, readme)), "a 21st command must fail"
    # a command the README does not list
    extra = text.replace('  bstep "gb identity" ', '  bstep "gb conductor set --name x" "x"\n  bstep "gb identity" ', 1)
    # (that is a listed kind: it breaks no kind rule, only the bar when at the limit)
    assert extra != text
    # a kind the README lacks
    drop = readme.replace("gb conductor set --name <conductor-name>", "gb conductor SET --name <conductor-name>")
    assert any("conductor set" in p for p in check(root, text, drop)), "a kind missing from the README must fail"
    # a README kind the script never runs
    more = readme.replace("gbd --bind <this-machine-lan-ip>", "gb peer-token create --for x\ngbd --bind <this-machine-lan-ip>", 1)
    assert any("peer-token create" in p for p in check(root, text, more)), "a pairing mismatch must fail"
    # a shape change cannot be counted silently
    assert "cannot check" in check(root, text.replace("head -4", "head -5"), readme)[0]
    assert "cannot check" in check(root, text.replace("A_CMDS=6", "A_CMDS=7", 1), readme)[0], "a miscounted A block"
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--selftest"]:
        selftest()
        print("a3b_bar_check: selftest ok")
        return 0
    root = argv[0] if argv else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    probs = check(root)
    for p in probs:
        print(p)
    if probs:
        print("a3b_bar_check: %d problem(s)" % len(probs))
        return 1
    b, a = check.counts
    print("a3b_bar_check: %s runs %d commands (%d on B, %d on A), bar %d; the kinds agree with README step 4" % (
        SCRIPT, b + a, b, a, BAR))
    return 0


if __name__ == "__main__":
    sys.exit(main())
