#!/usr/bin/env python3
"""peercreds_parity.py: stemd and gbd name a peer's credential file the same way (#4b, security review C3).

stemd presents this machine's per-node secret for a peer from `$GB_STATE/peer-creds/<name>`; gbd's
`transport.outbound_token` presents the same secret from the same file. A fingerprint is `SHA256:` +
base64, so it holds `/`, `+` and `=`, and the two agree only if they encode those identically.
brainstem may not import galaxybrain (tools/boundaries.py), so `_stem_fedbearer.creds_filename` is a
port; this file, at the repository root where both may be imported, checks the two give the same name
for every valid fingerprint and that brainstem refuses (None) every one gbd refuses (ValueError).
brainstem also refuses any encoded name outside ^SHA256-[A-Za-z0-9_-]{20,60}$; that stricter check
must never refuse a fingerprint gbd accepts, which this proves too.

  python3 tools/peercreds_parity.py             check (exit 1 on any difference)
  python3 tools/peercreds_parity.py --selftest  a deliberately different encoder is caught

Standard library only. (Fingerprint set adapted from W2's d921c9c.)
"""
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "galaxy-brain"))
sys.path.insert(0, os.path.join(ROOT, "brainstem", "bin"))


def fingerprints():
    b = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    good = []
    for tail in ("", "=", "=="):
        for mid in ("", "+", "/", "+/", "/+", "++", "//", "+/+/"):
            good.append("SHA256:" + b + mid + "AbCdE" + tail)
            good.append("SHA256:" + (mid + "Qq") * 4 + b[:20] + tail)
    good += ["SHA256:" + "A" * 20, "SHA256:" + "A" * 60, "SHA256:" + "/" * 43, "SHA256:" + "+" * 43]
    bad = ["", "SHA256:", "SHA256:short", "sha256:" + b + "AbCdE", "SHA256:" + "A" * 19,
           "SHA256:" + "A" * 61, "SHA256:" + b + "===", "SHA256:" + b + "=A",
           "SHA256:" + b + "\n", "SHA256:" + b + "\n../x", "SHA256:" + b + " ", "../etc/passwd",
           "SHA256:" + b + "AbCdE:", "SHA256:" + b + "-_", "SHA256:" + "A" * 43 + "\x00", None, 7, b"x"]
    return good, bad


def gb_name(fn, fp):
    try:
        return fn(fp)
    except (ValueError, TypeError, AttributeError):
        return None


def compare(gb_fn, bs_fn):
    diffs = []
    good, bad = fingerprints()
    for fp in good + bad:
        g, s = gb_name(gb_fn, fp), bs_fn(fp)
        if g != s:
            diffs.append("differs for %r: gbd %r, stemd %r" % (fp, g, s))
    nvalid = sum(1 for fp in good if gb_name(gb_fn, fp) is not None)
    return diffs, nvalid, len(good) + len(bad)


def main(argv):
    from galaxybrain import transport
    import _stem_fedbearer as FB
    if "--selftest" in argv:
        wrong = lambda fp: (None if FB.creds_filename(fp) is None          # noqa: E731
                            else FB.creds_filename(fp).replace("_", "/"))
        diffs, _n, _t = compare(transport._creds_filename, wrong)
        if not diffs:
            print("peercreds_parity selftest: FAILED (a different encoder was not caught)")
            return 1
        print("peercreds_parity selftest: ok (%d differences caught from a wrong encoder)" % len(diffs))
        return 0
    diffs, nvalid, total = compare(transport._creds_filename, FB.creds_filename)
    for d in diffs:
        print("peercreds_parity: " + d)
    if diffs:
        print("peercreds_parity: FAIL, %d of %d fingerprints differ" % (len(diffs), total))
        return 1
    print("peercreds_parity: ok (%d fingerprints, %d valid: same file name; the rest refused by both)"
          % (total, nvalid))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
