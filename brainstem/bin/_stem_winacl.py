"""Windows ACLs for brainstem's private files: the owner, SYSTEM and Administrators, nothing else.

On Windows, os.chmod can only toggle the read-only bit, so a 0600 file is not private there:
it keeps whatever ACL it inherits. stemd's narrow tokens had only POSIX bits (finding 7, the
real Windows run R18 at gb f1811ca). This module is PORTED from galaxybrain.proc
.restrict_windows_acl (gb 0fd80f8, Windows tier 0 row 6, the R6 real-Windows PASS). It is
copied, not imported: brainstem does not import galaxybrain.proc (docs/BOUNDARIES.md). Keep
the two scripts in step; the order is the fix:

  grant the three trusted SIDs FIRST (inheritable on a directory), then strip inheritance, then
  remove every untrusted ACE; an orphaned SID falls back to /reset + grant; the PARENT is
  protected first; and EVERY path ends verified (exit 5 if anything untrusted remains).

PowerShell gets the path and ACL metadata only, never file contents. It is called by full path
(a bare name is searched for in the app dir and the cwd first). stdlib only.

    restrict(path)       True when the path (and its parent) now grant only the trusted SIDs
    owner_only_problem(path)  None, or why a trust file is not owner-only (the Windows twin of
                         "owned by this user, no group or other write bit": no write-class
                         right for anyone but me / SYSTEM / Administrators)
    strict_owner_only_problem(path)  None, or why a file is not STRICTLY owner-only (no right of
                         any kind for anyone but me / SYSTEM / Administrators): files brainstem
                         creates (private_ok) and secrets (private_problem)
"""
import os
import subprocess

#: Everyone, BUILTIN\Users, Authenticated Users. SIDs, not names: the names are localised.
BROAD_SIDS = ("S-1-1-0", "S-1-5-32-545", "S-1-5-11")
TIMEOUT_S = 20


def powershell():
    import ntpath
    return ntpath.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32",
                       "WindowsPowerShell", "v1.0", "powershell.exe")


def restrict(path, runner=None):
    """Replace inheritance on `path` (and its parent first) with an explicit owner / SYSTEM /
    Administrators ACL, verified. Returns True only when the script exits 0. `runner` is a
    test seam."""
    quoted = str(path).replace("'", "''")
    script = (
        "$ErrorActionPreference='Stop'; $p='%s'; "
        "$me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "$trusted=@($me,'S-1-5-18','S-1-5-32-544'); "
        "function Get-Untrusted($t) { $a=Get-Acl -LiteralPath $t; @($a.Access | ForEach-Object { "
        "$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } | "
        "Where-Object { $trusted -notcontains $_ }) }; "
        # the three trusted SIDs FIRST (inheritable on a directory, so its children inherit only them),
        # then the inheritance strip: the DACL is never empty (the docstring)
        "function Grant-Trusted($t) { $f=''; if(Test-Path -LiteralPath $t -PathType Container){$f='(OI)(CI)'}; "
        "& icacls.exe $t '/grant:r' ('*'+$me+':'+$f+'(F)') ('*S-1-5-18:'+$f+'(F)') "
        "('*S-1-5-32-544:'+$f+'(F)') | Out-Null; if($LASTEXITCODE -ne 0){exit 6}; "
        "& icacls.exe $t '/inheritance:r' | Out-Null; if($LASTEXITCODE -ne 0){exit 4} }; "
        # one routine for the parent and the path: grant first, owner check, remove the untrusted, an
        # orphaned SID falls back to /reset + grant, and EVERY path ends verified (C1)
        "function Protect-Path($t) { Grant-Trusted $t; "
        "$acl=Get-Acl -LiteralPath $t; "
        "$owner=(New-Object Security.Principal.NTAccount($acl.Owner)).Translate("
        "[Security.Principal.SecurityIdentifier]).Value; if($trusted -notcontains $owner){exit 2}; "
        "$stuck=$false; foreach($sid in (Get-Untrusted $t)){ "
        "& icacls.exe $t '/remove' ('*'+$sid) | Out-Null; if($LASTEXITCODE -ne 0){$stuck=$true} }; "
        "if($stuck){ & icacls.exe $t '/reset' | Out-Null; if($LASTEXITCODE -ne 0){exit 5}; Grant-Trusted $t }; "
        "if((Get-Untrusted $t).Count -ne 0){exit 5} }; "
        # the parent FIRST (C2), so a /reset on the path can only ever inherit trusted ACEs
        "$parent=Split-Path -Parent $p; if($parent){ Protect-Path $parent }; "
        "Protect-Path $p" % quoted)
    argv = [powershell(), "-NoProfile", "-NonInteractive", "-Command", script]
    run = runner or subprocess.run
    try:
        result = run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, timeout=TIMEOUT_S)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


