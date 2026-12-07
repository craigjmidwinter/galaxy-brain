#!/usr/bin/env python3
"""peercreds_plan.py: a READ-ONLY plan for #4b step 5a (per-node credentials, both directions).

For each peer in a runners file it reports, from THIS machine's point of view:
  - the peer's fingerprint and its bearer= transport;
  - whether this machine already has its per-node secret for that peer ($GB_STATE/peer-creds/<fp>):
    yes / no / unsafe (the file is checked with brainstem's own reader; the secret is never printed);
  - whether the line carries the rollout bridge `legacy-token=1`;
  - and the exact commands still to run: here `gb peer-token create --for <peer>`, there
    `gb peer-token accept <this machine's name there> sha256:<hash printed by create>`.
With --conductor it also reports path B (this runner's credential for its conductor, from conductor.json).
On Windows it also reports whether each present credential file's ACL is restricted (owner and readers only
the current user, SYSTEM and Administrators: galaxybrain.creds' native check), since POSIX mode bits mean
nothing there. It flags ORPHANS: peer-creds files whose fingerprint matches no runners line (nor the
conductor's), which a removed or re-keyed peer leaves behind.

It runs nothing, writes nothing, contacts no host. Re-run it after each step: a peer is done when this
side shows `per-node: yes` and the conductor's /api/health federation no longer lists it under `legacy`.

  python3 tools/peercreds_plan.py [--runners PATH] [--gb-state DIR] [--conductor] [--json]
  python3 tools/peercreds_plan.py --selftest
"""
import argparse
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "brainstem", "bin"))
sys.path.insert(0, os.path.join(ROOT, "galaxy-brain"))
import _stem_fedbearer as FB  # noqa: E402


def windows_acl(path, check=None):
    """'private' / 'NOT private' on Windows (galaxybrain.creds' native ACL query), '' elsewhere."""
    if os.name != "nt" and check is None:
        return ""
    if check is None:
        from galaxybrain import creds
        check = creds._windows_acl_private
    return "private" if check(path) else "NOT private"


def peer_rows(runners_path, gb_state, me=None, acl_check=None):
    status, detail, peers = FB.read_runners(runners_path)
    rows = []
    for p in peers:
        if me and p["name"] == me:
            continue
        fp = p.get("fingerprint") or ""
        lab = p.get("labels") or {}
        cred, why = FB.read_peer_cred(fp, gb_state)
        have = "yes" if cred else ("unsafe" if why.startswith("peer credential unsafe") else
                                   "no" if why in ("no peer credential",) else why)
        del cred
        todo = []
        if have != "yes":
            todo.append("here:  gb peer-token create --for %s" % p["name"])
            todo.append("there: gb peer-token accept <this machine's name on %s> sha256:<hash from create>"
                        % p["name"])
        if have == "yes" and FB.legacy_opt_in(lab):
            todo.append("then:  remove legacy-token=1 from %s's runners line (per-node credential present)"
                        % p["name"])
        acl = ""
        name = FB.creds_filename(fp)
        if name and os.path.exists(os.path.join(gb_state, FB.PEER_CREDS_DIR, name)):
            acl = windows_acl(os.path.join(gb_state, FB.PEER_CREDS_DIR, name), acl_check)
            if acl == "NOT private":
                todo.insert(0, "fix:   restrict the ACL of peer-creds/%s (owner, SYSTEM, Administrators only)" % name)
        rows.append({"peer": p["name"], "fingerprint": fp, "bearer": lab.get(FB.LABEL, ""),
                     "legacy_label": lab.get(FB.LEGACY_LABEL) == "1", "per_node": have, "acl": acl,
                     "todo": todo})
    return status, detail, rows


def orphans(gb_state, fingerprints):
    """peer-creds files whose name is no listed fingerprint's (names only; nothing is opened)."""
    known = {FB.creds_filename(fp) for fp in fingerprints if FB.creds_filename(fp)}
    d = os.path.join(gb_state, FB.PEER_CREDS_DIR)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    return [n for n in names if n not in known]


