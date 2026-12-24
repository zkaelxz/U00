"""Who may change which folder: makes the per-user install folder admin-owned (users read and
run, nothing more) so the LocalSystem updater never writes into a folder an unelevated process
could swap under it, and resets the private folders (logs, Caddy's certificates) to SYSTEM,
administrators and their one service.

Standard library only: this runs elevated from the admin folder.
"""

import contextlib
import ctypes
import functools
import os
import re
import stat
import struct
import threading
import time
from pathlib import Path

from installer.service_control import (ADMINISTRATORS_SID, COMMAND_TIMEOUT, DATA_GRANT_TIMEOUT,
                                       SYSTEM_SID, _icacls, service_sid)
from installer.service_layout import (APP_SERVICE, FILE_ATTRIBUTE_REPARSE_POINT, Layout,
                                      ServiceError, _norm)

OWNER_SIDS = frozenset({ADMINISTRATORS_SID, SYSTEM_SID})


# The folder's whole DACL in one piece: no entry of the user's survives, the
# owner's implicit right to rewrite permissions is cut to reading (OW), and
# nothing is inherited from the parent. FRFX is read and run.
def root_sddl(app_sid: str) -> str:
    return (f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX;;;BU)"
            f"(A;OICI;FRFX;;;{app_sid})(A;OICI;RC;;;OW)")


def set_root_security(root, app_sid: str) -> None:
    """Replaces the root's DACL atomically (protected, so inheritance is off).
    Not done with icacls, whose /grant:r replaces only the accounts it names
    and so leaves a user entry already on the folder in place. The owner is
    changed afterwards, by icacls, which enables the privilege that needs."""
    if os.name != "nt":
        raise ServiceError("Locking the install folder works only on Windows.")
    advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
    descriptor, dacl = ctypes.c_void_p(), ctypes.c_void_p()
    present, defaulted = ctypes.c_int(), ctypes.c_int()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            root_sddl(app_sid), 1, ctypes.byref(descriptor), None):
        raise ServiceError("Locking the install folder: the permissions text was refused.")
    try:
        if not advapi32.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present),
                                                  ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ServiceError("Locking the install folder: the permissions can't be read.")
        # SE_FILE_OBJECT, DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION
        code = advapi32.SetNamedSecurityInfoW(str(root), 1, 0x4 | 0x80000000, None, None, dacl, None)
        if code != 0:
            raise ServiceError(f"Locking the install folder: Windows refused the permissions "
                               f"(error {code}).")
    finally:
        kernel32.LocalFree(descriptor)


def lock_commands(layout: Layout) -> list:
    """(command, timeout) pairs run after set_root_security: the owner of every
    file changes (an owner can always rewrite permissions), then the
    children's own entries go. The reset names `root\\*`, never the root,
    which would turn inheritance back on."""
    root = layout.root
    return [
        (_icacls(root, "/setowner", f"*{ADMINISTRATORS_SID}", "/T"), DATA_GRANT_TIMEOUT),
        (_icacls(os.path.join(str(root), "*"), "/reset", "/T"), DATA_GRANT_TIMEOUT),
    ]


_RIGHT_BITS = {"FA": 0x1f01ff, "FR": 0x120089, "FW": 0x120116, "FX": 0x1200a0, "GA": 0x10000000,
               "GR": 0x80000000, "GW": 0x40000000, "GX": 0x20000000, "RC": 0x20000, "SD": 0x10000,
               "WD": 0x40000, "WO": 0x80000, "RP": 0x10, "WP": 0x20, "CC": 0x1, "DC": 0x2,
               "LC": 0x4, "SW": 0x8, "LO": 0x80, "DT": 0x40, "CR": 0x100}
_READ_RUN_BITS = 0x1200a9 | 0x80000000 | 0x20000000
_ALLOW_TYPES = {"A", "OA", "XA", "ZA"}
# A deny entry only takes rights away.
_DENY_TYPES = {"D", "OD", "XD"}


