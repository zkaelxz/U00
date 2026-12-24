"""On a real Windows: breaks one part of the Windows code at a time and says which test notices."""
import re, subprocess, sys
from pathlib import Path
path = Path("installer/service_lock.py"); text = path.read_text(encoding="utf-8")
M = [
 ("nothing broken", "", ""),
 ("asking for the right to open any file", '("SeBackupPrivilege", "SeRestorePrivilege")', "()"),
 ("asking for it on this thread only", '''            if advapi32.OpenThreadToken(ctypes.c_void_p(kernel32.GetCurrentThread()), 0x8 | 0x20,
                                        True, ctypes.byref(token)):''', '''            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            if advapi32.OpenProcessToken(ctypes.c_void_p(kernel32.GetCurrentProcess()), 0x8 | 0x20, ctypes.byref(token)):'''),
 ("opening a link itself", "0x200000 | 0x4000 | 0x100 | 0x20", "0x4000 | 0x100 | 0x20"),
 ("opening from the held folder, not by path", "        return HeldObject(name, self, delete)\n", "        return HeldObject(os.path.join(self.path, name), None, delete)\n"),
 ("ending a wait that never ends", "            kernel32.CancelSynchronousIo(thread)\n", ""),
 ("not waiting when opening", "0x200000 | 0x4000 | 0x100 | 0x20", "0x200000 | 0x4000 | 0x20"),
 ("listing past the first page", "                kind = 14                       # FileFullDirectoryInfo: on from there\n", "                return\n"),
 ("a file on its way out counts as gone", "2 if status & 0xffffffff == 0xc0000056\n                              else ", ""),
 ("AR, so that Windows keeps AI", 'sddl.replace("AI(", "ARAI(", 1)', "sddl"),
 ("setting the owner too", "NtSetSecurityObject(self._handle, 0x1 | 0x4, descriptor)", "NtSetSecurityObject(self._handle, 0x4, descriptor)"),
 ("deleting a read-only file", "0x1 | 0x2 | 0x10", "0x1 | 0x2"),
 ("deleting at once with a reader left", "0x1 | 0x2 | 0x10", "0x1 | 0x10"),
 ("hard links count as leading elsewhere", "                or item.links > 1 and not item.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)", "                )"),
 ("going over it again when a name had gone", "                    if item is None:\n                        settled = False\n", "                    if item is None:\n                        pass\n"),
 ("sharing with programs that have it open", "result, 7, 0x200000", "result, 0, 0x200000"),
]
for name, old, new in M:
    assert not old or text.count(old) == 1, (name, text.count(old))
    # Broken code may only stop at the time limit, so that is short here.
    broken = (text.replace(old, new) if old else text).replace("_DEEPEST = 100\n", "_DEEPEST = 100\nCOMMAND_TIMEOUT = 8\n", 1)
    path.write_text(broken, encoding="utf-8", newline="\n")
    try:
        out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-o", "addopts=", "-p", "no:cacheprovider", "tests/test_windows_real.py", "-k", "TestPrivateFolders"], capture_output=True, text=True, timeout=100)
        failed = re.findall(r"^FAILED \S+::(\S+)", out.stdout, re.M) + re.findall(r"^ERROR \S+::(\S+)", out.stdout, re.M)
        said = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr[-300:]
    except subprocess.TimeoutExpired: failed, said = ["(hangs)"], "no end after 100 s"
    print(f"{'ok      ' if name == 'nothing broken' and not failed else 'caught  ' if failed else 'SURVIVED'} {name}: {failed[:4]} | {said}", flush=True)
path.write_text(text, encoding="utf-8", newline="\n"); print("probe done")
