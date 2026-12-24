"""The raw statuses behind "gone", and whether an old service can run after a rollback's unlock and grant."""
import ctypes, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.getcwd())
from installer import service_lock as lock
k = ctypes.WinDLL("kernel32", use_last_error=True); k.CreateFileW.restype = ctypes.c_void_p
root = Path(tempfile.mkdtemp()).resolve(); nt = lock._windows()[2]
real, seen = nt.RtlNtStatusToDosError, []
def handle(path, access=0x80000000):
    return ctypes.c_void_p(k.CreateFileW(str(path), access, 7, None, 3, 0x02000000, None))
def pending(path):
    keep, mark = handle(path), handle(path, 0x10000)
    assert k.SetFileInformationByHandle(mark, 4, ctypes.byref(ctypes.c_ubyte(1)), 1); k.CloseHandle(mark); return keep
class Spy:
    def __getattr__(self, name): return getattr(nt, name)
    def NtOpenFile(self, *a):
        status = nt.NtOpenFile(*a); seen.append(hex(status & 0xffffffff)); return status
lock_windows = lock._windows; spy = Spy(); lock._windows = lambda: (*lock_windows()[:2], spy)
def say(label, action):
    seen.clear()
    try: result = action()
    except OSError as e: result = f"{type(e).__name__} winerror={e.winerror}"
    print(f"{label}: {result} {seen}", flush=True)
with lock.open_admin_folder(root) as r:
    f = root / "b"; f.write_text("x"); keep = pending(f); say("open a file on its way out", lambda: r.open("b")); k.CloseHandle(keep)
    d = root / "d"; d.mkdir(); item = r.open("d"); os.rmdir(d)
    say("open in a folder deleted while held", lambda: item.open("x")); say("list it", lambda: list(item.names())); item.__exit__()
    d = root / "e"; d.mkdir(); item = r.open("e"); keep = pending(d)
    say("open in a held folder on its way out", lambda: item.open("x")); item.__exit__(); k.CloseHandle(keep)
    d = root / "g"; d.mkdir(); item = r.open("g"); os.rmdir(d); d.mkdir(); (d / "x").write_text("x")
    say("open in a folder deleted and made again", lambda: item.open("x")); item.__exit__()
    d = root / "h"; d.mkdir(); (d / "x").write_text("x"); item = r.open("h"); d.rename(root / "i")
    say("open in a folder that was renamed", lambda: item.open("x").links); item.__exit__()
print("probe done", flush=True); os._exit(0)
