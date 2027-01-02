"""Keeps library files readable by the account that owns the PC: work folders that inherit their parent's access, and a repair for files that moved out of a private one."""

import ctypes
import os
import secrets

from lib import proc

SE_DACL_PROTECTED = 0x1000
_DACL_INFORMATION = 0x4
_SE_FILE_OBJECT = 1
_ICACLS_TIMEOUT = 60


def make_dir(prefix: str, dir: str) -> str:
    """A new folder with a random name that inherits `dir`'s access.

    Not tempfile.mkdtemp: since Python 3.12 it gives the folder an access list
    for its creator alone on Windows. A file made inside keeps that list when
    it is renamed into the library, which locks out the owner's own account
    when the app runs as a service under another one."""
    while True:
        path = os.path.join(dir, prefix + secrets.token_hex(4))
        try:
            os.mkdir(path)
            return path
        except FileExistsError:
            continue


def _is_protected(path: str) -> bool:
    """True when the file's access list ignores its folder's (a private copy)."""
    advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
    descriptor = ctypes.c_void_p()
    if advapi32.GetNamedSecurityInfoW(path, _SE_FILE_OBJECT, _DACL_INFORMATION, None, None, None, None,
                                      ctypes.byref(descriptor)) != 0:
        return False
    try:
        control, revision = ctypes.c_ushort(), ctypes.c_ulong()
        if not advapi32.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)):
            return False
        return bool(control.value & SE_DACL_PROTECTED)
    finally:
        kernel32.LocalFree(descriptor)


def _reset(path: str) -> bool:
    # icacls /reset hands the file back the inherited list; the service made the file, so it may.
    icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
    done = proc.run_captured([icacls, path, "/reset", "/L"], timeout=_ICACLS_TIMEOUT)
    return done.returncode == 0


def repair_tree(root: str, is_protected=None, reset=None) -> int:
    """Gives every regular file under `root` with a private access list the
    inherited one back. Links are never followed or touched. Returns how many
    files were repaired; Windows only, 0 elsewhere."""
    if os.name != "nt" and is_protected is None:
        return 0
    is_protected, reset = is_protected or _is_protected, reset or _reset
    fixed = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(folder, d))]
        for name in files:
            path = os.path.join(folder, name)
            if os.path.islink(path):
                continue
            try:
                if is_protected(path) and reset(path):
                    fixed += 1
            except OSError:
                continue
    return fixed
