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


def lock_file(fd, *, exclusive):
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK if exclusive else msvcrt.LK_NBRLCK, 1)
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
        yield fd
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