#: FileSystemRights that let a principal change a file or who may: WriteData, AppendData,
#: WriteExtendedAttributes, WriteAttributes, Delete, ChangePermissions, TakeOwnership, and the
#: GENERIC_ALL / GENERIC_WRITE bits an ACE can carry unmapped (a reviewer, on d8d5c2b).
WRITE_MASK = (0x2 | 0x4 | 0x10 | 0x100 | 0x10000 | 0x40000 | 0x80000
              | 0x10000000 | 0x40000000)
#: Owners a trust file may have besides this user: SYSTEM and Administrators.
TRUSTED_OWNERS = ("S-1-5-18", "S-1-5-32-544")


#: The one ACL read: who I am, the owner, and every ALLOW entry (SID and FileSystemRights), by SID, never names.
#: Deny entries are not printed: a Deny only takes rights away, so it never makes a file less private.
#: ErrorActionPreference Stop: a failed Get-Acl or Translate exits non-zero (unreadable, a refusal) rather
#: than silently dropping the entry it could not resolve.
_ACL_SCRIPT = ("$ErrorActionPreference = 'Stop'; $p = $env:STEM_ACL_PATH; $a = Get-Acl -LiteralPath $p; "
               "$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
               "'ME ' + $me; "
               "'OWNER ' + (New-Object Security.Principal.NTAccount($a.Owner)).Translate("
               "[Security.Principal.SecurityIdentifier]).Value; "
               "foreach ($r in $a.Access) { if ($r.AccessControlType -eq 'Allow') { "
               "'ACE ' + $r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value "
               "+ ' ' + [int64]$r.FileSystemRights } }")


def _parse_ace(bits):
    """(sid, rights) from an 'ACE <sid> <rights>' line's fields; rights None when unparseable."""
    try:
        return bits[1], int(bits[2])
    except ValueError:
        return bits[1], None


def _read_acl(path, runner=None):
    """(me, owner, [(sid, rights)]) for `path`'s ALLOW entries, or a reason string when the ACL
    cannot be read ("the ACL is unreadable (...)"): a check never passes on an error."""
    run = runner or subprocess.run
    try:
        r = run([powershell(), "-NoProfile", "-NonInteractive", "-Command", _ACL_SCRIPT],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=TIMEOUT_S, env=dict(os.environ, STEM_ACL_PATH=str(path)))
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as e:
        return "the ACL is unreadable (%s)" % type(e).__name__
    if r.returncode != 0:
        return "the ACL is unreadable (rc %d)" % r.returncode
    me, owner, aces = None, None, []
    for line in r.stdout.splitlines():
        bits = line.split()
        if len(bits) == 2 and bits[0] == "ME":
            me = bits[1]
        elif len(bits) == 2 and bits[0] == "OWNER":
            owner = bits[1]
        elif len(bits) == 3 and bits[0] == "ACE":
            aces.append(_parse_ace(bits))
    if not me or not owner:
        return "the ACL is unreadable (no owner)"
    return me, owner, aces


def _foreign(me, aces, write_only):
    """The SIDs other than this user, SYSTEM and Administrators that hold an ALLOW entry (any right,
    or only a write-class one when `write_only`; rights that cannot be parsed count as write).
    Unknown and orphaned SIDs are foreign like any other."""
    out = set()
    for sid, rights in aces:
        if sid == me or sid in TRUSTED_OWNERS:
            continue
        if write_only and rights is not None and not rights & WRITE_MASK:
            continue
        out.add(sid)
    return sorted(out)


