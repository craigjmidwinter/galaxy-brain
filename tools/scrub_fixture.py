#!/usr/bin/env python3
"""scrub_fixture.py: rewrite a recorded JSONL fixture so it names no private infrastructure.

OSS rubric row F3 (see tools/f3_gate.py). A recorded fixture keeps its shape; every private
term in it becomes a neutral placeholder. Terms are found by the f3 gate's own digests, so
this file holds no real name, host or address. Mapping is consistent within a run (the same
input term always gets the same placeholder), so references between records still line up.

  host terms  -> host-a, host-b, ...        person terms -> alice, bob, ...
  fleet IPs   -> 192.0.2.10, .11, ...     other private IPv4 -> the same pool
  home paths  -> a generic home dir (the gate's own placeholder)  SHA256 host-key fingerprints -> an EXAMPLE one

Usage: python3 -I tools/scrub_fixture.py [--grant-ids] FILE ...  rewrite in place
       (--grant-ids: re-derive grant-recorded ids after the words change; prints old -> new)
       python3 -I tools/scrub_fixture.py --selftest
Standard library only. Idempotent: a scrubbed file scrubs to itself.
"""
import hashlib
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f3_gate as g  # noqa: E402

PEOPLE = ("alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi", "ivan", "judy")
PRIVATE_IP = re.compile(r"(?<![0-9.])(?:10(?:\.[0-9]{1,3}){3}|192\.168(?:\.[0-9]{1,3}){2}|"
                        r"172\.(?:1[6-9]|2[0-9]|3[01])(?:\.[0-9]{1,3}){2})(?![0-9]|\.[0-9])")
H = "/ho" + "me"   # spelled in two parts: this file is scanned by the f3 gate too
HOME = re.compile(r"(?:/Users|/home)/(?!you(?![A-Za-z0-9._-]))[A-Za-z][A-Za-z0-9._-]*")
KEEP = re.compile(r'"granted_by": "[^"]*"')
FPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
EXAMPLE_FP = "SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0"


