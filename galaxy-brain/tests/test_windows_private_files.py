"""Every file galaxybrain/ makes 0600 on POSIX has a Windows story: an ACL, or a stated reason it needs none.

On Windows a mode means nothing (`os.stat` reads 0o666, `chmod` only toggles read-only), so a 0600 file is private
there only through its ACL. Twice a 0600 file turned out to have no Windows ACL at all: the session buffer and the
session record (gb c4fd510, 50beae4; katra/tasks/2026-11-29-windows-0600-files-scan.md). This test keeps the next
one from slipping in: for each `0o600` in galaxybrain/, the function it sits in must call a Windows ACL helper, or
the (file, function) is listed below with the reason it needs none. A listed entry whose 0o600 is gone fails too,
so the list cannot outlive the code it excuses.
"""
from __future__ import annotations

import ast
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "galaxybrain")
#: calling any of these in the same function is the Windows ACL (proc.restrict_windows_acl, transport's wrappers,
#: the job log's helper)
HELPERS = ("restrict_windows_acl", "_harden", "_write_private", "_make_log_private")
#: (file relative to galaxybrain/, function) -> why no ACL is needed there
NEEDS_NO_ACL = {
    ("actions_runners.py", "_write_secret_env"): "Linux only: the one-job runner's env file on /run (tmpfs), read by "
                                                  "systemd at unit start and removed; no Windows path reaches it",
    ("actions_runners.py", "check_pat_file"): "compares the PAT file's mode, creates nothing; its Windows branch "
                                               "reads the ACL (windows_acl_problem on Get-Acl's SDDL)",
    ("actions_runners.py", "_write_state"): "the poller's state (job ids, times, repo names): no secret; 0600 is "
                                           "hygiene, and it lives in the poller account's own directory",
    ("actions_runners.py", "_register_slot"): "Linux runner hosts only: the slot map (repos, accounts, uids), "
                                               "no secret, under the runner root's root-only state directory",
    ("actions_runners.py", "remove_plan"): "Linux runner hosts only: the same slot map, rewritten without the "
                                            "removed slot",
    ("eyedevices.py", "_lock"): "the eye device store's O_EXCL lock file: created empty and closed at once, no "
                                 "content; the store files it guards carry their own ACL",
    ("actions_runners.py", "__enter__"): "helper_lock's lock file under the runner root's root-only state directory: "
                                          "no content, Linux runner hosts only",
    ("actions_runners.py", "write_uid_census"): "Linux runner hosts only: uid and gid numbers, under the runner "
                                                 "root's root-only state directory",
    ("actions_runners.py", "write_scan_cache"): "Linux runner hosts only: the scan's paths and a count, under the "
                                                 "runner root's root-only state directory",
    ("bus.py", "bus_lock"): "a lock file: no content",
    ("remotesig.py", "_locked"): "the exec-seen lock file: no content",
    ("bus.py", "_mint_generation"): "the bus generation id: not secret",
    ("bus.py", "append"): "the bus: inherits the state dir's ACL (a private Windows profile, or ~/.fabric that "
                          "gb identity protects); an ACL call per event would be a PowerShell per append",
    ("tui/busindex.py", "save"): "the bus's folds, beside the bus: as private as the bus it summarises",
    ("creds.py", "<module>"): "REQUIRED_MODE, a constant: no file",
    ("preflight.py", "check_token"): "compares a mode, creates nothing; its Windows branch reads the ACL",
    ("sessions.py", "__enter__"): "a lock that returns before creating anything where fcntl is absent (Windows)",
    ("submit.py", "_flock"): "a conductor lock file: no content",
    ("transport.py", "legacy_lock"): "a lock file: no content",
    ("runner.py", "note_remote_send"): "the remote-send-fleet-off marker: an empty file whose presence is the signal, no content",
    ("remotesig.py", "_trim"): "the intake's decided request ids: random ids, no text and no secret",
    ("remotesig.py", "claim"): "the same file, appended",
    ("cloud/join.py", "lock"): "the join lock file: no content",
    ("keyledger.py", "_writer_lock"): "the key ledger's lock file: no content",
    ("secretstore.py", "<module>"): "_FILE_MODE, a constant: values are written by _write_private, which ACLs "
                                     "them; the other use, the receipts log, holds names, sizes and short hashes",
    ("transport.py", "write_legacy_marker"): "the legacy marker (how and when the switch was set): not secret",
    ("lanepolicy.py", "_read_private"): "reads, never writes: the operator's lane-policy.json is refused unless already "
                                        "0600 and owned (on Windows checked with winacl.owner_only_problem)",
}


def sites(source, rel):
    """[(rel, function, line, has_acl)] for every 0o600 literal in `source`."""
    tree = ast.parse(source)
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    out = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Constant) and type(n.value) is int and n.value == 0o600):
            continue
        enclosing = [f for f in funcs if f.lineno <= n.lineno <= (getattr(f, "end_lineno", None) or f.lineno)]
        fn = min(enclosing, key=lambda f: (getattr(f, "end_lineno", f.lineno) - f.lineno)) if enclosing else None
        body = ast.get_source_segment(source, fn) if fn is not None else ""
        out.append((rel, fn.name if fn is not None else "<module>", n.lineno,
                    any(h in (body or "") for h in HELPERS)))
    return out


def all_sites():
    out = []
    for d, _, files in os.walk(PKG):
        for f in sorted(files):
            if f.endswith(".py"):
                path = os.path.join(d, f)
                with open(path, encoding="utf-8") as h:
                    src = h.read()
                if "0o600" in src:
                    out += sites(src, os.path.relpath(path, PKG).replace(os.sep, "/"))
    return out


class EveryPrivateFileHasAWindowsStoryTest(unittest.TestCase):

    def test_every_0600_is_acled_on_windows_or_says_why_not(self):
        bad = ["galaxybrain/%s:%d in %s()" % (rel, line, fn) for rel, fn, line, acl in all_sites()
               if not acl and (rel, fn) not in NEEDS_NO_ACL]
        self.assertEqual([], bad, "0600 on POSIX with no Windows ACL and no stated reason (add the ACL, e.g. "
                                  "proc.restrict_windows_acl, or a reason to NEEDS_NO_ACL):\n  " + "\n  ".join(bad))

    def test_no_reason_outlives_its_0600(self):
        live = set((rel, fn) for rel, fn, _line, _acl in all_sites())
        stale = sorted(k for k in NEEDS_NO_ACL if k not in live)
        self.assertEqual([], stale, "NEEDS_NO_ACL entries whose 0o600 is gone: remove them")

    def test_a_planted_bare_0600_writer_is_caught_and_an_acled_one_is_not(self):
        bare = "import os\ndef save_secret(p):\n    fd = os.open(p, os.O_CREAT | os.O_WRONLY, 0o600)\n"
        acled = ("import os\nfrom . import proc\ndef save_secret(p):\n"
                 "    fd = os.open(p, os.O_CREAT | os.O_WRONLY, 0o600)\n"
                 "    if os.name == 'nt' and not proc.restrict_windows_acl(p):\n        raise OSError(p)\n")
        self.assertEqual([("x.py", "save_secret", 3, False)], sites(bare, "x.py"))
        self.assertEqual([("x.py", "save_secret", 4, True)], sites(acled, "x.py"))


if __name__ == "__main__":
    unittest.main()
