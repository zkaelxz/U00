"""Which step waits for a program that holds an oplock and never answers?"""
import ctypes, os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
from installer import service_lock as lock
SID = "S-1-5-80-4252121618-3482907913-4101234667-1485393109-981756833"
k = ctypes.WinDLL("kernel32", use_last_error=True); nt = ctypes.WinDLL("ntdll")
k.CreateFileW.restype = k.CreateEventW.restype = k.OpenThread.restype = ctypes.c_void_p
root = Path(tempfile.mkdtemp())
class OVERLAPPED(ctypes.Structure):
    _fields_ = [("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("o", ctypes.c_ulonglong), ("h", ctypes.c_void_p)]
keep = []
def oplock(path, level, access=0x80000000):
    folder = path.is_dir()
    h = k.CreateFileW(str(path), access, 7, None, 3, 0x40000000 | (0x02000000 if folder else 0), None)
    ov = OVERLAPPED(h=k.CreateEventW(None, True, False, None)); got = ctypes.c_ulong()
    ask = (ctypes.c_ushort * 6)(1, 12, level, 0, 1, 0); out = (ctypes.c_ubyte * 24)()
    ok = k.DeviceIoControl(ctypes.c_void_p(h), 0x90240, ask, 12, out, 24, ctypes.byref(got), ctypes.byref(ov)); err = ctypes.get_last_error()
    keep.append((ask, out, ov)); return ctypes.c_void_p(h), "held" if not ok and err == 997 else f"NOT held (ok={ok} error {err})"

def steps(label, *actions, limit=3):
    """Runs named actions in one thread, each given what the last returned; says where it got stuck."""
    log, ids = [], []
    def go():
        ids.append(k.GetCurrentThreadId()); value = None
        with lock.open_admin_folder(root) as r:
            for name, action in actions:
                log.append(name); at = time.perf_counter()
                try: value = action(r, value)
                except OSError as e: log[-1] += f" RAISED {e.winerror} {e.strerror}"; return
                log[-1] += f" {(time.perf_counter() - at) * 1000:.0f}ms"
            log.append("done")
    t = threading.Thread(target=go, daemon=True); t.start(); t.join(limit)
    stuck = t.is_alive(); print(f"{label}: {' > '.join(log)}{'  <-- STUCK' if stuck else ''}")
    if stuck:
        h = k.OpenThread(1, False, ids[0]); ok = k.CancelSynchronousIo(ctypes.c_void_p(h)); err = ctypes.get_last_error(); t.join(3)
        print(f"    CancelSynchronousIo: {bool(ok)} {'' if ok else err}, thread {'still stuck' if t.is_alive() else 'free: ' + log[-1]}")

set_ = [("open", lambda r, _: None), ]
def for_rights(name): return [("open", lambda r, _: r.open(name)), ("read", lambda r, i: (i.security(), i)[1]),
                              ("set", lambda r, i: (i.set_security(lock.private_sddl(SID, lock._is_folder(i), True)), i)[1]), ("close", lambda r, i: i.__exit__())]
def for_delete(name): return [("open", lambda r, _: r.open(name, delete=True)), ("delete", lambda r, i: (i.delete(), i)[1]), ("close", lambda r, i: i.__exit__())]
def for_names(name): return [("open", lambda r, _: r.open(name)), ("names", lambda r, i: (i.names(), i)[1]), ("close", lambda r, i: i.__exit__())]
for letters, level in (("R", 1), ("RH", 3), ("RW", 5), ("RWH", 7)):
    for what, make in (("rights", for_rights), ("delete", for_delete)):
        f = root / f"{letters}-{what}.log"; f.write_text("x"); h, state = oplock(f, level)
        steps(f"file {letters} {state}, {what}", *make(f.name)); k.CloseHandle(h)
for letters, level in (("R", 1), ("RH", 3)):
    for what, make in (("rights", for_rights), ("names", for_names), ("delete", for_delete)):
        d = root / f"folder-{letters}-{what}"; d.mkdir(); h, state = oplock(d, level)
        steps(f"folder {letters} {state}, {what}", *make(d.name)); k.CloseHandle(h)
print("probe done", flush=True)
os._exit(0)
