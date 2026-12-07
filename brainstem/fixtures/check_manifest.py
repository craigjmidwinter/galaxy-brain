#!/usr/bin/env python3
"""Verify fixtures/ against fixtures/MANIFEST.json.

    python3 fixtures/check_manifest.py          # check, exit 1 on any drift
    python3 fixtures/check_manifest.py -q       # only the summary line

WHY, AND IT IS THE SAME REASON docs/gen-cli.py EXISTS. The README says the
fixtures "are real captures from this machine, reviewed for private content
before commit; see fixtures/MANIFEST.json for the provenance of each", and
capture.py says every entry "names the command that produced it, the
window/session it came from, and when". The manifest already records a sha256
and a byte count for all fifteen — and until 2026-08-25 nothing compared them
to the files. A promise nobody verifies is the defect it exists to prevent, and
docs/CLI.md had already demonstrated that in this repo.

The risk is not hypothetical and not malicious. This project renames things:
`cc-cockpit` became `sett` became Brainstem, `agent-fabric` became Galaxy Brain,
and those old names appear THROUGHOUT these captures because the captures are
verbatim terminal output from the era that used them. A sweep that tidied
`fixtures/panes/never-started-shell.txt` would not be vandalism, it
would be somebody being helpful — and it would silently turn evidence into
something written to agree with the classifier, which is exactly what the house
rule (memory: verify-classifiers-against-real-panes) exists to forbid.

WHAT IT CHECKS, and each is a different way for the claim to stop being true:

  - every file in fixtures/ has an entry, so a capture cannot arrive unrecorded;
  - every entry has a file, so a deleted capture cannot leave a claim behind;
  - sha256 and byte count agree, so a file cannot be edited in place;
  - every entry names when it was captured and the command that produced it,
    because "real capture" without provenance is just an assertion.

`.py` helpers under fixtures/ are tools, not evidence, and are skipped.
"""

import hashlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(HERE, "MANIFEST.json")


def on_disk():
    out = set()
    for root, _dirs, files in os.walk(HERE):
        for f in files:
            if f == "MANIFEST.json" or f.endswith(".py"):
                continue
            out.add(os.path.relpath(os.path.join(root, f), HERE))
    return out


def _selftest():
    """A verifier nobody verifies is the defect it exists to prevent.

    docs/gen-cli.py got this treatment on 2026-08-25 after a mutation showed
    its `--check` could be made to always pass with nothing going red. This
    file shipped the same day with the same hole: it was proved to bite by
    appending a newline to a capture BY HAND, and nothing in the suite did that
    again afterwards.

    Every failure branch below is a different way for "the fixtures are real
    captures" to stop being true, and each is exercised against a temp tree so
    the real one is never touched."""
    import contextlib
    import shutil
    import tempfile
    global HERE, MANIFEST
    real_here, real_manifest = HERE, MANIFEST
    tmp = tempfile.mkdtemp(prefix="check-manifest-selftest-")

    def main(argv, _real=globals()["main"]):
        # The findings are the POINT of every call below, so they would print
        # thirty lines of expected failure into a suite whose whole value is
        # that a red line means something. Swallowed here and nowhere else.
        with contextlib.redirect_stdout(io.StringIO()):
            return _real(argv)

    try:
        HERE = tmp
        MANIFEST = os.path.join(tmp, "MANIFEST.json")
        os.makedirs(os.path.join(tmp, "panes"))
        body = b"a captured pane\n"
        with open(os.path.join(tmp, "panes", "one.txt"), "wb") as f:
            f.write(body)
        # A .py helper is a tool, not evidence, and must not need an entry.
        with open(os.path.join(tmp, "helper.py"), "w") as f:
            f.write("x = 1\n")

        def manifest(**over):
            entry = {"bytes": len(body),
                     "sha256": hashlib.sha256(body).hexdigest(),
                     "captured_at": "2026-08-25T00:00:00-0500",
                     "provenance": "tmux capture-pane -p -t @1",
                     "kind": "capture", "type": "pane"}
            entry.update(over)
            with io.open(MANIFEST, "w", encoding="utf-8") as f:
                json.dump({"fixtures": {"panes/one.txt": entry}}, f)

        manifest()
        assert main(["-q", "--min-zero"]) == 0, "a correct tree must verify"

        # 1) a capture arriving unrecorded
        with open(os.path.join(tmp, "panes", "two.txt"), "wb") as f:
            f.write(b"unlisted\n")
        assert main(["-q", "--min-zero"]) == 1, "an unlisted capture passed"
        os.remove(os.path.join(tmp, "panes", "two.txt"))
        assert main(["-q", "--min-zero"]) == 0

        # 2) an entry left behind by a deleted capture
        os.rename(os.path.join(tmp, "panes", "one.txt"),
                  os.path.join(tmp, "panes", "moved.txt"))
        assert main(["-q", "--min-zero"]) == 1, "a missing file passed"
        os.rename(os.path.join(tmp, "panes", "moved.txt"),
                  os.path.join(tmp, "panes", "one.txt"))
        assert main(["-q", "--min-zero"]) == 0

        # 3) the file edited in place — the case this exists for
        with open(os.path.join(tmp, "panes", "one.txt"), "ab") as f:
            f.write(b"\n")
        assert main(["-q", "--min-zero"]) == 1, "an edited capture passed"
        with open(os.path.join(tmp, "panes", "one.txt"), "wb") as f:
            f.write(body)
        assert main(["-q", "--min-zero"]) == 0

        # 4) ...and an edit that keeps the LENGTH, which the byte count alone
        #    would miss. This is why the hash is checked and not just the size.
        with open(os.path.join(tmp, "panes", "one.txt"), "wb") as f:
            f.write(b"A captured pane\n")
        assert len(b"A captured pane\n") == len(body)
        assert main(["-q", "--min-zero"]) == 1, "a same-length edit passed the hash check"
        with open(os.path.join(tmp, "panes", "one.txt"), "wb") as f:
            f.write(body)

        # 5) provenance: a "real capture" with no time or no command is an
        #    assertion, not evidence.
        manifest(captured_at="")
        assert main(["-q", "--min-zero"]) == 1, "an entry with no capture time passed"
        manifest(provenance="   ")
        assert main(["-q", "--min-zero"]) == 1, "an entry naming no command passed"
        manifest()
        assert main(["-q", "--min-zero"]) == 0, "the tree must still verify at the end"
    finally:
        HERE, MANIFEST = real_here, real_manifest
        shutil.rmtree(tmp, ignore_errors=True)
    print("check_manifest: selftest ok")
    return 0