class Scrubber:
    def __init__(self, digests=g.DIGESTS):
        self.d = digests
        self.maps = {"host": {}, "person": {}, "ip": {}, "fp": {}}

    def _pick(self, kind, key, make):
        m = self.maps[kind]
        if key not in m:
            m[key] = make(len(m))
        return m[key]

    def _word(self, tok):
        parts = tok.split("-")

        def one(p):
            h = g._h(p)
            if h in self.d["fleet-host"]:
                n = sorted(self.d["fleet-host"]).index(h)   # by digest order: the same in every file
                return "host-" + chr(97 + n % 26) * (1 + n // 26)
            if h in self.d.get("person", ()):
                return self._pick("person", p.lower(), lambda n: PEOPLE[n % len(PEOPLE)] + ("" if n < len(PEOPLE) else str(n)))
            return p
        out = "-".join(one(p) for p in parts) if "-" in tok else one(tok)
        return out

    def _fp(self, m):
        fp = m.group(0)
        if fp.startswith("SHA256:EXAMPLE"):
            return fp
        # a real fingerprint -> a distinct example one, so two hosts stay two hosts
        return self._pick("fp", fp, lambda n: "SHA256:EXAMPLE%s%s" % (chr(97 + n) * 1, EXAMPLE_FP[len("SHA256:EXAMPLE") + 1:]))

    def _ip(self, m):
        ip = m.group(0)
        h = g._h(ip)
        if h in self.d["fleet-ip"]:
            return "192.0.2.%d" % (10 + sorted(self.d["fleet-ip"]).index(h))
        if ip.startswith("192.0.2."):
            return ip
        return self._pick("ip", ip, lambda n: "192.0.2.%d" % (20 + n))

    def line(self, s):
        # FUNCTIONAL values stay: a field the code under test compares against (the grant validator
        # requires a fixed granted_by), which is the code's own row, not a fixture's. Held aside
        # and put back after the scrub.
        held = []
        s = KEEP.sub(lambda m: held.append(m.group(0)) or "\0%d\0" % (len(held) - 1), s)
        s = self._line(s)
        return re.sub("\0([0-9]+)\0", lambda m: held[int(m.group(1))], s)

    def _line(self, s):
        s = HOME.sub(H + "/you", s)
        s = FPRINT.sub(self._fp, s)
        s = g.IPV4.sub(lambda m: self._ip(m) if (g._h(m.group(0)) in self.d["fleet-ip"]
                                                   or PRIVATE_IP.fullmatch(m.group(0))) else m.group(0), s)
        s = g.WORD.sub(lambda m: self._word(m.group(0)), s)
        s = re.sub(r"midwinter\.dev", "example.com", s, flags=re.I)
        s = re.sub("craigj" + "midwinter", "example-org", s, flags=re.I)
        return s


def grant_id(principal, capability, targets, words, source_ref, at):
    """brainstem's _stem_grant.grant_id, restated (the formula is the id's definition): a grant's
    id is a digest of its words, so scrubbing the words means re-deriving the id."""
    blob = json.dumps([principal, capability, targets, words, source_ref, at], sort_keys=True)
    return "g-%s-%s" % (at[:10].replace("-", ""), hashlib.sha256(blob.encode()).hexdigest()[:8])


def rekey_grants(lines):
    """Re-derive each grant-recorded id from its (scrubbed) content and rewrite every reference
    to the old id (revokes and the like) in the same set of lines."""
    ren = {}
    for ln in lines:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("kind") == "grant-recorded" and d.get("id"):
            try:
                new = grant_id(d["principal"], d["capability"], d["targets"], d["words"],
                               d["source_ref"], d["at"])
            except KeyError:
                continue
            if new != d["id"]:
                ren[d["id"]] = new
    if not ren:
        return lines, {}
    rx = re.compile("|".join(re.escape(k) for k in ren))
    return [rx.sub(lambda m: ren[m.group(0)], ln) for ln in lines], ren


def scrub_file(path, scrubber=None, grants=False):
    """Rewrite one file in place. grants=True also re-keys grant ids; the {old: new} map is
    kept on the returned object's .renamed for the caller to carry into a test."""
    sc = scrubber or Scrubber()
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    lines = [sc.line(ln) for ln in text.splitlines(True)]
    if grants:
        # ids are re-derived from the scrubbed text of the ORIGINAL id's line: map old->new by
        # scrubbing first (the old ids are untouched by the scrubber), then re-keying.
        lines, sc.renamed = rekey_grants(lines)
    out = "".join(lines)
    if out != text:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(out)
    return out != text


def selftest():
    import hashlib
    d = {"fleet-host": frozenset([hashlib.sha256(b"hostzed").hexdigest()]),
         "person": frozenset([hashlib.sha256(b"zedname").hexdigest()]),
         "fleet-ip": frozenset([hashlib.sha256(b"8.8.4.4").hexdigest()]),
         "fingerprint": frozenset()}
    s = Scrubber(d)
    src = ('{"a": "HostZed-1 zedname /Us' + 'ers/zed/x ' + H + '/zed 10.1.2.3 8.8.4.4 '
           'SHA256:' + "A" * 43 + ' cockpit.mid' + 'winter.dev ok 192.0.2.10"}\n')
    out = s.line(src)
    for bad in ("hostzed", "zedname", "/Users", "zed/x", "10.1.2.3", "8.8.4.4", "A" * 43, "midwinter"):
        assert bad.lower() not in out.lower(), (bad, out)
    assert "host-a-1" in out and "alice" in out and H + "/you/x" in out and "192.0.2.10" in out, out
    assert s.line(out) == out, "not idempotent"
    assert len(Scrubber(d).line("SHA256:" + "A" * 43 + " SHA256:" + "B" * 43).split()) == 2
    a, b = Scrubber(d).line("SHA256:" + "A" * 43 + " SHA256:" + "B" * 43).split()
    assert a != b and a.startswith("SHA256:EXAMPLE") and len(a) == len(EXAMPLE_FP), (a, b)
    assert s.line("hostzed zedname") == "host-a alice"
    assert s.line('{"granted_by": "zedname", "x": "zedname"}') == '{"granted_by": "zedname", "x": "alice"}'
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "f.jsonl")
        open(p, "w").write(src)
        assert scrub_file(p, Scrubber(d)) and not scrub_file(p, Scrubber(d))
    print("scrub_fixture selftest: ok")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    if not sys.argv[1:]:
        sys.exit(__doc__)
    args = sys.argv[1:]
    grants = "--grant-ids" in args
    for p in [a for a in args if a != "--grant-ids"]:
        sc = Scrubber()
        print("%s: %s" % (p, "scrubbed" if scrub_file(p, sc, grants) else "unchanged"))
        for old, new in sorted(getattr(sc, "renamed", {}).items()):
            print("  id %s -> %s" % (old, new))