def security_sddl(path):
    """The owner and DACL of `path` as SDDL text, or None when unreadable."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes
        advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
        descriptor = ctypes.c_void_p()
        # SE_FILE_OBJECT; OWNER | DACL
        if advapi32.GetNamedSecurityInfoW(str(path), 1, 0x1 | 0x4, None, None, None, None,
                                          ctypes.byref(descriptor)) != 0:
            return None
        try:
            text, size = wintypes.LPWSTR(), wintypes.ULONG()
            if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    descriptor, 1, 0x1 | 0x4, ctypes.byref(text), ctypes.byref(size)):
                return None
            try:
                return text.value
            finally:
                kernel32.LocalFree(text)
        finally:
            kernel32.LocalFree(descriptor)
    except Exception:
        return None


def write_access_problem(sddl, trusted, protected=False):
    """None when no account outside `trusted` can do more than read and run
    (or, with `protected`, when the DACL also ignores its parent); else why.
    The owner is checked apart: this reads the DACL, because an ACE already on
    the folder (a user, Everyone, Authenticated Users) survives an icacls grant."""
    if not sddl:
        return "its permissions can't be read"
    dacl = sddl.partition("D:")[2].partition("S:")[0]
    # A NULL DACL (no entries at all) grants everyone full control.
    if "NO_ACCESS_CONTROL" in dacl or "(" not in dacl:
        return "it has no permission list, which lets everyone write"
    if dacl.count("(") != dacl.count(")"):
        return "its permission list can't be read"
    if protected and "P" not in dacl.partition("(")[0]:
        return "it still inherits permissions from its parent folder"
    for ace in re.findall(r"\(([^)]*)\)", dacl):
        fields = ace.split(";")
        if len(fields) < 6:
            return "an entry can't be read"
        if fields[0] in _DENY_TYPES or fields[5] in trusted:
            continue
        if fields[0] not in _ALLOW_TYPES:
            return "an entry has a type that can't be checked"
        rights = fields[2]
        if rights.lower().startswith("0x"):
            try:
                bits = int(rights, 16)
            except ValueError:
                return "an entry's rights can't be read"
        else:
            bits, pairs = 0, [rights[i:i + 2] for i in range(0, len(rights), 2)]
            if any(p not in _RIGHT_BITS for p in pairs):
                return "an entry's rights can't be read"
            for pair in pairs:
                bits |= _RIGHT_BITS[pair]
        if bits & ~_READ_RUN_BITS:
            return f"{fields[5]} can write, change permissions or delete"
    return None


def trusted_trustees(layout: Layout):
    return frozenset({"SY", "BA", SYSTEM_SID, ADMINISTRATORS_SID, service_sid(APP_SERVICE)})


def tree_problem(root, owner=None, sddl=None, trusted=frozenset({"SY", "BA"})):
    """None when everything under `root` (the root too) is owned by
    administrators or SYSTEM, grants no one else more than read and run, and
    contains no link or hard-linked file; else the first offender. A folder
    that can't be listed counts too. Run after the lock commands, so a file the
    user kept, or a junction planted while they ran, fails the install."""
    owner = owner_sid if owner is None else owner
    sddl = security_sddl if sddl is None else sddl
    errors = []
    for folder, dirs, files in os.walk(root, onerror=errors.append):
        for name in [""] + dirs + files:
            path = os.path.join(folder, name) if name else folder
            try:
                info = os.lstat(path)
            except OSError:
                return f"{path} can't be read."
            if getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                return f"{path} is a link, which the locked install folder can't contain."
            if name in files and info.st_nlink > 1:
                return f"{path} has more than one hard link."
            if owner(path) not in OWNER_SIDS:
                return f"{path} is still owned by a user after locking the install folder."
            problem = write_access_problem(sddl(path), trusted, protected=path == str(root))
            if problem:
                return f"{path}: {problem} after locking the install folder."
    if errors:
        return f"{errors[0].filename} can't be listed."
    return None


def ancestors(path):
    """`path` and every folder above it, outermost first."""
    chain = [Path(path)] + list(Path(path).parents)
    return list(reversed(chain))


def _open_held(path):
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.restype = ctypes.c_void_p
    # GENERIC_READ; FILE_SHARE_READ | FILE_SHARE_WRITE (no delete, so it can't
    # be renamed, removed or re-pointed); OPEN_EXISTING;
    # FILE_FLAG_BACKUP_SEMANTICS (a directory) | FILE_FLAG_OPEN_REPARSE_POINT
    handle = kernel32.CreateFileW(str(path), 0x80000000, 3, None, 3, 0x02000000 | 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ServiceError(f"{path} can't be held open, so the install folder can't be trusted "
                           "during an update.")
    return handle


def _close_held(handle):
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


@contextlib.contextmanager
def hold_directory(path, is_windows=None, open_held=None, close_held=None):
    """Keeps `path` and every folder above it open without delete sharing
    while the updater works. The updater's later steps are by path, and the
    folders above the install folder (the default sits under the user's
    profile) belong to the user, who could otherwise swap one for a junction
    after the checks, or rename the locked folder away and plant a look-alike.
    Held outermost first, then checked for links: with all of them held the
    path can't resolve anywhere else. Does nothing off Windows."""
    if (os.name == "nt") if is_windows is None else is_windows:
        open_held, close_held = open_held or _open_held, close_held or _close_held
    else:
        yield
        return
    held = []
    try:
        for folder in ancestors(path):
            held.append(open_held(folder))
        for folder in ancestors(path):
            if getattr(os.lstat(folder), "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                raise ServiceError(f"{folder} is a link, so the install folder can't be trusted "
                                   "during an update.")
        yield
    finally:
        for handle in reversed(held):
            close_held(handle)