def main(argv):
    if "--selftest" in argv:
        return _selftest()
    quiet = "-q" in argv
    # THE FLOOR IS EXPLICIT, NOT INFERRED. It was first scoped by comparing
    # HERE against the value captured at import — which works until another
    # tool copies this file and rewrites that line, as fixtures/capture.py's
    # selftest does, and then a one-fixture temp tree fails a floor meant for
    # the repo. A flag says which run is the real one instead of guessing.
    floor = 0 if "--min-zero" in argv else 10
    try:
        with io.open(MANIFEST, encoding="utf-8") as f:
            entries = json.load(f)["fixtures"]
    except (OSError, ValueError, KeyError) as e:
        print("check_manifest: cannot read MANIFEST.json: %s" % e)
        return 1

    problems = []
    files = on_disk()
    for name in sorted(files - set(entries)):
        problems.append("%s is on disk with no manifest entry" % name)
    for name in sorted(set(entries) - files):
        problems.append("%s is in the manifest and not on disk" % name)

    for name in sorted(set(entries) & files):
        e = entries[name]
        raw = open(os.path.join(HERE, name), "rb").read()
        want = e.get("sha256")
        if want:
            got = hashlib.sha256(raw).hexdigest()
            if got != want:
                # Say WHICH way it moved: a fixture that grew is usually an
                # append, one that shrank is usually an edit, and the two get
                # investigated differently.
                problems.append(
                    "%s was modified: sha256 %s… on disk, %s… recorded "
                    "(%d bytes now, %s recorded)"
                    % (name, got[:12], want[:12], len(raw),
                       e.get("bytes", "?")))
        elif not quiet:
            problems.append("%s has no sha256 to check against" % name)
        if e.get("bytes") is not None and len(raw) != e["bytes"]:
            problems.append("%s is %d bytes, manifest says %d"
                            % (name, len(raw), e["bytes"]))
        if not e.get("captured_at"):
            problems.append("%s does not say when it was captured" % name)
        if not (e.get("provenance") or "").strip():
            problems.append("%s does not name the command that produced it"
                            % name)

    if problems:
        print("check_manifest: %d problem(s)" % len(problems))
        for p in problems:
            print("  - %s" % p)
        print("check_manifest: a fixture is EVIDENCE — re-capture it with "
              "fixtures/capture.py (or, for a `synthetic` entry, re-run "
              "tools/synth_brainstem_fixtures.py) rather than editing it to agree")
        return 1
    # A CHECK WITH NOTHING TO CHECK IS NOT A PASS. Any check that pulls its
    # expected value out of a document has two failure modes — the value
    # being WRONG and the value being MISSING — and the second defaults to
    # success in almost every naive spelling of it. That is how the coverage
    # guard in run-tests.sh turned itself off on 2026-08-25: a README rewrite
    # removed the sentence it grepped for, `[ -n "$want" ]` read an absent
    # claim as nothing to check, and three suites were added over the silence.
    #
    # Measured: an empty MANIFEST.json printed "0 fixtures verified" and
    # exited 0. Every fixture could be deleted, or this file's parse could
    # break, and the suite would report the evidence base intact. The floor
    # is below today's count and above zero; raising it is the deliberate
    # cost of removing a fixture.
    # ...but ONLY for this repo's own tree. The selftest above runs this same
    # function over a temp directory holding one synthetic fixture, and a floor
    # that fired there would be a floor on the test rather than on the
    # evidence. `_REAL` is captured at import, before anything can repoint HERE.
    if len(entries) < floor:
        print("check_manifest: MANIFEST.json lists %d fixtures, fewer than the "
              "floor of %d. This verifies whatever it is given and would pass "
              "on an empty file, so an empty one is the failure."
              % (len(entries), floor))
        return 1
    print("check_manifest: %d fixtures verified against MANIFEST.json"
          % len(entries))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
