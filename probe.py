"""What Windows says about things that go while they are held, and about a program that never answers."""
import ctypes, os, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
from installer import service_lock as lock
SID = "S-1-5-80-4252121618-3482907913-4101234667-1485393109-981756833"
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = k.CreateEventW.restype = ctypes.c_void_p
root = Path(tempfile.mkdtemp()).resolve()

def say(label, action):
    at = time.perf_counter()
    try: result = action()
    except OSError as e: result = f"{type(e).__name__} winerror={e.winerror} {e.strerror}"
    except Exception as e: result = f"{type(e).__name__}: {e}"
    print(f"{label}: {result} ({(time.perf_counter() - at):.2f}s)", flush=True)

def handle(path, access=0x80000000, flags=0):
    h = k.CreateFileW(str(path), access, 7, None, 3, flags | (0x02000000 if path.is_dir() else 0), None)
    assert h not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
    return ctypes.c_void_p(h)

def pending(path):
    """Marked for deletion the old way while another handle keeps it: its name stays until that closes."""
    keep, mark = handle(path), handle(path, 0x10000)
    assert k.SetFileInformationByHandle(mark, 4, ctypes.byref(ctypes.c_ubyte(1)), 1), ctypes.get_last_error()
    k.CloseHandle(mark); return keep

wanted = lock.private_sddl(SID, False, True)
with lock.open_admin_folder(root) as r:
    f = root / "a"; f.write_text("x"); item = r.open("a"); os.unlink(f)
    print("-- a file deleted while held; still listed:", "a" in os.listdir(root), "links", item.links)
    say("security", item.security); say("set_security", lambda: item.set_security(wanted)); item.__exit__()
    f = root / "b"; f.write_text("x"); keep = pending(f)
    print("-- a file on its way out; listed:", "b" in os.listdir(root))
    say("open", lambda: r.open("b")); say("open to delete", lambda: r.open("b", delete=True)); k.CloseHandle(keep); say("open after", lambda: r.open("b"))
    f = root / "b2"; f.write_text("x"); item = r.open("b2"); keep = pending(f)
    print("-- a held file that gets on its way out")
    say("security", item.security); say("set_security", lambda: item.set_security(wanted)); item.__exit__(); k.CloseHandle(keep)
    d = root / "d"; d.mkdir(); item = r.open("d"); os.rmdir(d)
    print("-- a folder deleted while held")
    say("security", item.security); say("set_security", lambda: item.set_security(lock.private_sddl(SID, True, True)))
    say("names", lambda: list(item.names())); say("open in it", lambda: item.open("x")); item.__exit__()
    d = root / "e"; d.mkdir(); keep = pending(d); print("-- a folder on its way out"); say("open", lambda: r.open("e")); k.CloseHandle(keep)
    d = root / "e2"; d.mkdir(); item = r.open("e2"); keep = pending(d); print("-- a held folder that gets on its way out")
    say("names", lambda: list(item.names())); say("open in it", lambda: item.open("x")); item.__exit__(); k.CloseHandle(keep)

class OVERLAPPED(ctypes.Structure):
    _fields_ = [("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("o", ctypes.c_ulonglong), ("h", ctypes.c_void_p)]
held = []
def hold_up(path):
    h = handle(path, flags=0x40000000); ov = OVERLAPPED(h=k.CreateEventW(None, True, False, None)); got = ctypes.c_ulong()
    ask = (ctypes.c_ushort * 6)(1, 12, 3, 0, 1, 0); out = (ctypes.c_ubyte * 24)()
    ok = k.DeviceIoControl(h, 0x90240, ask, 12, out, 24, ctypes.byref(got), ctypes.byref(ov)); err = ctypes.get_last_error()
    held.append((ask, out, ov, h)); assert not ok and err == 997, err
lock.COMMAND_TIMEOUT = 2
top = root / "app-logs"; (top / "sub").mkdir(parents=True); logs = [top / f"{i}.log" for i in range(3)]
for f in logs: f.write_text("x"); hold_up(f)
print("-- three files a program holds Windows up on, two seconds allowed")
say("reset", lambda: lock.reset_private_folder(top, SID)); say("remove", lambda: lock.remove_private_folder(top))
def only_delete():
    with lock.open_admin_folder(root) as r: lock._delete(r, "app-logs", time.monotonic() + 2)
say("delete alone", only_delete); print("left:", sorted(os.listdir(top)) if top.exists() else None)
for *_, h in held: k.CloseHandle(h)
say("reset once it let go", lambda: lock.reset_private_folder(top, SID)); say("remove", lambda: lock.remove_private_folder(top)); print("left:", top.exists())
say("remove what isn't there", lambda: lock.remove_private_folder(top)); say("reset what isn't there", lambda: lock.reset_private_folder(top, SID))
kernel32, advapi32, _ = lock._windows(); token = ctypes.c_void_p()
print("thread token afterwards:", bool(advapi32.OpenThreadToken(ctypes.c_void_p(kernel32.GetCurrentThread()), 0x8, True, ctypes.byref(token))), ctypes.get_last_error())
print("probe done", flush=True); os._exit(0)