def unlock_commands(layout: Layout) -> list:
    """Back to the permissions the folder's parent gives, which is what Setup
    (running as the user) needs to replace files."""
    return [(_icacls(layout.root, "/reset", "/T"), DATA_GRANT_TIMEOUT)]


def marker_text(layout: Layout) -> str:
    return _norm(layout.root)


def write_marker(layout: Layout) -> None:
    layout.lock_marker.write_text(marker_text(layout), encoding="utf-8")


def remove_marker(layout: Layout) -> None:
    try:
        layout.lock_marker.unlink()
    except FileNotFoundError:
        pass


def owner_sid(path):
    """The owner of `path` as a SID string, or None when it can't be read
    (anything but Windows included), so a check on it fails closed."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes
        advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
        owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        # SE_FILE_OBJECT = 1, OWNER_SECURITY_INFORMATION = 1
        if advapi32.GetNamedSecurityInfoW(str(path), 1, 1, ctypes.byref(owner), None, None, None,
                                          ctypes.byref(descriptor)) != 0:
            return None
        try:
            text = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(owner, ctypes.byref(text)):
                return None
            try:
                return text.value
            finally:
                kernel32.LocalFree(text)
        finally:
            kernel32.LocalFree(descriptor)
    except Exception:
        return None


def locked_problem(layout: Layout, owner=owner_sid, sddl=None):
    """None when Setup's lock is in place, else why it is not. The marker
    says the lock finished (it is removed before Setup unlocks), the owner
    check says nobody has taken the folder back since."""
    try:
        marked = layout.lock_marker.read_text(encoding="utf-8") == marker_text(layout)
    except (OSError, UnicodeDecodeError):
        marked = False
    if not marked:
        return ("The install folder isn't locked to administrators yet. Run the full installer "
                "once to lock it.")
    for path in (layout.root, Path(layout.root) / "app", Path(layout.root) / "manifest.json"):
        if os.path.lexists(path) and owner(path) not in OWNER_SIDS:
            return (f"{path} is not owned by administrators, so it can't be trusted. "
                    "Run the full installer to lock the install folder again.")
    read = security_sddl if sddl is None else sddl
    trusted = trusted_trustees(layout)
    for path in (layout.root, Path(layout.root) / "app", Path(layout.root) / "manifest.json"):
        if os.path.lexists(path):
            problem = write_access_problem(read(path), trusted, protected=path == layout.root)
            if problem:
                return (f"{path}: {problem}, so the install folder can't be trusted. "
                        "Run the full installer to lock it again.")
    return None


# Read, write and delete: what icacls calls M. SDDL has no letters for it.
_CHANGE = "0x1301bf"
# How many folders inside each other a private folder may have. Caddy's certificates need five.
_DEEPEST = 100


def private_sddl(sid, is_folder: bool, inside: bool) -> str:
    """The owner and whole DACL of a private folder, or (`inside`) of
    something in it, as Windows writes them: SYSTEM and administrators
    everything, the service `sid` (None: no service) read, write and delete,
    nobody else anything. What is inside gets the folder's entries marked as
    inherited, as Windows passes them down."""
    flags = ("OICI" if is_folder else "") + ("ID" if inside else "")
    entries = [("FA", "SY"), ("FA", "BA"), *([(_CHANGE, sid)] if sid else [])]
    return (f"O:BAD:{'' if inside else 'P'}AI"
            + "".join(f"(A;{flags};{rights};;;{who})" for rights, who in entries))


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                ("Buffer", ctypes.c_void_p)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ulong), ("RootDirectory", ctypes.c_void_p),
                ("ObjectName", ctypes.POINTER(_UnicodeString)), ("Attributes", ctypes.c_ulong),
                ("SecurityDescriptor", ctypes.c_void_p),
                ("SecurityQualityOfService", ctypes.c_void_p)]


@functools.lru_cache(maxsize=None)
def _windows():
    """kernel32, advapi32 and ntdll."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentThread.restype = kernel32.OpenThread.restype = ctypes.c_void_p
    return kernel32, ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("ntdll")


