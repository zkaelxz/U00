"""On a real Windows: breaks one part of the Windows code at a time and says which test notices."""
import re, subprocess, sys
from pathlib import Path
path = Path("installer/service_lock.py"); text = path.read_text(encoding="utf-8")
M = [
 ("nothing broken", "", ""),
 ("keeping the right from programs started meanwhile (as an earlier version did)", "", ""),
 ("deleting at once with a reader left", "0x1 | 0x2 | 0x10", "0x1 | 0x10"),
]
for name, old, new in M:
    assert not old or text.count(old) == 1, (name, text.count(old))
    # Broken code may only stop at the time limit, so that is short here.
    broken = (text.replace(old, new) if old else text).replace("_DEEPEST = 100\n", "_DEEPEST = 100\nCOMMAND_TIMEOUT = 8\n", 1)
    if name.startswith("keeping"):
        for a, b in (("            advapi32.ImpersonateSelf(2)         # SecurityImpersonation\n", "            kernel32.GetCurrentProcess.restype = ctypes.c_void_p\n"),
                     ("OpenThreadToken(ctypes.c_void_p(kernel32.GetCurrentThread()), 0x8 | 0x20,\n                                        True, ctypes.byref(token))", "OpenProcessToken(ctypes.c_void_p(kernel32.GetCurrentProcess()), 0x8 | 0x20, ctypes.byref(token))")):
            assert broken.count(a) == 1, a
            broken = broken.replace(a, b)
    path.write_text(broken, encoding="utf-8", newline="\n")
    try:
        out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-o", "addopts=", "-p", "no:cacheprovider", "tests/test_windows_real.py", "-k", "TestPrivateFolders"], capture_output=True, text=True, timeout=100)
        failed = re.findall(r"^FAILED \S+::(\S+)", out.stdout, re.M) + re.findall(r"^ERROR \S+::(\S+)", out.stdout, re.M)
        said = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr[-300:]
    except subprocess.TimeoutExpired: failed, said = ["(hangs)"], "no end after 100 s"
    print(f"{'ok      ' if name == 'nothing broken' and not failed else 'caught  ' if failed else 'SURVIVED'} {name}: {failed[:4]} | {said}", flush=True)
path.write_text(text, encoding="utf-8", newline="\n"); print("probe done")