def _writer_verdict(me, owner, aces):
    """owner_only_problem's verdict from a parsed ACL (shared with the batched owner_only_problems)."""
    if owner != me and owner not in TRUSTED_OWNERS:
        return "owned by another user"
    writers = _foreign(me, aces, write_only=True)
    if any(sid in BROAD_SIDS for sid in writers):
        return "group or other can write it"
    if writers:
        return "another principal can write it"
    return None


def owner_only_problem(path, runner=None):
    """None when `path` is owned by this user (or SYSTEM/Administrators) and NO principal but this
    user, SYSTEM and Administrators holds a write-class right (WRITE_MASK) on it; else the reason,
    in the POSIX readers' own words: "owned by another user", "group or other can write it" (Everyone,
    Users or Authenticated Users can), or "another principal can write it" (any other account, local
    group, or unknown/orphaned SID can). READ grants to others are accepted: this is the Windows twin
    of "owned by this user, no group or other WRITE bit", for operator-owned, non-secret trust files
    (the real Windows run R18 at gb 60dac51; widened past the broad SIDs by the security steward's
    ruling, 2026-12-01). An ACL that cannot be read is a refusal. Metadata only; never the content."""
    got = _read_acl(path, runner=runner)
    if isinstance(got, str):
        return got
    return _writer_verdict(*got)


def strict_owner_only_problem(path, runner=None):
    """None when `path` is owned by this user (or SYSTEM/Administrators) AND every Allow entry on it names only this
    user, SYSTEM or Administrators, at any right (read included); else the reason. Stricter than owner_only_problem,
    which accepts other principals' reads: a file that inherits its folder's ACL can let a local group or an unresolved
    SID in (a Windows re-measure, 2026-12-01: a spill file with a local group's read entry and an unresolved SID's
    Modify). For a file this program made owner-only with restrict(), and for secrets. Metadata only, by SID."""
    got = _read_acl(path, runner=runner)
    if isinstance(got, str):
        return got
    me, owner, aces = got
    if owner != me and owner not in TRUSTED_OWNERS:
        return "owned by another user"
    foreign = _foreign(me, aces, write_only=False)
    if foreign:
        return "%d other principal(s) hold rights on it" % len(foreign)
    return None