@contextlib.contextmanager
def _never_stuck():
    """Once COMMAND_TIMEOUT is over, ends whatever this thread waits for.
    Windows holds a change back until every program that asked to be told
    first has answered, and one that was taken over need not."""
    kernel32 = _windows()[0]
    # THREAD_TERMINATE, which CancelSynchronousIo wants
    thread = ctypes.c_void_p(kernel32.OpenThread(0x1, False, kernel32.GetCurrentThreadId()))
    done = threading.Event()

    def watch():
        wait = COMMAND_TIMEOUT
        while not done.wait(wait):
            kernel32.CancelSynchronousIo(thread)
            wait = 1            # then the next thing it waits for
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()
        kernel32.CloseHandle(thread)


@contextlib.contextmanager
def open_admin_folder(path):
    """The folder at `path`, held open. Until it is closed this thread may
    open any file: an administrator has that right but must ask for it, as
    icacls does for itself, or entries that shut administrators out would keep
    a folder from being reset. The thread and not the process, whose rights
    every program the helper starts would get too."""
    if os.name != "nt":
        raise ServiceError("Folder permissions can be reset only on Windows.")
    kernel32, advapi32, _ = _windows()
    with _never_stuck():
        try:
            advapi32.ImpersonateSelf(2)         # SecurityImpersonation
            token = ctypes.c_void_p()
            # TOKEN_QUERY | TOKEN_ADJUST_PRIVILEGES
            if advapi32.OpenThreadToken(ctypes.c_void_p(kernel32.GetCurrentThread()), 0x8 | 0x20,
                                        True, ctypes.byref(token)):
                for name in ("SeBackupPrivilege", "SeRestorePrivilege"):
                    # TOKEN_PRIVILEGES holding one: the count, its LUID (two), SE_PRIVILEGE_ENABLED
                    wanted = (ctypes.c_ulong * 4)(1, 0, 0, 2)
                    if advapi32.LookupPrivilegeValueW(None, name, ctypes.byref(wanted, 4)):
                        advapi32.AdjustTokenPrivileges(token, False, wanted, 0, None, None)
                kernel32.CloseHandle(token)
            with HeldObject(os.path.abspath(path)) as folder:
                yield folder
        finally:
            advapi32.RevertToSelf()


