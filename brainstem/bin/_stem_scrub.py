#!/usr/bin/env python3
"""_stem_scrub: scrub a recorded psmux fixture before it goes into a PUBLIC tree.

Review condition C3 on the S7 design (the S7 design review of 2026-11-27):
the psmux fixture is canonical at minds-eye/tests/fixtures/psmux/ in the galaxy-brain
monorepo, which is public. Before a recording is committed there, usernames, user paths
(C:\\Users\\<name>\\..., /home/<name>/, /Users/<name>/), host names and session names are
replaced with STABLE placeholders, and only process names plus the shape of each command
line are kept.

Placeholders are `scrub-user-N`, `scrub-host-N` and `scrub-session-N`: N counts tokens in
the order they were registered (the ones named up front first, in the order given, then
the ones found in user paths, in order of first appearance), so the same token is the same
placeholder in every file of one Scrubber, and the same inputs scrub to the same bytes on
every run. They match brainstem's name grammar ([A-Za-z0-9._-]{1,64}), so a scrubbed
session name still replays through stem-watch-job's fake backend. No placeholder is
derived from the token (a hash of a username is a dictionary away from the username).

This is fixture tooling, not part of the watcher job: stem-watch-job never imports it
(the job imports only _stem_classify). stem-watch-job --selftest loads it by path and
tests it. By hand, on a recording, before commit:

    python3 -I bin/_stem_scrub.py SRC_DIR DST_DIR --user NAME --host NAME --session NAME ...

writes every file of SRC_DIR scrubbed into DST_DIR (which must not exist yet) and exits 1,
writing nothing, if any leak survives (leaks()).
"""
import json
import os
import re
import sys

KINDS = ("user", "host", "session")
PLACEHOLDER_RE = re.compile(r"scrub-(?:user|host|session)-[0-9]{1,6}\Z")
_SEG = r"[^\\/\s\"'<>|:*?]+"
# a user-profile path, with any run of backslashes (a JSON file doubles them)
USER_PATH_RES = (re.compile(r"(?i)([a-z]:(?:\\)+users(?:\\)+)(" + _SEG + r")"),
                 re.compile(r"(/home/)([^/\s\"']+)"),
                 re.compile(r"(/Users/)([^/\s\"']+)"))
# a UNC host (\\host\share): only at the start of a word, never the `\Users` of `C:\Users`
UNC_RE = re.compile(r"(?<![^\s\"'(=])((?:\\){2,4})([A-Za-z0-9][A-Za-z0-9-]{0,62})(?=\\)")
# a token is replaced wherever it is not part of a longer word; `-` and `.` are boundaries, so
# Claude Code's encoded project dirs (-home-<name>-workspace-...) and <host>.local are caught
BOUND = r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])"
# a profile dir that is not a person: never a username
SHARED_PROFILES = ("public", "default", "all users", "default user")


