"""One portable advisory file lock for brainstem: flock on POSIX, msvcrt.locking on Windows.

R18 (Windows run at gb a4c0683) died at `import fcntl`: _stem_secret, _stem_ops, _stem_pin, stem-grant
and stem-import import it at the top, so on Windows secrets, ops, pin, grant and import could not even
load. This is the one place that knows the difference. Every lock site calls it and imports nothing
platform-specific; `tools/flock_lint.py` fails the build on a bare `import fcntl` anywhere else in bin/.

    lock_ex(f)                       blocks until this process holds the lock
    lock_ex(f, block=False)          raises BlockingIOError at once when another holder has it
    lock_ex(f, timeout=2.0)          blocks at most 2 s, then BlockingIOError
    lock_sh(f)                       a shared lock where the OS has one (POSIX); on Windows an exclusive
                                     one (msvcrt has no shared mode: a strict superset, never weaker)
    unlock(f)                        releases; closing the file releases it too, on both

`f` is an open file object or a raw fd. Lock a DEDICATED lock file (`<thing>.lock`), never a file whose
bytes anyone reads or writes: on Windows the lock is a MANDATORY 1-byte range at offset 0, so another
process that reads that byte is refused, where on POSIX flock is advisory and refuses nobody.

The Windows branch seeks to 0 before it locks and before it unlocks (msvcrt locks from the current
position and must unlock the same range) and puts the position back afterwards, so a file opened for
append is not disturbed. A blocking lock there is a retry loop on LK_NBLCK, because LK_LOCK itself
gives up after about ten seconds where flock waits for as long as it takes.

stdlib only.
"""
import os
import time

try:
    import fcntl
except ImportError:                    # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:                    # POSIX
    msvcrt = None

POLL_S = 0.02
_warned = False


def _no_lock():
    """Neither fcntl nor msvcrt: say so ONCE per process on stderr, never silently pretend a lock was taken.
    The callers go on (as galaxybrain.bus degrades too), but the operator is told the lock is not
    cross-process here."""
    global _warned
    if not _warned:
        _warned = True
        import sys
        sys.stderr.write("stem: no file locking on this platform (neither fcntl nor msvcrt is available); "
                         "stem locks are NOT cross-process here, so two stem processes may race\n")


def _fd(f):
    return f.fileno() if hasattr(f, "fileno") else int(f)


def _acquire_posix(fd, op, block, timeout):
    flag = op | (0 if block and timeout is None else fcntl.LOCK_NB)
    if timeout is None:
        try:
            fcntl.flock(fd, flag)
        except BlockingIOError:
            raise
        except OSError as e:           # flock(LOCK_NB) says EWOULDBLOCK; keep one exception type
            raise BlockingIOError(e.errno, e.strerror)
        return
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, op | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise BlockingIOError("lock not acquired in %.1fs" % timeout)
            time.sleep(POLL_S)


def _acquire_nt(fd, block, timeout):
    deadline = None if timeout is None else time.monotonic() + timeout
    here = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if not block or (deadline is not None and time.monotonic() >= deadline):
                    raise BlockingIOError("the lock is held by another process")
                time.sleep(POLL_S)
    finally:
        os.lseek(fd, here, os.SEEK_SET)


def lock_ex(f, block=True, timeout=None):
    fd = _fd(f)
    if fcntl is not None:
        _acquire_posix(fd, fcntl.LOCK_EX, block, timeout)
    elif msvcrt is not None:
        _acquire_nt(fd, block, timeout)
    else:
        _no_lock()                     # an exotic platform: warn once, as galaxybrain.bus degrades too


def lock_sh(f, block=True, timeout=None):
    fd = _fd(f)
    if fcntl is not None:
        _acquire_posix(fd, fcntl.LOCK_SH, block, timeout)
    elif msvcrt is not None:
        _acquire_nt(fd, block, timeout)
    else:
        _no_lock()


def unlock(f):
    fd = _fd(f)
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif msvcrt is not None:
        here = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass                   # unlocking a range we do not hold is not an error to a caller
        finally:
            os.lseek(fd, here, os.SEEK_SET)