class HeldObject:
    """One file or folder held open, to set its permissions or (`delete`) to
    delete it: the thing itself, never what a link there points to. What is in
    a folder is opened from the open folder, by name alone, so there is no
    path on the way that somebody could lead elsewhere meanwhile."""

    def __init__(self, name: str, folder=None, delete: bool = False):
        self.path = os.path.join(folder.path, name) if folder else name
        # DELETE, or READ_CONTROL | WRITE_DAC | WRITE_OWNER
        self._handle = self._open(name if folder else "\\??\\" + name, folder,
                                  0x10000 if delete else 0xe0000)
        info = (ctypes.c_ulong * 13)()          # the size and shape of BY_HANDLE_FILE_INFORMATION
        if not _windows()[0].GetFileInformationByHandle(self._handle, info):
            error = self._error(ctypes.get_last_error())
            self.__exit__()
            raise error
        self.attributes, self.links = info[0], info[10]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        _windows()[0].CloseHandle(self._handle)

    def _error(self, code: int) -> OSError:
        # ERROR_OPERATION_ABORTED is _never_stuck's doing.
        why = ("Another program has it open and holds Windows up." if code == 995
               else ctypes.FormatError(code).strip())
        return OSError(0, why, self.path, code)

    def _open(self, name: str, folder, access: int):
        """A handle to `name` in the open `folder`; '' is that folder again."""
        ntdll = _windows()[2]
        raw = name.encode("utf-16-le", "surrogatepass")
        text = ctypes.create_string_buffer(raw)
        whole = _UnicodeString(len(raw), len(raw), ctypes.addressof(text))
        asked = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), folder and folder._handle,
                                  ctypes.pointer(whole))
        handle, result = ctypes.c_void_p(), (ctypes.c_size_t * 2)()
        # FILE_READ_ATTRIBUTES | SYNCHRONIZE; shared with everyone; FILE_OPEN_REPARSE_POINT |
        # FILE_OPEN_FOR_BACKUP_INTENT (the right open_admin_folder asks for) |
        # FILE_COMPLETE_IF_OPLOCKED | FILE_SYNCHRONOUS_IO_NONALERT
        status = ntdll.NtOpenFile(ctypes.byref(handle), access | 0x80 | 0x100000, ctypes.byref(asked),
                                  result, 7, 0x200000 | 0x4000 | 0x100 | 0x20)
        if status < 0:
            # STATUS_DELETE_PENDING, for Windows "Access is denied": deleted, and gone once the
            # last program that has it open closes it. Here that is ERROR_FILE_NOT_FOUND.
            raise self._error(2 if status & 0xffffffff == 0xc0000056
                              else ntdll.RtlNtStatusToDosError(status))
        return handle

    def open(self, name: str, delete: bool = False):
        return HeldObject(name, self, delete)

    def names(self):
        """What is in this folder, one by one, so that a folder somebody keeps
        adding to doesn't keep the caller waiting."""
        kernel32 = _windows()[0]
        # FILE_LIST_DIRECTORY. On a file it is the right to read, which a program that has the file
        # open can deny everyone else, so it is asked for only here.
        listing = self._open("", self, 0x1)
        try:
            room = (ctypes.c_ulonglong * 8192)()
            kind = 15                           # FileFullDirectoryRestartInfo
            while kernel32.GetFileInformationByHandleEx(listing, kind, room, ctypes.sizeof(room)):
                yield from _names_in(bytes(room))
                kind = 14                       # FileFullDirectoryInfo: on from there
            if ctypes.get_last_error() != 18:   # ERROR_NO_MORE_FILES
                raise self._error(ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(listing)

    def security(self) -> str:
        """Its owner and DACL now, as SDDL text; "" when they hold an entry
        that Windows has no text for."""
        kernel32, advapi32, _ = _windows()
        descriptor, text = ctypes.c_void_p(), ctypes.c_wchar_p()
        # SE_FILE_OBJECT; OWNER | DACL
        code = advapi32.GetSecurityInfo(self._handle, 1, 0x1 | 0x4, None, None, None, None,
                                        ctypes.byref(descriptor))
        if code:
            raise self._error(code)
        try:
            if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    descriptor, 1, 0x1 | 0x4, ctypes.byref(text), None):
                return ""
            try:
                return text.value or ""
            finally:
                kernel32.LocalFree(text)
        finally:
            kernel32.LocalFree(descriptor)

    def set_security(self, sddl: str) -> None:
        """Sets the owner and DACL of this one object. SetSecurityInfo, the
        usual call for files, would also rewrite whatever it finds in a folder
        by name, down to a system file somebody gave a second name there."""
        kernel32, advapi32, ntdll = _windows()
        descriptor = ctypes.c_void_p()
        # Windows keeps AI only if AR asks for it.
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl.replace("AI(", "ARAI(", 1), 1, ctypes.byref(descriptor), None):
            raise self._error(ctypes.get_last_error())
        try:
            status = ntdll.NtSetSecurityObject(self._handle, 0x1 | 0x4, descriptor)     # OWNER | DACL
        finally:
            kernel32.LocalFree(descriptor)
        if status < 0:
            raise self._error(ntdll.RtlNtStatusToDosError(status))

    def delete(self) -> None:
        """Deletes it: a link as a link, and only this name of a file that has several."""
        kernel32 = _windows()[0]
        # FileDispositionInfoEx: delete, gone as soon as this handle closes even if a virus
        # scanner still has the file open, read-only or not. An older Windows 10 may refuse
        # it; FileDispositionInfo is the plain form.
        for kind, value in ((21, ctypes.c_ulong(0x1 | 0x2 | 0x10)), (4, ctypes.c_ubyte(1))):
            if kernel32.SetFileInformationByHandle(self._handle, kind, ctypes.byref(value),
                                                   ctypes.sizeof(value)):
                return
        raise self._error(ctypes.get_last_error())