def owner_only_problems(paths, runner=None):
    """{path: None or reason} for many paths in ONE PowerShell call (owner_only_problem's test,
    batched: the ops broker walks a whole code tree). A path whose ACL cannot be read gets
    "the ACL is unreadable"; a failed call marks every path so. Never the files' content."""
    paths = [str(p) for p in paths]
    if not paths:
        return {}
    script = ("$ErrorActionPreference = 'Stop'; "
              "$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; 'ME ' + $me; "
              "foreach ($p in ($env:STEM_ACL_PATHS -split \"`n\")) { if (-not $p) { continue }; "
              "'PATH ' + $p; try { $a = Get-Acl -LiteralPath $p; "
              "'OWNER ' + (New-Object Security.Principal.NTAccount($a.Owner)).Translate("
              "[Security.Principal.SecurityIdentifier]).Value; "
              "foreach ($r in $a.Access) { if ($r.AccessControlType -eq 'Allow') { "
              "'ACE ' + $r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value "
              "+ ' ' + [int64]$r.FileSystemRights } } } catch { 'ERR' } }")
    run = runner or subprocess.run
    bad = dict((p, "the ACL is unreadable") for p in paths)
    try:
        r = run([powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=TIMEOUT_S + len(paths), env=dict(os.environ, STEM_ACL_PATHS="\n".join(paths)))
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return bad
    if r.returncode != 0:
        return bad
    me, cur, seen = None, None, {}
    for line in r.stdout.splitlines():
        if line.startswith("ME "):
            me = line[3:].strip()
        elif line.startswith("PATH "):
            cur = line[5:].rstrip("\r")
            seen[cur] = {"owner": None, "aces": [], "err": False}
        elif cur is not None and line.strip() == "ERR":
            seen[cur]["err"] = True
        elif cur is not None and line.startswith("OWNER "):
            seen[cur]["owner"] = line[6:].strip()
        elif cur is not None and line.startswith("ACE "):
            bits = line.split()
            if len(bits) == 3:
                seen[cur]["aces"].append(_parse_ace(bits))
    out = {}
    for p in paths:
        rec = seen.get(p)
        if not me or rec is None or rec["err"] or not rec["owner"]:
            out[p] = "the ACL is unreadable"
        else:
            out[p] = _writer_verdict(me, rec["owner"], rec["aces"])
    return out


def fixture_owner_only(path, nt=None, runner=None):
    """SELFTESTS ONLY: make a fixture file what an operator's own file is on Windows, owner-only
    (restrict), so the test reaches the check it is about. A temp dir's ACL can carry an
    unresolved SID's Modify, which every reader rightly refuses before any later check runs (the
    real-Windows re-measure 8). AssertionError when restrict fails; a no-op off nt. Returns
    `path`. `nt` and `runner` are test seams."""
    nt = (os.name == "nt") if nt is None else nt
    if nt:
        assert restrict(path, runner=runner), "could not make the fixture %s owner-only" % path
    return path


def uid():
    """This process's uid, or None where there is none (Windows). The one place brainstem reads
    it (finding 9: a bare os.getuid() raises AttributeError on Windows); tools/posix_id_lint.py
    holds everything else to it."""
    return os.getuid() if hasattr(os, "getuid") else None


def real_home():
    """The home directory from the password database where there is one (a test harness's $HOME
    cannot move it), else expanduser("~") (Windows: USERPROFILE)."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError, AttributeError):
        return os.path.expanduser("~")


def private_ok(path, mode, nt=None, lstat=False, runner=None):
    """The selftests' "this file or directory brainstem CREATED is private" check, ONE helper for stemd and stem-send. POSIX: the exact mode bits (`mode`, 0o600 or
    0o700). WINDOWS, where st_mode reports 0o666 and means nothing: STRICT owner-only (strict_owner_only_problem): owned by this user, SYSTEM or Administrators, and
    no ALLOW entry for any other principal at any right; an ACL that cannot be read is NOT private. Not a reader check for operator-owned files (trust_problem,
    private_problem judge those). `nt` and `runner` are test seams."""
    nt = (os.name == "nt") if nt is None else nt
    if not nt:
        st = os.lstat(path) if lstat else os.stat(path)
        return st.st_mode & 0o777 == mode
    return strict_owner_only_problem(path, runner=runner) is None


def private_problem(st, path, nt=None, runner=None):
    """None when a PRIVATE file (a token, a credential, a private directory) is this user's and
    nobody else may even read it; else "not owned by this user", "group or other can access it",
    or "another principal holds rights on it". POSIX: st_uid, and no group/other bit at all
    (0o077). WINDOWS: STRICT owner-only (strict_owner_only_problem's rule): the owner is me /
    SYSTEM / Administrators and NO allow entry of any kind for any other principal (Everyone, Users,
    Authenticated Users -> "group or other can access it"; any other account, group or unknown SID
    -> "another principal holds rights on it"), read by SID; an unreadable ACL refuses. `nt` and
    `runner` are test seams."""
    nt = (os.name == "nt") if nt is None else nt
    if not nt:
        if st.st_uid != uid():
            return "not owned by this user"
        if st.st_mode & 0o077:
            return "group or other can access it"
        return None
    got = _read_acl(path, runner=runner)
    if isinstance(got, str):
        return got
    me, owner, aces = got
    if owner != me and owner not in TRUSTED_OWNERS:
        return "not owned by this user"
    foreign = _foreign(me, aces, write_only=False)
    if any(sid in BROAD_SIDS for sid in foreign):
        return "group or other can access it"
    if foreign:
        return "another principal holds rights on it"
    return None


def trust_problem(st, path, nt=None, runner=None):
    """The ONE owner-only test for brainstem's trust files (operator.json, answer-keys.json,
    lease-relays, infra-members): None, or "group or other can write it" / "owned by another
    user" (and on Windows "another principal can write it", owner_only_problem). POSIX: the mode and uid of the open file's fstat `st`. Windows: the file's owner and
    ACL (owner_only_problem), where mode bits mean nothing. `nt` and `runner` are test seams."""
    nt = (os.name == "nt") if nt is None else nt
    if nt:
        return owner_only_problem(path, runner=runner)
    if st.st_mode & 0o022:
        return "group or other can write it"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return "owned by another user"
    return None


def selftest():
    """Through the seams (no PowerShell needed): the argv, the script's order, the verdicts."""
    seen = []

    class R(object):
        def __init__(self, rc, out=""):
            self.returncode, self.stdout = rc, out
    assert restrict("C:\\x\\o'k", runner=lambda argv, **k: seen.append(argv) or R(0)) is True
    # strict owner-only: ANY other principal at ANY right is refused (the re-measure's local group read + unresolved SID)
    _me = "S-1-5-21-1-2-3-1001"
    _ok = "ME %s\nOWNER %s\nACE %s 2032127\nACE S-1-5-18 2032127\nACE S-1-5-32-544 2032127\n" % (_me, _me, _me)
    assert strict_owner_only_problem("x", runner=lambda *a, **k: R(0, _ok)) is None
    _bad = _ok + "ACE S-1-5-21-1-2-3-1003 1179817\nACE S-1-5-21-9-9-9-4242 1245631\n"
    assert strict_owner_only_problem("x", runner=lambda *a, **k: R(0, _bad)) == "2 other principal(s) hold rights on it"
    assert owner_only_problem("x", runner=lambda *a, **k: R(0, _bad)) == "another principal can write it", \
        "the reader check refuses the orphan's Modify (and would accept the local group's read alone)"
    assert strict_owner_only_problem("x", runner=lambda *a, **k: R(1, "")).startswith("the ACL is unreadable")
    argv = seen[0]
    assert argv[0].lower().endswith("\\system32\\windowspowershell\\v1.0\\powershell.exe"), argv
    s = argv[-1]
    assert "$p='C:\\x\\o''k'" in s, "the path is one PowerShell literal"
    assert s.index("'/grant:r'") < s.index("'/inheritance:r'"), "grant BEFORE the strip"
    assert s.index("Protect-Path $parent") < s.rindex("Protect-Path $p"), "the parent first"
    assert "'/reset'" in s and "{exit 5}" in s, "the orphan fallback, and the final verify"
    assert restrict("x", runner=lambda *a, **k: R(5)) is False

    def boom(*a, **k):
        raise OSError("no powershell")
    assert restrict("x", runner=boom) is False
    # private_ok on nt is STRICT owner-only (the ME/OWNER/ACE format): trusted-only passes; a broad grant, or ANY
    # other principal (a local group's read, an unresolved SID), fails
    assert private_ok("x", 0o600, nt=True, runner=lambda *a, **k: R(0, _ok)) is True
    for planted in ("S-1-1-0", "S-1-5-32-545", "S-1-5-11"):
        _o = _ok + "ACE %s 1179817\n" % planted
        assert private_ok("x", 0o600, nt=True, runner=lambda *a, _o=_o, **k: R(0, _o)) is False, planted
    assert private_ok("x", 0o600, nt=True, runner=lambda *a, **k: R(0, _ok + "ACE S-1-5-21-1-2-3-1003 1179817\n")) is False, \
        "an extra non-broad principal is not private"
    # the security steward's three named cases (owner-only ruling, 2026-12-01)
    _case_a = _ok + "ACE S-1-5-32-545 1179817\n"          # (a) BUILTIN\Users holds Read
    _case_b = _ok + "ACE S-1-5-21-9-9-9-4242 1245631\n"   # (b) an orphan SID (account deleted) holds Modify
    _case_c = _ok                                          # (c) owner + SYSTEM + Administrators only
    assert private_ok("x", 0o600, nt=True, runner=lambda *a, **k: R(0, _case_a)) is False, "(a) Users read -> fail"
    assert private_ok("x", 0o600, nt=True, runner=lambda *a, **k: R(0, _case_b)) is False, "(b) orphan SID -> fail"
    assert private_ok("x", 0o600, nt=True, runner=lambda *a, **k: R(0, _case_c)) is True, "(c) owner+SYSTEM+Admins -> pass"
    # Deny ACEs: the script emits Allow entries only (Deny is filtered in PowerShell), so the seam cannot carry one;
    # what it CAN show is that the script filters on Allow and that a failed Translate (an unresolvable identity) is
    # a failure, not a skipped ACE
    _strict_script = []
    strict_owner_only_problem("x", runner=lambda argv, **k: _strict_script.append(argv[-1]) or R(0, _ok))
    assert "AccessControlType -eq 'Allow'" in _strict_script[0] and "$ErrorActionPreference = 'Stop'" in _strict_script[0]
    assert private_ok("x", 0o600, nt=True, runner=lambda *a, **k: R(1)) is False, "an unreadable ACL is not private"
    assert private_ok("x", 0o600, nt=True, runner=boom) is False
    import tempfile
    if os.name != "nt":                 # the POSIX branch reads a REAL file's mode bits; Windows reports 0o666
        with tempfile.TemporaryDirectory() as _d:
            _f = os.path.join(_d, "f")
            open(_f, "w").close()
            os.chmod(_f, 0o600)
            assert private_ok(_f, 0o600, nt=False) is True and private_ok(_f, 0o700, nt=False) is False
            os.chmod(_f, 0o644)
            assert private_ok(_f, 0o600, nt=False) is False
    me = "S-1-5-21-1-2-3-1001"

    def acl(owner, *aces):
        out = "ME %s\nOWNER %s\n" % (me, owner) + "".join("ACE %s %d\n" % a for a in aces)
        return lambda *a, **k: R(0, out)
    assert owner_only_problem("x", runner=acl(me, (me, 2032127), ("S-1-5-18", 2032127))) is None
    assert owner_only_problem("x", runner=acl("S-1-5-32-544", (me, 2032127))) is None
    assert owner_only_problem("x", runner=acl(me, ("S-1-5-32-545", 1179817))) is None, "Users may READ"
    assert owner_only_problem("x", runner=acl(me, ("S-1-5-32-545", 1245631))) == "group or other can write it"
    assert owner_only_problem("x", runner=acl(me, ("S-1-1-0", 0x4))) == "group or other can write it"
    for generic in (0x10000000, 0x40000000):            # GENERIC_ALL, GENERIC_WRITE, unmapped
        assert owner_only_problem("x", runner=acl(me, ("S-1-5-11", generic))) == \
            "group or other can write it", hex(generic)
    assert owner_only_problem("x", runner=acl(me, ("S-1-5-32-545", 0x80000000))) is None, \
        "GENERIC_READ alone is a read"
    assert owner_only_problem("x", runner=acl("S-1-5-21-9-9-9-500", (me, 2032127))) == "owned by another user"
    # the READER trust check (owner-only ruling, 2026-12-01): no write-class right for ANY principal but the owner,
    # SYSTEM and Administrators; other principals' READS stay accepted on these non-secret files (send-hosts here)
    _trusted3 = ((me, 2032127), ("S-1-5-18", 2032127), ("S-1-5-32-544", 2032127))
    _other = "S-1-5-21-1-2-3-1003"
    assert owner_only_problem("send-hosts", runner=acl(me, *(_trusted3 + ((_other, 1245631),)))) == \
        "another principal can write it", "(1) another account's Modify -> refused"
    assert owner_only_problem("send-hosts", runner=acl(me, *(_trusted3 + (("S-1-5-21-9-9-9-4242", 0x2),)))) == \
        "another principal can write it", "(2) an orphan SID's write -> refused"
    assert owner_only_problem("send-hosts", runner=acl(me, *(_trusted3 + ((_other, 1179817),)))) is None, \
        "(3) another account's read only -> accepted"
    assert owner_only_problem("send-hosts", runner=acl(me, *_trusted3)) is None, "(4) owner+SYSTEM+Admins -> accepted"
    assert owner_only_problem("x", runner=acl(me, *(_trusted3 + (("S-1-5-21-1-2-3-513", 1179817),)))) is None, \
        "a trust file that inherited a local group's READ is accepted (a read, not a write)"
    for wbit in (0x40000, 0x80000, 0x10000, 0x4):        # WriteDAC, WriteOwner, Delete, AppendData
        assert owner_only_problem("x", runner=acl(me, (_other, wbit))) == "another principal can write it", hex(wbit)
    assert owner_only_problem("x", runner=lambda *a, **k: R(1)).startswith("the ACL is unreadable")
    assert owner_only_problem("x", runner=boom).startswith("the ACL is unreadable")
    assert owner_only_problem("x", runner=lambda *a, **k: R(0, "ACE S-1-1-0 1\n")).startswith(
        "the ACL is unreadable"), "no owner line: refused"

    class St(object):
        def __init__(self, mode, uid):
            self.st_mode, self.st_uid = mode, uid
    uid = os.getuid() if hasattr(os, "getuid") else 0
    assert trust_problem(St(0o100600, uid), "x", nt=False) is None
    assert trust_problem(St(0o100620, uid), "x", nt=False) == "group or other can write it"
    assert trust_problem(St(0o100666, uid), "x", nt=True,
                         runner=acl(me, (me, 2032127))) is None, "on nt the mode is not read"
    assert trust_problem(St(0o100600, uid), "x", nt=True,
                         runner=acl(me, ("S-1-1-0", 0x2))) == "group or other can write it"
    batch_out = ("ME %s\nPATH a\nOWNER %s\nACE %s 2032127\nPATH b\nOWNER %s\nACE S-1-5-32-545 2\n"
                 "PATH c\nERR\nPATH d\nOWNER S-1-5-21-9-9-9-500\n"
                 "PATH f\nOWNER %s\nACE S-1-5-21-9-9-9-4242 2\nPATH g\nOWNER %s\nACE S-1-5-21-9-9-9-4242 1179817\n"
                 % (me, me, me, me, me, me))
    got = owner_only_problems(["a", "b", "c", "d", "e", "f", "g"], runner=lambda *a, **k: R(0, batch_out))
    assert got == {"a": None, "b": "group or other can write it", "c": "the ACL is unreadable",
                   "d": "owned by another user", "e": "the ACL is unreadable",
                   "f": "another principal can write it", "g": None}, got
    assert owner_only_problems(["a"], runner=boom) == {"a": "the ACL is unreadable"}
    assert owner_only_problems([]) == {}
    uid_ = globals()["uid"]()
    assert private_problem(St(0o100600, uid_), "x", nt=False) is None
    assert private_problem(St(0o100640, uid_), "x", nt=False) == "group or other can access it"
    assert private_problem(St(0o100600, (uid_ or 0) + 1), "x", nt=False) == "not owned by this user"

    # private_problem (secrets) on nt is STRICT: any other principal at any right refuses
    assert private_problem(St(0o100666, 0), "x", nt=True, runner=acl(me, (me, 2032127), ("S-1-5-18", 2032127))) is None
    assert private_problem(St(0o100666, 0), "x", nt=True, runner=acl(me, (me, 2032127), ("S-1-5-32-545", 1179817))) == \
        "group or other can access it", "Users may not even READ a private file"
    assert private_problem(St(0o100666, 0), "x", nt=True, runner=acl(me, (me, 2032127), (_other, 1179817))) == \
        "another principal holds rights on it", "nor may any other account"
    assert private_problem(St(0o100666, 0), "x", nt=True, runner=acl(me, ("S-1-5-21-9-9-9-4242", 0x1))) == \
        "another principal holds rights on it", "nor an orphaned SID"
    assert private_problem(St(0o100666, 0), "x", nt=True,
                           runner=acl("S-1-5-21-9-9-9-500", (me, 1))) == "not owned by this user"
    assert private_problem(St(0o100666, 0), "x", nt=True, runner=boom).startswith("the ACL is unreadable")
    assert fixture_owner_only("f", nt=False, runner=boom) == "f", "off nt: untouched"
    _fx = []
    assert fixture_owner_only("C:\\t\\f", nt=True, runner=lambda argv, **k: _fx.append(argv) or R(0)) == "C:\\t\\f"
    assert len(_fx) == 1 and "$p='C:\\t\\f'" in _fx[0][-1], "on nt: restrict() on that path"
    try:
        fixture_owner_only("f", nt=True, runner=lambda *a, **k: R(5))
        raise RuntimeError("a failed restrict passed")
    except AssertionError:
        pass
    assert isinstance(real_home(), str) and real_home()
    return 35
