"""Keeps library files readable by the account that owns the PC: work folders that inherit their parent's access, and a repair for files that moved out of a private one."""

import ctypes
import os
import re
import secrets
import stat

from lib import proc

_REPARSE_POINT = 0x400
_CREATOR_TRUSTEES = frozenset({"CO", "CG", "S-1-3-0", "S-1-3-1"})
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


def _dacl_text(path: str):
    """The file's access list as SDDL text, or None when it can't be read."""
    windll = getattr(ctypes, "windll")  # absent off Windows; the type checker runs on Linux
    advapi32, kernel32 = windll.advapi32, windll.kernel32
    # Without these a 64-bit pointer can be cut to 32 bits on the way in.
    advapi32.GetNamedSecurityInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_ulong] + [ctypes.c_void_p] * 5
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    if advapi32.GetNamedSecurityInfoW(path, _SE_FILE_OBJECT, _DACL_INFORMATION, None, None, None, None,
                                      ctypes.byref(descriptor)) != 0:
        return None
    try:
        text = ctypes.c_wchar_p()
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, 1, _DACL_INFORMATION, ctypes.byref(text), None):
            return None
        try:
            return text.value
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.LocalFree(descriptor)


def _trustees(sddl: str, inheritable_only: bool = False) -> set:
    """The accounts named in an SDDL access list; with `inheritable_only`,
    only those whose entry passes down to files (the OI flag)."""
    found = set()
    for entry in re.findall(r"\(([^()]*)\)", sddl or ""):
        parts = entry.split(";")
        if len(parts) < 6:
            continue
        flags = [parts[1][i:i + 2] for i in range(0, len(parts[1]), 2)]
        # Creator-owner entries become the owner's own on a file, so a file never shows them.
        if (inheritable_only and "OI" not in flags) or parts[5] in _CREATOR_TRUSTEES:
            continue
        found.add(parts[5])
    return found


# One folder's passed-down accounts, read once for all its entries; repair_tree clears it per folder
# (after any reset of that folder, which top-down order has already made).
_FOLDER_CACHE: dict = {}


def needs_reset(path: str, parent: str) -> bool:
    """True when the file's access list is cut off from its folder's, or
    lacks an account the folder passes down. A file renamed out of a private
    work folder has the second kind: its entries are marked inherited but
    came from that folder, and it carries no protected flag."""
    mine = _dacl_text(path)
    if parent not in _FOLDER_CACHE:
        folder = _dacl_text(parent)
        _FOLDER_CACHE[parent] = None if folder is None else _trustees(folder, inheritable_only=True)
    passed_down = _FOLDER_CACHE[parent]
    if mine is None or passed_down is None:
        return False
    return mine.startswith("D:P") or bool(passed_down - _trustees(mine))


def _is_link(path: str) -> bool:
    """A symlink or a junction; neither is followed or changed."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _reset(path: str) -> bool:
    # icacls /reset hands the file back the inherited list; the service made the file, so it may.
    icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
    done = proc.run_captured([icacls, path, "/reset", "/L"], timeout=_ICACLS_TIMEOUT)
    return done.returncode == 0


def repair_tree(root: str, needs=None, reset=None) -> int:
    """Gives every file and folder under `root` whose access list is cut off
    from its folder's the inherited one back, top down so a folder is fixed
    before what it holds is compared. Links, junctions and files with a
    second name are never followed or touched (a reset would change the other
    name too). Returns how many were repaired; Windows only, 0 elsewhere."""
    if os.name != "nt" and needs is None:
        return 0
    needs, reset = needs or needs_reset, reset or _reset
    fixed = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        _FOLDER_CACHE.clear()
        dirs[:] = [d for d in dirs if not _is_link(os.path.join(folder, d))]
        for name in dirs + files:
            path = os.path.join(folder, name)
            try:
                if _is_link(path) or (name in files and os.lstat(path).st_nlink > 1):
                    continue
                if needs(path, folder) and reset(path):
                    fixed += 1
            except OSError:
                continue
    return fixed
