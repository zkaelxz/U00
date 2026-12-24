"""On a real Windows: which kinds of permission entries it keeps but can't write as text, then broken versions."""
import ctypes, os, re, struct, subprocess, sys, tempfile
from pathlib import Path
path = Path("installer/service_lock.py"); text = path.read_text(encoding="utf-8")
from installer import service_lock
from ctypes import wintypes
adv = ctypes.WinDLL("advapi32", use_last_error=True); k32 = ctypes.WinDLL("kernel32", use_last_error=True)
EVERYONE = bytes([1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])
def words(p):
    d, t = ctypes.c_void_p(), wintypes.LPWSTR()
    c = adv.GetNamedSecurityInfoW(str(p), 1, 5, None, None, None, None, ctypes.byref(d))
    if c: return f"reading fails: {c}"
    ok = adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(d, 1, 5, ctypes.byref(t), None)
    return t.value if ok else f"no text: error {ctypes.get_last_error()}"
folder = Path(tempfile.mkdtemp()) / "app-logs"; folder.mkdir()
for kind in (0x0, 0x1, 0x4, 0x5, 0x6, 0x9, 0xA, 0xB, 0xC, 0x11, 0x13, 0x15, 0x20, 0x7F):
    file = folder / f"{kind:x}.log"; file.write_text("x")
    body = struct.pack("<I", 2) + (struct.pack("<I", 0) if kind in (5, 6, 0xB, 0xC) else struct.pack("<HH", 1, 0) + EVERYONE if kind == 4 else b"") + EVERYONE
    ace = struct.pack("<BBH", kind, 0, 4 + len(body)) + body
    acl = struct.pack("<BBHHH", 4, 0, 8 + len(ace), 1, 0) + ace
    done = adv.SetFileSecurityW(str(file), 4, struct.pack("<BBHIIII", 1, 0, 0x8004, 0, 0, 0, 20) + acl)
    print(f"entry kind {kind:#x}: {'kept' if done else 'refused, error ' + str(ctypes.get_last_error())}; {words(file)}", flush=True)
try: print("reset:", service_lock.reset_private_folder(folder, None), {words(f) for f in folder.iterdir()}, flush=True)
except Exception as e: print("reset fails:", repr(e), flush=True)
M = [("nothing broken", None),
 ("keeping the right from programs started meanwhile", lambda s: s.replace("            advapi32.ImpersonateSelf(2)         # SecurityImpersonation\n", "            kernel32.GetCurrentProcess.restype = ctypes.c_void_p\n").replace("OpenThreadToken(ctypes.c_void_p(kernel32.GetCurrentThread()), 0x8 | 0x20,\n                                        True, ctypes.byref(token))", "OpenProcessToken(ctypes.c_void_p(kernel32.GetCurrentProcess()), 0x8 | 0x20, ctypes.byref(token))")),
 ("rights Windows has no text for", lambda s: s.replace('                return ""\n            try:\n                return text.value', '                raise self._error(ctypes.get_last_error())\n            try:\n                return text.value'))]
for name, change in M:
    broken = change(text) if change else text
    assert not change or broken != text, name
    path.write_text(broken.replace("_DEEPEST = 100\n", "_DEEPEST = 100\nCOMMAND_TIMEOUT = 8\n", 1), encoding="utf-8", newline="\n")
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-o", "addopts=", "-p", "no:cacheprovider", "tests/test_windows_real.py", "-k", "TestPrivateFolders"], capture_output=True, text=True, timeout=200)
    failed = re.findall(r"^(?:FAILED|ERROR) \S+::(\S+)", out.stdout, re.M)
    print(f"{'ok      ' if not change and not failed else 'caught  ' if failed else 'SURVIVED'} {name}: {failed[:4]} | {out.stdout.strip().splitlines()[-1]}", flush=True)
path.write_text(text, encoding="utf-8", newline="\n"); print("probe done")
