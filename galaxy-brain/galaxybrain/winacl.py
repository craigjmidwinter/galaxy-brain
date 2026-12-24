"""Who owns a file and who may write it, on Windows, read from its ACL (stdlib ctypes, no child process).

On Windows `os.stat` reports 0o666 for every writable file and `st_uid` 0, so a POSIX test like
"owned by this euid, no group or world write bit" refuses every file there (the real Windows suite run
at gb 9493f1b: the `loopback-trusted` opt-in could never be honoured). The Windows twin reads the
file's owner and its discretionary ACL by SID:

  * the owner is this user, SYSTEM (S-1-5-18) or Administrators (S-1-5-32-544, the owner of a file an
    elevated administrator created);
  * no ALLOW entry that applies to the file itself grants a write-class right to any SID other than
    those three, CREATOR OWNER (S-1-3-0) or OWNER RIGHTS (S-1-3-4);
  * a NULL DACL (everyone has full access) is writable by everyone.

Stricter than "no Everyone/Users write" on purpose: the one caller widens authorization (the loopback
opt-in), so a file some other named account can write does not count either. An ACL that cannot be read
refuses. ctypes, not PowerShell, because the opt-in is read per request. Metadata only: never content.

    decide(me, owner, aces)    the pure rule: None, "wrong-owner" or "group-or-world-writable"
    read(path)                 (me, owner, aces) from the live ACL; raises OSError when unreadable
    owner_only_problem(path)   decide(read(path)), or "unreadable"
    describe(path)             the evidence for a refusal, masked (for a failing test's message)
"""
from __future__ import annotations


SYSTEM, ADMINISTRATORS = "S-1-5-18", "S-1-5-32-544"
TRUSTED_OWNERS = (SYSTEM, ADMINISTRATORS)
#: SIDs whose write access does not widen anything: they are the owner or the machine's own.
TRUSTED_WRITERS = (SYSTEM, ADMINISTRATORS, "S-1-3-0", "S-1-3-4")
#: FILE_WRITE_DATA, FILE_APPEND_DATA, FILE_WRITE_EA, FILE_WRITE_ATTRIBUTES, DELETE, WRITE_DAC,
#: WRITE_OWNER, GENERIC_ALL, GENERIC_WRITE.
WRITE_MASK = (0x2 | 0x4 | 0x10 | 0x100 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000)
ACCESS_ALLOWED_ACE_TYPE, ACCESS_ALLOWED_CALLBACK_ACE_TYPE = 0x0, 0x9
#: ACCESS_ALLOWED_OBJECT_ACE_TYPE, ACCESS_ALLOWED_CALLBACK_OBJECT_ACE_TYPE: an ALLOW whose mask this module
#: does not parse (the object GUIDs come before the SID). Not used on files; if one applies, it refuses.
ALLOWED_OBJECT_ACE_TYPES = (0x5, 0xB)
INHERIT_ONLY_ACE = 0x8


def decide(me, owner, aces):
    """The rule, pure. `aces` is a list of (ace_type, ace_flags, sid, mask), or None for a NULL DACL."""
    if not me or not owner:
        return "unreadable"
    if owner != me and owner not in TRUSTED_OWNERS:
        return "wrong-owner"
    if aces is None:
        return "group-or-world-writable"
    for ace_type, flags, sid, mask in aces:
        if flags & INHERIT_ONLY_ACE:
            continue                       # applies to children, not to this file
        if ace_type in ALLOWED_OBJECT_ACE_TYPES:
            return "unreadable"            # an ALLOW this rule cannot judge: fail closed
        if ace_type not in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_ALLOWED_CALLBACK_ACE_TYPE):
            continue                       # deny entries only narrow access
        if mask & WRITE_MASK and sid != me and sid not in TRUSTED_WRITERS:
            return "group-or-world-writable"
    return None