def _names_in(records: bytes) -> list:
    """The names in a run of FILE_FULL_DIR_INFO records, without . and .."""
    names, start, step = [], 0, None
    while step != 0:
        step, size = struct.unpack_from("<I56xI", records, start)
        names.append(records[start + 68:start + 68 + size].decode("utf-16-le", "surrogatepass"))
        start += step
    return [name for name in names if name not in (".", "..")]


def _is_folder(item) -> bool:
    return bool(item.attributes & stat.FILE_ATTRIBUTE_DIRECTORY
                and not item.attributes & FILE_ATTRIBUTE_REPARSE_POINT)


def _leads_elsewhere(item) -> bool:
    """A link, or a file that also has a name in another place (a hard link),
    where a change made here would show too."""
    return bool(item.attributes & FILE_ATTRIBUTE_REPARSE_POINT
                or item.links > 1 and not item.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)


def _check_time(item, until: float) -> None:
    if time.monotonic() > until:
        raise ServiceError(f'"{item.path}" holds too much, or a program keeps changing it.')


def _each_in(item, depth: int = 0):
    """`item` and everything in it, never through a link, each held open while
    the caller has it. A folder is listed only after the caller is done with
    it, so once it is reset nobody who had rights there can still add to it.
    None stands for something that had gone, or had another name, by the time
    it was opened: Setup leaves a running Caddy alone, and Caddy replaces files."""
    yield item
    if not _is_folder(item):
        return
    if depth == _DEEPEST:
        raise ServiceError(f'"{item.path}" is too many folders deep.')
    for name in item.names():
        try:
            with item.open(name) as inner:
                yield from _each_in(inner, depth + 1)
        except FileNotFoundError:
            yield None


def reset_private_folder(folder, sid, open_folder=open_admin_folder) -> list:
    """Gives `folder` and everything in it back to SYSTEM, administrators and
    the service `sid` (None: no service), with administrators as the owner,
    whatever was added, taken away or taken over by hand. Goes over it until
    Windows says all of it is right, since a file can get another name just
    before its turn. Each file and folder changes in one step, so a running
    service never loses its own access. Returns the links it found, which it
    leaves as they are."""
    until = time.monotonic() + COMMAND_TIMEOUT
    links, settled = [], False
    with open_folder(folder.parent) as admin:
        while not settled:
            links, settled = [], True
            with admin.open(folder.name) as top, contextlib.closing(_each_in(top)) as items:
                for item in items:
                    _check_time(top, until)
                    if item is None:
                        settled = False
                    elif _leads_elsewhere(item):
                        links.append(item.path)
                    else:
                        wanted = private_sddl(sid, _is_folder(item), inside=item is not top)
                        if item.security() != wanted:
                            item.set_security(wanted)
                            settled = False
    return links


def _delete(folder, name: str, until: float) -> None:
    """Deletes `name` in the open `folder`, and first whatever is in it. Goes
    on past what can't be deleted, then raises the first reason."""
    _check_time(folder, until)
    failed = None
    with folder.open(name) as item:
        for inner in item.names() if _is_folder(item) else ():
            try:
                _delete(item, inner, until)
            except FileNotFoundError:
                pass                            # gone already
            except OSError as e:
                failed = failed or e
    if failed:
        raise failed
    with folder.open(name, delete=True) as item:
        item.delete()


def remove_private_folder(folder, open_folder=open_admin_folder) -> None:
    """Deletes `folder`, if it is there, and everything in it, once only
    SYSTEM and administrators can get in. A link goes as a link. shutil.rmtree
    deletes by path on Windows, so a program that still has a folder open
    could swap it for a junction and have files deleted elsewhere."""
    with contextlib.suppress(FileNotFoundError):
        reset_private_folder(folder, None, open_folder)
        with open_folder(folder.parent) as admin:
            _delete(admin, folder.name, time.monotonic() + COMMAND_TIMEOUT)