def conductor_row(gb_state):
    path = os.path.join(gb_state, "conductor.json")
    try:
        with open(path, encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    fp = str(rec.get("fingerprint") or "")
    cred, why = FB.read_peer_cred(fp, gb_state)
    have = "yes" if cred else why
    del cred
    cname = str(rec.get("name") or "").strip() or "<conductor name>"
    todo = [] if have == "yes" else [
        "here:  gb peer-token create --for %s" % cname,
        "there: gb peer-token accept <this runner's name on the conductor> sha256:<hash from create> --role runner"]
    return {"peer": "conductor (path B)", "fingerprint": fp or "(no fingerprint in conductor.json)",
            "bearer": "", "legacy_label": None, "per_node": have, "todo": todo}


def render(status, detail, rows, orphan_names=()):
    out = ["runners file: %s (%s)" % (status, detail)]
    for r in rows:
        out.append("%-22s per-node: %-8s bearer=%-12s legacy-token=1: %s%s" % (
            r["peer"], r["per_node"], r["bearer"] or "-",
            {True: "yes", False: "no", None: "-"}[r["legacy_label"]],
            ("  acl: " + r["acl"]) if r.get("acl") else ""))
        out += ["    " + t for t in r["todo"]]
    done = sum(1 for r in rows if r["per_node"] == "yes")
    out.append("per-node credentials present for %d of %d peers" % (done, len(rows)))
    for n in orphan_names:
        out.append("ORPHAN peer-creds/%s: no runners line (nor the conductor) has this fingerprint; "
                   "revoke it on the peer it was made for, then delete it here" % n)
    return "\n".join(out)


def selftest():
    # The bridge-removal hint shows only while the legacy-token=1 opt-in is honoured, which FB stops
    # after LEGACY_TOKEN_SUNSET (UTC). Pinned far ahead here, so the selftest tests the hint and not
    # today's date (Bosun on 25c5e4ae: it failed from 2027-01-01 UTC).
    keep, FB.LEGACY_TOKEN_SUNSET = FB.LEGACY_TOKEN_SUNSET, "9999-12-31"
    try:
        return _selftest()
    finally:
        FB.LEGACY_TOKEN_SUNSET = keep


def _selftest():
    tmp = tempfile.mkdtemp(prefix="peercreds-plan-")
    gst = os.path.join(tmp, "gb")
    os.makedirs(os.path.join(gst, FB.PEER_CREDS_DIR))
    fa, fb_ = "SHA256:" + "Aa" * 22, "SHA256:" + "Bb" * 22
    rp = os.path.join(tmp, "runners")
    FB._write_runners_fixture(rp, ["%s alpha host=10.0.0.2,bearer=lan-http,legacy-token=1" % fa,
                                   "%s beta host=10.0.0.3,bearer=lan-http" % fb_])
    secret = "ef" * 32
    cp = os.path.join(gst, FB.PEER_CREDS_DIR, FB.creds_filename(fa))
    with open(cp, "w") as f:
        f.write(secret + "\n")
    os.chmod(cp, 0o600)
    st, det, rows = peer_rows(rp, gst)
    by = {r["peer"]: r for r in rows}
    assert by["alpha"]["per_node"] == "yes" and any("remove legacy-token=1" in t for t in by["alpha"]["todo"])
    assert by["beta"]["per_node"] == "no" and by["beta"]["todo"][0].startswith("here:  gb peer-token create")
    text = render(st, det, rows) + json.dumps(rows)
    assert secret not in text, "the secret must never be printed"
    if os.name != "nt":
        os.chmod(cp, 0o644)
        assert {r["peer"]: r for r in peer_rows(rp, gst)[2]}["alpha"]["per_node"] == "unsafe"
    # orphans: a file for a fingerprint no runners line names
    gone = "SHA256:" + "Zz" * 22
    op = os.path.join(gst, FB.PEER_CREDS_DIR, FB.creds_filename(gone))
    with open(op, "w") as f:
        f.write("ab" * 32 + "\n")
    os.chmod(op, 0o600)
    assert orphans(gst, [fa, fb_]) == [FB.creds_filename(gone)], orphans(gst, [fa, fb_])
    assert "ORPHAN" in render(st, det, rows, orphans(gst, [fa, fb_]))
    # the Windows ACL report, with the native check stubbed (it is powershell on Windows)
    if os.name != "nt":
        os.chmod(cp, 0o600)
    r2 = {r["peer"]: r for r in peer_rows(rp, gst, acl_check=lambda p: False)[2]}
    assert r2["alpha"]["acl"] == "NOT private" and r2["alpha"]["todo"][0].startswith("fix:"), r2["alpha"]
    assert {r["peer"]: r for r in peer_rows(rp, gst, acl_check=lambda p: True)[2]}["alpha"]["acl"] == "private"
    print("peercreds_plan selftest: ok (present/absent/unsafe, bridge removal hint, orphans, Windows ACL "
          "report, the secret never printed)")
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runners", help="runners file (default: $CC_COCKPIT_STATE or ~/.cockpit, then runners)")
    ap.add_argument("--gb-state", help="Galaxy Brain state dir (default: $GB_STATE or ~/.fabric)")
    ap.add_argument("--me", help="this machine's name in the runners file, skipped (default: the runner-name "
                    "file next to the runners file, as stemd reads it)")
    ap.add_argument("--conductor", action="store_true", help="also report path B (conductor.json)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    gst = a.gb_state or FB.gb_state()
    rp = a.runners or os.path.join(os.environ.get("CC_COCKPIT_STATE") or os.path.expanduser("~/.cockpit"),
                                   "runners")
    me = a.me if a.me is not None else FB.self_name(os.path.dirname(rp))   # stemd's own rule: runner-name
    st, det, rows = peer_rows(rp, gst, me)
    if a.conductor:
        c = conductor_row(gst)
        if c:
            rows.append(c)
    orph = orphans(gst, [r["fingerprint"] for r in rows])
    print(json.dumps({"peers": rows, "orphans": orph}, indent=2) if a.json else render(st, det, rows, orph))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