def read(path):
    """(this user's SID, the owner's SID, the ALLOW/DENY entries or None for a NULL DACL). Windows only;
    raises OSError when anything cannot be read."""
    import ctypes
    from ctypes import wintypes as W
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi.GetNamedSecurityInfoW.restype = W.DWORD
    advapi.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, ctypes.c_int, W.DWORD,
                                             ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                             ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                             ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi.GetAce.argtypes = [ctypes.c_void_p, W.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE)]
    advapi.GetTokenInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD,
                                           ctypes.POINTER(W.DWORD)]
    k32.GetCurrentProcess.restype = W.HANDLE
    k32.LocalFree.restype = ctypes.c_void_p
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = W.BOOL
    k32.CloseHandle.argtypes = [W.HANDLE]

    def sid_text(psid):
        s = ctypes.c_wchar_p()
        if not advapi.ConvertSidToStringSidW(psid, ctypes.byref(s)):
            raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW")
        try:
            return s.value
        finally:
            k32.LocalFree(s)

    # this user: the process token's TokenUser (1)
    tok = W.HANDLE()
    if not advapi.OpenProcessToken(k32.GetCurrentProcess(), 0x8, ctypes.byref(tok)):   # TOKEN_QUERY
        raise OSError(ctypes.get_last_error(), "OpenProcessToken")
    try:
        need = W.DWORD()
        advapi.GetTokenInformation(tok, 1, None, 0, ctypes.byref(need))
        buf = ctypes.create_string_buffer(need.value or 256)
        if not advapi.GetTokenInformation(tok, 1, buf, len(buf), ctypes.byref(need)):
            raise OSError(ctypes.get_last_error(), "GetTokenInformation")
        me = sid_text(ctypes.c_void_p.from_buffer(buf).value)   # TOKEN_USER.User.Sid comes first
    finally:
        k32.CloseHandle(tok)

    owner, dacl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    # SE_FILE_OBJECT (1); OWNER_SECURITY_INFORMATION (1) | DACL_SECURITY_INFORMATION (4)
    rc = advapi.GetNamedSecurityInfoW(str(path), 1, 0x1 | 0x4, ctypes.byref(owner), None,
                                      ctypes.byref(dacl), None, ctypes.byref(sd))
    if rc != 0:
        raise OSError(rc, "GetNamedSecurityInfoW")
    try:
        if not owner.value:
            raise OSError(0, "no owner")
        own = sid_text(owner)
        if not dacl.value:
            return me, own, None                      # a NULL DACL: everyone, everything
        count = ctypes.c_ushort.from_address(dacl.value + 4).value     # ACL.AceCount
        aces = []
        for i in range(count):
            pace = ctypes.c_void_p()
            if not advapi.GetAce(dacl, i, ctypes.byref(pace)):
                raise OSError(ctypes.get_last_error(), "GetAce")
            base = pace.value
            ace_type = ctypes.c_ubyte.from_address(base).value
            flags = ctypes.c_ubyte.from_address(base + 1).value
            if ace_type in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_ALLOWED_CALLBACK_ACE_TYPE, 0x1, 0xA):
                mask = ctypes.c_uint32.from_address(base + 4).value     # header (4) then Mask
                aces.append((ace_type, flags, sid_text(ctypes.c_void_p(base + 8)), mask))
            else:
                aces.append((ace_type, flags, "", 0))  # object ACEs: decide() refuses an ALLOW one
        return me, own, aces
    finally:
        k32.LocalFree(sd)


def owner_only_problem(path, reader=None):
    """None when `path` passes `decide`; else "wrong-owner", "group-or-world-writable" or "unreadable"
    (any failure to read refuses). `reader` is a test seam returning read()'s triple."""
    try:
        me, owner, aces = (reader or read)(path)
    except (OSError, ValueError, AttributeError, ImportError):
        return "unreadable"
    return decide(me, owner, aces)


def describe(path, reader=None):
    """What `read` saw, for a test's failure message on real Windows: the owner and every entry as
    (type, flags, sid, hex mask), or the error. This user's SID prints as <me> and any other account
    (S-1-5-21-...) as <account>; well-known SIDs (SYSTEM, Administrators, Everyone, ...) as they are."""
    try:
        me, owner, aces = (reader or read)(path)
    except Exception as exc:                 # noqa: BLE001 - this is the diagnosis
        return "read failed: %s: %s" % (type(exc).__name__, exc)

    def m(sid):
        if sid == me:
            return "<me>"
        return "<account>" if str(sid).startswith("S-1-5-21-") else sid
    if aces is None:
        return "owner=%s dacl=NULL" % m(owner)
    return "owner=%s aces=%s decide=%r" % (
        m(owner), [(t, f, m(sid), "0x%x" % mask) for t, f, sid, mask in aces], decide(me, owner, aces))
