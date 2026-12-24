"""A cross-process lock on a file, for work two Baihe processes must not do at once
(a model download that installs into one shared folder), and an open that tells when
another program is still writing the file."""
import contextlib
import os
import time

POLL_SECONDS = 0.2

_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 1
_OPEN_EXISTING = 3


def _try_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass  # closing the descriptor releases it either way


class LockTimeout(TimeoutError):
    """Raised only while waiting for the lock, so a caller can tell it apart from a
    TimeoutError raised by the work done while holding it."""


@contextlib.contextmanager
def hold(path: str, poll: float = POLL_SECONDS, timeout: float | None = None):
    """Holds an exclusive lock on `path` (created if missing), waiting for whoever has
    it. The operating system drops the lock when the holder's process dies, so a crash
    never leaves a stale one. Separate open() calls conflict even inside one process,
    so threads are covered too. With `timeout`, LockTimeout (a TimeoutError) after that many seconds
    without the lock."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
    try:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not _try_lock(fd):
            if deadline is not None and time.monotonic() >= deadline:
                raise LockTimeout(path)
            time.sleep(poll)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def open_without_writers(path: str):
    """`path` open for reading, with new writers kept out until it is closed. On Windows this raises
    PermissionError while another program has the file open for writing; a plain open() succeeds there
    whenever that program lets others read. Other systems have no such lock, so there it is a plain
    open()."""
    if os.name != "nt":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    def opener(name, flags):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        handle = kernel32.CreateFileW(name, _GENERIC_READ, _FILE_SHARE_READ, None, _OPEN_EXISTING, 0, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        return msvcrt.open_osfhandle(handle, flags)

    return open(path, "rb", opener=opener)