class Scrubber(object):
    def __init__(self, users=(), hosts=(), sessions=()):
        self.map = {}                    # (kind, token lowercased) -> placeholder
        self.n = {k: 0 for k in KINDS}
        for kind, toks in (("user", users), ("host", hosts), ("session", sessions)):
            for t in toks:
                self.add(kind, t)

    def add(self, kind, token):
        if kind not in KINDS or not isinstance(token, str) or not token.strip():
            raise ValueError("kind")
        key = (kind, token.lower())
        if key not in self.map and not PLACEHOLDER_RE.match(token):
            self.n[kind] += 1
            self.map[key] = "scrub-%s-%d" % (kind, self.n[kind])
        return self.map.get(key, token)

    def tokens(self):
        """(kind, token, placeholder), longest token first, so a session named
        `loop-a-2` is never half-replaced by `loop-a`."""
        return sorted(((k, t, p) for (k, t), p in self.map.items()), key=lambda x: (-len(x[1]), x[1]))

    def scrub(self, text):
        def user(m):
            name = m.group(2)
            if name.lower() in SHARED_PROFILES or PLACEHOLDER_RE.match(name):
                return m.group(0)
            return m.group(1) + self.add("user", name)
        for rx in USER_PATH_RES:
            text = rx.sub(user, text)
        text = UNC_RE.sub(lambda m: m.group(1) + (m.group(2) if PLACEHOLDER_RE.match(m.group(2))
                                                  else self.add("host", m.group(2))), text)
        for _kind, tok, ph in self.tokens():
            text = re.sub(BOUND % re.escape(tok), ph, text, flags=re.I)
        return text

    def scrub_obj(self, obj):
        """A parsed JSON value with every string (keys too) scrubbed."""
        if isinstance(obj, str):
            return self.scrub(obj)
        if isinstance(obj, list):
            return [self.scrub_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {self.scrub(k): self.scrub_obj(v) for k, v in obj.items()}
        return obj

    def scrub_text(self, name, raw):
        """One fixture file's text, scrubbed: a .json file value by value (so escaped
        backslashes and keys are handled), anything else as text."""
        if name.endswith(".json"):
            return json.dumps(self.scrub_obj(json.loads(raw)), indent=1, sort_keys=True,
                              ensure_ascii=False) + "\n"
        return self.scrub(raw)

def leaks(text, scrubber=None):
    """Every token in `text` that a scrub should have replaced: a user-profile path whose
    name is not a placeholder, and any token `scrubber` knows. [] is clean."""
    found = []
    for rx in USER_PATH_RES:
        for m in rx.finditer(text):
            name = m.group(2)
            if not PLACEHOLDER_RE.match(name) and name.lower() not in SHARED_PROFILES:
                found.append(m.group(0))
    for m in UNC_RE.finditer(text):
        if not PLACEHOLDER_RE.match(m.group(2)):
            found.append(m.group(0))
    if scrubber is not None:
        for _kind, tok, _ph in scrubber.tokens():
            if re.search(BOUND % re.escape(tok), text, flags=re.I):
                found.append(tok)
    return found


_LS_LINE = re.compile(r"^([A-Za-z0-9._-]{1,64}): \d+ windows?\b", re.M)


def listed_sessions(raw):
    """Session names a recording itself lists: `list-sessions` output, both the default
    `name: N windows ...` lines and a JSON value under a key naming list-sessions (one name
    per line). Review R4: these are registered automatically, so a session the recorder
    forgot to name with --session is still scrubbed."""
    found = list(_LS_LINE.findall(raw))
    try:
        obj = json.loads(raw)
    except ValueError:
        obj = None

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(k, str) and "list-sessions" in k and isinstance(v, str):
                    for line in v.splitlines():
                        name = line.split(":", 1)[0].strip()
                        if re.match(r"[A-Za-z0-9._-]{1,64}\Z", name):
                            found.append(name)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return [n for n in found if not PLACEHOLDER_RE.match(n)]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="_stem_scrub.py", description="scrub a psmux fixture recording")
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--user", action="append", default=[])
    ap.add_argument("--host", action="append", default=[])
    ap.add_argument("--session", action="append", default=[])
    a = ap.parse_args(argv)
    # FAIL CLOSED (a security reviewer's R4): with no host or no session named, the scrub wrote a session
    # name and the host unscrubbed and exited 0. A recording always has both.
    if not a.host or not a.session:
        sys.stderr.write("_stem_scrub: name the recording host (--host) and at least one "
                         "session (--session); refusing to scrub without them\n")
        return 2
    if os.path.exists(a.dst):
        sys.stderr.write("_stem_scrub: %s exists; refusing to overwrite\n" % a.dst)
        return 2
    s = Scrubber(a.user, a.host, a.session)
    names = sorted(n for n in os.listdir(a.src) if os.path.isfile(os.path.join(a.src, n)))
    raws = {}
    for name in names:
        with open(os.path.join(a.src, name), encoding="utf-8", errors="replace", newline="") as f:
            raws[name] = f.read()
    # every session the recording lists is registered BEFORE any file is scrubbed, so the
    # placeholders stay stable whatever order the files are in
    for name in names:
        for ses in listed_sessions(raws[name]):
            s.add("session", ses)
    staged = {}
    for name in names:
        staged[s.scrub(name)] = s.scrub_text(name, raws[name])
    bad = [n for n, out in staged.items() if leaks(out, s) or leaks(n, s)]
    if bad:
        sys.stderr.write("_stem_scrub: a leak survives in %d file(s); nothing written\n" % len(bad))
        return 1
    os.makedirs(a.dst)
    for n, out in staged.items():
        with open(os.path.join(a.dst, n), "w", encoding="utf-8", newline="") as f:
            f.write(out)
    sys.stdout.write("_stem_scrub: %d file(s) scrubbed (%s)\n"
                     % (len(staged), ", ".join("%d %s" % (s.n[k], k) for k in KINDS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
