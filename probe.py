"""Facts about Windows the new design leans on. Prints one line each."""
import ctypes, os, subprocess, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, os.getcwd())
from installer import service_lock as lock
SID = "S-1-5-80-4252121618-3482907913-4101234667-1485393109-981756833"
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = ctypes.c_void_p
k.CreateEventW.restype = ctypes.c_void_p
root = Path(tempfile.mkdtemp())
print("on", sys.getwindowsversion(), sys.version.split()[0])

def timed(what, action, limit=6):
    out = {}
    def go():
        try: out["r"] = action()
        except BaseException as e: out["e"] = e
    t = threading.Thread(target=go, daemon=True); at = time.perf_counter(); t.start(); t.join(limit)
    state = "BLOCKED" if t.is_alive() else (f"raised {type(out['e']).__name__}: {out['e']}" if "e" in out else "ok")
    print(f"{what}: {state} after {time.perf_counter() - at:.2f}s"); return out.get("r")

class OVERLAPPED(ctypes.Structure):
    _fields_ = [("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("o", ctypes.c_ulonglong), ("h", ctypes.c_void_p)]
keep = []
def oplock(path, code, folder=False):
    """Holds an oplock on `path` and never answers the break."""
    h = k.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x40000000 | (0x02000000 if folder else 0), None)
    ov = OVERLAPPED(h=k.CreateEventW(None, True, False, None)); got = ctypes.c_ulong()
    if code == 0x90240:
        ask = (ctypes.c_ushort * 6)(1, 12, 3 if folder else 7, 0, 1, 0); out = (ctypes.c_ubyte * 24)()
        ok = k.DeviceIoControl(ctypes.c_void_p(h), code, ask, 12, out, 24, ctypes.byref(got), ctypes.byref(ov)); keep.append((ask, out))
    else:
        ok = k.DeviceIoControl(ctypes.c_void_p(h), code, None, 0, None, 0, ctypes.byref(got), ctypes.byref(ov))
    keep.append(ov); err = ctypes.get_last_error()
    return h, "held" if not ok and err == 997 else f"NOT held (ok={ok} error {err})"

for label, code in (("batch", 0x90008), ("filter", 0x9005C), ("read-write-handle", 0x90240)):
    f = root / f"{label}.log"; f.write_text("x")
    h, state = oplock(f, code)
    print(f"-- {label} oplock {state}")
    timed(f"{label}: plain CreateFile for WRITE_DAC", lambda: k.CreateFileW(str(f), 0x40000, 7, None, 3, 0x02200000, None), 3)
    f2 = root / f"{label}2.log"; f2.write_text("x"); h2, _ = oplock(f2, code)
    held = {}
    def work():
        with lock.open_admin_folder(root) as r:
            with r.open(f2.name) as item:
                before = item.security(); item.set_security(lock.private_sddl(SID, False, True)); return before != item.security()
    print("   changed:", timed(f"{label}: open, read and set through the draft", work))
    def gone():
        with lock.open_admin_folder(root) as r:
            with r.open(f2.name, delete=True) as item: item.delete()
    timed(f"{label}: delete through the draft", gone)
    k.CloseHandle(ctypes.c_void_p(h)); k.CloseHandle(ctypes.c_void_p(h2))
d = root / "oplocked folder"; d.mkdir(); (d / "x").write_text("x")
h, state = oplock(d, 0x90240, True); print("-- folder oplock", state)
timed("folder: reset through the draft", lambda: lock.reset_private_folder(d, SID))
k.CloseHandle(ctypes.c_void_p(h))

# An empty folder can be turned into a junction in place, without a rename, while it is held open.
outside = root / "outside"; outside.mkdir(); (outside / "secret.txt").write_text("kept")
sub = root / "empty"; sub.mkdir()
def make_junction(folder, target):
    text = f"\\??\\{target}".encode("utf-16-le"); names = text + b"\0\0" + b"\0\0"
    body = (0).to_bytes(2, "little") + len(text).to_bytes(2, "little") + (len(text) + 2).to_bytes(2, "little") + (0).to_bytes(2, "little") + names
    data = (0xA0000003).to_bytes(4, "little") + len(body).to_bytes(2, "little") + b"\0\0" + body
    h = k.CreateFileW(str(folder), 0x100, 7, None, 3, 0x02200000, None); got = ctypes.c_ulong()     # FILE_WRITE_ATTRIBUTES only
    ok = k.DeviceIoControl(ctypes.c_void_p(h), 0x900A4, data, len(data), None, 0, ctypes.byref(got), None); err = ctypes.get_last_error()
    k.CloseHandle(ctypes.c_void_p(h)); return bool(ok), err
with lock.open_admin_folder(root) as r, r.open("empty") as held:
    print("junction made in place while held:", make_junction(sub, outside), "| by path it now lists", os.listdir(sub))
    print("  held.names():", end=" "); print(held.names())
    try: held.open("secret.txt"); print("  held.open went THROUGH the junction")
    except OSError as e: print("  held.open:", type(e).__name__, e)

# Who holds what afterwards
adv = ctypes.WinDLL("advapi32", use_last_error=True); k.GetCurrentThread.restype = ctypes.c_void_p; token = ctypes.c_void_p()
ok = adv.OpenThreadToken(ctypes.c_void_p(k.GetCurrentThread()), 8, True, ctypes.byref(token)); print("thread token afterwards:", bool(ok), "error", ctypes.get_last_error(), "(1008: none)")

big = root / "big"; big.mkdir()
for i in range(5000): (big / f"{i}.log").write_text("x")
for label in ("first reset of 5000 files", "reset again, nothing to change"):
    at = time.perf_counter(); lock.reset_private_folder(big, SID); print(f"{label}: {time.perf_counter() - at:.2f}s")
at = time.perf_counter(); lock.remove_private_folder(big); print(f"remove 5000 files: {time.perf_counter() - at:.2f}s, left: {big.exists()}")
deep = root / "deep"; path = "\\\\?\\" + str(deep) + "\\d" * 120; os.makedirs(path)
try: lock.reset_private_folder(deep, SID); print("deep: accepted")
except lock.ServiceError as e: print("deep: refused:", str(e)[-30:])
print("text of a file without a list:", end=" ")
f = root / "null.log"; f.write_text("x"); subprocess.run(["powershell", "-NoProfile", "-Command", f"$a = New-Object System.Security.AccessControl.FileSecurity; $a.SetSecurityDescriptorSddlForm('D:NO_ACCESS_CONTROL'); [System.IO.File]::SetAccessControl('{f}', $a)"], capture_output=True)
with lock.open_admin_folder(root) as r, r.open("null.log") as item: print(item.security())
print("probe done")
