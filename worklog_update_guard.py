"""Coordinate software replacement with active business writes."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat


# Keep the old lock path and inode so already running runtimes share the gate.
LOCK = "update-delivery-write-guard.lock"
INSTALL_LOCK = "update-transaction.lock"
BUSY = "workLog is being installed or repaired. Only reads are available."


def directory(home=None):
    return (Path.home() if home is None else Path(home)).resolve() / ".local/share/worklog"


if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import errno
    import msvcrt

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE)]

    LOCKFILE_FAIL_IMMEDIATELY = 1
    LOCKFILE_EXCLUSIVE_LOCK = 2
    ERROR_LOCK_VIOLATION = 33
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(OVERLAPPED))
    kernel32.LockFileEx.restype = wintypes.BOOL
    kernel32.UnlockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.DWORD, ctypes.POINTER(OVERLAPPED))
    kernel32.UnlockFileEx.restype = wintypes.BOOL


def lock_file(fd, *, exclusive):
    if os.name == "nt":
        # Both nonblocking CRT modes are exclusive. Keep the same first byte
        # so older runtimes still exclude updates during the transition.
        flags = LOCKFILE_FAIL_IMMEDIATELY | (LOCKFILE_EXCLUSIVE_LOCK if exclusive else 0)
        if not kernel32.LockFileEx(msvcrt.get_osfhandle(fd), flags, 0, 1, 0, ctypes.byref(OVERLAPPED())):
            error = ctypes.get_last_error()
            if error == ERROR_LOCK_VIOLATION:
                raise BlockingIOError(errno.EAGAIN, ctypes.FormatError(error))
            raise ctypes.WinError(error)
    else:
        import fcntl
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)


@contextmanager
def file_gate(root, name, *, exclusive, create=True):
    # The supplied home itself can have an operating system alias (such as
    # /var on macOS). The lock's path below that home must remain canonical.
    if root.resolve() != directory(root.parents[2]):
        raise OSError(f"workLog lock directory must not use symbolic links: {root}")
    if create:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | (os.O_CREAT | os.O_RDWR if create else os.O_RDONLY)
    fd = os.open(root / name, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"workLog lock must be a regular file: {root / name}")
        lock_file(fd, exclusive=exclusive)
        try:
            yield fd
        finally:
            if os.name == "nt":
                # Closing this private handle also releases the lock. A failed
                # unlock must not mask a business error or an already committed write.
                kernel32.UnlockFileEx(msvcrt.get_osfhandle(fd), 0, 1, 0, ctypes.byref(OVERLAPPED()))
    finally:
        os.close(fd)


def blocked(root):
    """Query the live gate without creating files or reading legacy receipts."""
    try:
        with file_gate(root, LOCK, exclusive=False, create=False):
            return False
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError):
        return True


def require_business_writes_enabled(home=None):
    from worklog_store import WorklogError

    if blocked(directory(home)):
        raise WorklogError("update_verification_pending", BUSY)


@contextmanager
def business_write(home=None):
    """Hold a short shared lock from a write gate through its commit."""
    from worklog_store import WorklogError

    with ExitStack() as stack:
        try:
            stack.enter_context(file_gate(directory(home), LOCK, exclusive=False))
        except OSError as error:
            raise WorklogError("update_verification_pending", BUSY) from error
        yield


@contextmanager
def change_gate(root):
    """Hold the exclusive business gate during software replacement."""
    with file_gate(root, LOCK, exclusive=True) as fd:
        yield fd


@contextmanager
def installation(home=None):
    """Serialize complete installs, including post-replacement registration."""
    with file_gate(directory(home), INSTALL_LOCK, exclusive=True) as fd:
        yield fd
