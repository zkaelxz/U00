"""Windows primitives run for real (kernel32 mutexes, job objects, process handles, folder permissions) on the windows-scripts CI job; the rest of the suite fakes them."""
import contextlib
import ctypes
import os
import stat
import struct
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from installer import service_layout, service_lock, setup_lock
from lib import file_lock, proc_kill

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows API")

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def sleeper():
    proc = subprocess.Popen(SLEEPER)
    yield proc
    proc.kill()
    proc.wait(timeout=10)


@windows_only
def test_setup_mutexes_are_held_for_the_block_and_refuse_a_second_holder():
    first = setup_lock.WindowsMutexes()
    assert setup_lock.setup_is_open(first) is False
    with setup_lock.setup_lock(first):
        assert setup_lock.setup_is_open(setup_lock.WindowsMutexes()) is True
        with pytest.raises(setup_lock.SetupRunning):
            with setup_lock.setup_lock(setup_lock.WindowsMutexes()):
                pass
    # A refused attempt must not leave a name behind that blocks Setup later.
    assert setup_lock.setup_is_open(setup_lock.WindowsMutexes()) is False


@windows_only
def test_the_session_check_answers_for_this_process():
    # Session 0 is a service's; the CI job and a developer's shell are not in it.
    assert setup_lock.WindowsMutexes().shares_global_namespace() is False


@windows_only
def test_setup_mutexes_are_released_when_the_block_raises():
    with pytest.raises(RuntimeError):
        with setup_lock.setup_lock(setup_lock.WindowsMutexes()):
            raise RuntimeError("boom")
    assert setup_lock.setup_is_open(setup_lock.WindowsMutexes()) is False


def test_file_lock_conflicts_with_a_second_open_until_released(tmp_path):
    path = str(tmp_path / "x.lock")
    with file_lock.hold(path):
        fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
        try:
            assert file_lock._try_lock(fd) is False
        finally:
            os.close(fd)
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        assert file_lock._try_lock(fd) is True
        file_lock._unlock(fd)
    finally:
        os.close(fd)


@windows_only
def test_a_file_another_program_is_writing_opens_only_once_that_program_is_done(tmp_path):
    path = tmp_path / "ep1.mp3"
    with open(path, "wb") as writer:
        writer.write(b"half")
        writer.flush()
        with open(path, "rb") as plain:   # this writer lets others read, so a plain open notices nothing
            assert plain.read() == b"half"
        with pytest.raises(PermissionError) as refused:
            file_lock.open_without_writers(str(path))
        assert refused.value.winerror == 32   # ERROR_SHARING_VIOLATION
    with file_lock.open_without_writers(str(path)) as held:
        with open(path, "rb") as other:
            assert other.read() == b"half"
        with pytest.raises(PermissionError):
            open(path, "ab")
        assert held.read() == b"half"
    with open(path, "ab") as writer:   # let go again
        writer.write(b" more")


@windows_only
def test_the_watch_folder_leaves_a_file_being_written_and_adds_it_whole_afterwards(isolated_db, tmp_path, monkeypatch):
    from services import inbox_service as inbox
    folder = tmp_path / "drop"
    folder.mkdir()
    inbox.configure(True, str(folder), "ja", None, False)

    def two_passes(now):
        for at in (now, now + inbox.STABLE_SECONDS + 1):
            inbox.scan(at)
            if inbox._worker is not None:
                inbox._worker.join(30)
    path = folder / "ep1.mp3"
    with open(path, "wb") as writer:
        writer.write(b"abc" * 100)
        writer.flush()
        two_passes(1000.0)
        assert isolated_db.list_dramas() == []
        assert "still open in another program" in inbox.get_state()["message"]
        writer.write(b"abc" * 100)
    upload = inbox.media_upload_service.upload_media

    def upload_while_a_program_has_it_open_again(*args):
        with open(path, "r+b"):   # let in, and seen when the copy ends although nothing has changed yet
            return upload(*args)
    with monkeypatch.context() as m:
        m.setattr(inbox.media_upload_service, "upload_media", upload_while_a_program_has_it_open_again)
        two_passes(2000.0)
    assert isolated_db.list_dramas() == [] and "tried again" in inbox.get_state()["message"]
    two_passes(3000.0)
    [title] = isolated_db.list_dramas()
    assert os.path.getsize(os.path.join(isolated_db.drama_dir(title["id"]), title["audio_filename"])) == 600


@windows_only
def test_a_folder_windows_hides_is_not_listed_as_a_saved_series(tmp_path):
    from services import saved_comics_service
    for name in ("Shown", "Put away"):
        (tmp_path / name).mkdir()
    subprocess.run(["attrib", "+h", str(tmp_path / "Put away")], check=True, timeout=60)
    assert saved_comics_service._dirs(str(tmp_path)) == ["Shown"]


def test_process_identity_stops_only_the_matching_process(sleeper):
    identity = proc_kill.process_identity(sleeper.pid)
    assert identity and identity["start"] and identity["cmd"]
    assert proc_kill.stop_if_same(sleeper.pid, {**identity, "start": "1"}) in ("gone", "kept")
    assert sleeper.poll() is None
    assert proc_kill.stop_if_same(sleeper.pid, identity) == "stopped"
    sleeper.wait(timeout=10)


def test_process_identity_of_a_gone_process_is_none():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=30)
    assert proc_kill.process_identity(proc.pid) is None


def test_kill_tree_ends_the_process(sleeper):
    proc_kill.kill_tree(sleeper)
    assert sleeper.wait(timeout=10) is not None


@windows_only
def test_job_object_group_ends_a_process_added_by_pid(sleeper):
    import process_guard
    name = f"Local\\BaiheTest-{os.getpid()}-{time.monotonic_ns()}"
    k = process_guard._kernel32()
    job = k.CreateJobObjectW(None, name)
    assert job
    try:
        assert process_guard.add_process_to_group(name, sleeper.pid) is True
        assert process_guard.terminate_group(name) is True
        assert sleeper.wait(timeout=10) == 1
    finally:
        k.CloseHandle(job)
    assert process_guard.terminate_group(name) is False


def _run_staging_script(tmp_path, source, digest):
    """installer/stage_service.ps1 the way Setup runs it: values in front of the script text,
    passed to powershell.exe as an encoded command."""
    import base64
    body = (Path(__file__).resolve().parent.parent / "installer" / "stage_service.ps1").read_text(encoding="ascii")
    def value(text):  # as RunStagedServiceInstall passes it
        raw = base64.b64encode(str(text).encode("utf-16-le")).decode("ascii")
        return f"[System.Text.Encoding]::Unicode.GetString([System.Convert]::FromBase64String('{raw}'))"

    header = "".join(f"${name} = {value(text)}\r\n" for name, text in (
        ("Source", source), ("Staging", tmp_path / "staging"), ("Digest", digest),
        ("Root", tmp_path / "app"), ("Data", tmp_path / "data"), ("Extra", "")))
    encoded = base64.b64encode((header + body).encode("utf-16-le")).decode("ascii")
    run = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                         capture_output=True, text=True, timeout=120)
    return run.returncode, run.stdout + run.stderr


def _service_tree(tmp_path):
    source = tmp_path / "service"
    (source / "helper" / "lib").mkdir(parents=True)
    (source / "helper" / "lib" / "a.txt").write_bytes(b"one")
    (source / "B.txt").write_bytes(b"two")
    return source


@windows_only
def test_staging_script_agrees_with_the_build_digest_and_reaches_the_run_step(tmp_path):
    from installer import build_installer
    source = _service_tree(tmp_path)
    code, out = _run_staging_script(tmp_path, source, build_installer.service_tree_digest(source))
    # No python.exe in this stand-in tree, so the verified copy fails when it is run (exit 4),
    # which is how this tells "digest accepted" (4) from "digest refused" (3).
    assert code == 4 and "Unexpected error" in out, out
    assert not (tmp_path / "staging").exists()


@windows_only
def test_staging_script_refuses_files_that_changed_after_the_build(tmp_path):
    from installer import build_installer
    source = _service_tree(tmp_path)
    digest = build_installer.service_tree_digest(source)
    (source / "helper" / "lib" / "a.txt").write_bytes(b"swapped")
    code, out = _run_staging_script(tmp_path, source, digest)
    assert code == 3 and "do not match" in out, out
    assert not (tmp_path / "staging").exists()


@windows_only
def test_staging_script_refuses_a_link_in_the_source(tmp_path):
    from installer import build_installer
    source = _service_tree(tmp_path)
    digest = build_installer.service_tree_digest(source)
    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(source / "linked"), str(target)],
                   check=True, capture_output=True)
    code, out = _run_staging_script(tmp_path, source, digest)
    assert code == 3 and "contain a link" in out, out


@windows_only
def test_the_port_watchdog_task_file_is_accepted_by_schtasks(tmp_path):
    """The fake `schtasks` in test_installer_service.py can't tell whether Windows
    parses watchdog_task_xml's output; this registers it under a throwaway name
    as SYSTEM (needs an elevated runner), reads it back and removes it."""
    from installer import service_config
    from installer.service_control import SCHTASKS

    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("registering a SYSTEM task needs an elevated session")
    layout = service_layout.Layout(tmp_path / "Baihe Studio", tmp_path / "data folder & more",
                                   tmp_path / "Program Files" / "Baihe Studio Services")
    layout.watchdog_dir.mkdir(parents=True)
    layout.watchdog_task_xml.write_text(service_config.watchdog_task_xml(layout, 8711), encoding="utf-16")
    name = "Baihe Studio port watchdog CI check"
    try:
        created = subprocess.run([SCHTASKS, "/Create", "/TN", name, "/XML", str(layout.watchdog_task_xml), "/F"],
                                 capture_output=True, text=True, timeout=60)
        assert created.returncode == 0, created.stdout + created.stderr
        shown = subprocess.run([SCHTASKS, "/Query", "/TN", name, "/XML"], capture_output=True, text=True,
                               timeout=60).stdout
        assert str(layout.helper_python) in shown and "--api-port 8711" in shown
        assert "data folder &amp; more" in shown and "S-1-5-18" in shown
    finally:
        subprocess.run([SCHTASKS, "/Delete", "/TN", name, "/F"], capture_output=True, timeout=60)


@windows_only
class TestPrivateFolders:
    """service_lock's reset and removal of the service's private folders on a real disk: the fake
    in test_installer_service.py shows what was asked for, not whether Windows does it."""

    SERVICE = "S-1-5-80-4252121618-3482907913-4101234667-1485393109-981756833"     # BaiheStudio's

    @pytest.fixture
    def tree(self, tmp_path):
        if not ctypes.windll.shell32.IsUserAnAdmin():
            pytest.skip("setting another owner needs an elevated session")
        log = tmp_path / "app-logs" / "sub" / "x.log"
        log.parent.mkdir(parents=True)
        log.write_text("x", encoding="utf-8")
        return log.parent.parent, log.parent, log

    @pytest.fixture
    def outside(self, tmp_path):
        """Somebody else's folder, with a file in it, that nothing here may change."""
        folder = tmp_path / "outside"
        folder.mkdir()
        (folder / "x.log").write_text("kept", encoding="utf-8")
        before = self._state(folder)
        yield folder
        assert self._state(folder) == before

    @staticmethod
    def _state(folder):
        file = folder / "x.log"
        return service_lock.security_sddl(folder), service_lock.security_sddl(file), file.read_text(encoding="utf-8")

    @staticmethod
    def _run(*command):
        subprocess.run([str(part) for part in command], check=True, capture_output=True, timeout=60)

    @staticmethod
    def _may_do():
        """What Windows lets a program do that is started now."""
        return subprocess.run(["whoami", "/priv", "/fo", "csv", "/nh"], check=True,
                              capture_output=True, timeout=60).stdout

    @pytest.fixture(scope="class", autouse=True)
    @classmethod
    def may_do_at_first(cls):
        """Before the first test here: a right that leaked would stay for the later ones."""
        return cls._may_do()

    @staticmethod
    @contextlib.contextmanager
    def _held(path, share=7, access=0x80000000, flags=0):
        """`path` opened by some program until the end of the block: to read it and shared with
        everyone, unless told otherwise."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = kernel32.CreateEventW.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(kernel32.CreateFileW(str(path), access, share, None, 3, flags, None))
        assert handle.value not in (None, ctypes.c_void_p(-1).value)
        try:
            yield kernel32, handle
        finally:
            kernel32.CloseHandle(handle)

    def _rights(self, control, flags):
        return (f"O:BAD:{control}(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)"
                f"(A;{flags};0x1301bf;;;{self.SERVICE})")

    def test_whatever_was_done_by_hand_is_undone(self, tree):
        folder, sub, log = tree
        users, administrators = "*S-1-5-32-545", "*S-1-5-32-544"
        self._run("icacls", folder, "/grant", f"{users}:(OI)(CI)F", "/T")
        self._run("icacls", folder, "/setowner", "*S-1-5-19", "/T")
        self._run("icacls", log, "/inheritance:r", "/grant:r", f"{users}:F")
        # Last, since it shuts this test out as well.
        self._run("icacls", folder, "/deny", f"{administrators}:(OI)(CI)F")
        assert service_lock.reset_private_folder(folder, self.SERVICE) == []
        assert service_lock.security_sddl(folder) == self._rights("PAI", "OICI")
        assert service_lock.security_sddl(sub) == self._rights("AI", "OICIID")
        assert service_lock.security_sddl(log) == self._rights("AI", "ID")
        # Windows gives what the service adds later the same entries.
        (sub / "later").mkdir()
        (sub / "later.log").write_text("x", encoding="utf-8")
        for later, reset in ((sub / "later", sub), (sub / "later.log", log)):
            assert (service_lock.security_sddl(later).partition("D:")[2]
                    == service_lock.security_sddl(reset).partition("D:")[2])

    def test_rights_that_windows_has_no_text_for_are_undone_too(self, tree):
        folder, sub, log = tree
        # One entry, an ACCESS_DENIED_CALLBACK_OBJECT_ACE for Everyone: Windows keeps it, but can't write it as SDDL.
        entry = struct.pack("<BBHII", 0xC, 0, 24, 0x2, 0) + bytes([1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])
        acl = struct.pack("<BBHHH", 4, 0, 8 + len(entry), 1, 0) + entry
        # SE_SELF_RELATIVE | SE_DACL_PRESENT, for DACL_SECURITY_INFORMATION
        descriptor = struct.pack("<BBHIIII", 1, 0, 0x8004, 0, 0, 0, 20) + acl
        assert ctypes.windll.advapi32.SetFileSecurityW(str(log), 0x4, descriptor)
        assert service_lock.security_sddl(log) is None
        assert service_lock.reset_private_folder(folder, self.SERVICE) == []
        assert service_lock.security_sddl(log) == self._rights("AI", "ID")

    def test_links_and_what_they_lead_to_are_left_alone(self, tree, outside):
        folder, sub, log = tree
        self._run("cmd", "/c", "mklink", "/J", folder / "junction", outside)
        os.symlink(outside / "x.log", folder / "symlink")
        os.link(outside / "x.log", sub / "second name")
        links = service_lock.reset_private_folder(folder, self.SERVICE)
        assert {Path(link).name for link in links} == {"junction", "symlink", "second name"}
        assert service_lock.security_sddl(log) == self._rights("AI", "ID")
        service_lock.remove_private_folder(folder)
        assert not folder.exists()

    @staticmethod
    def _just_before(monkeypatch, wanted, act):
        """Runs `act` once, when the reset or the removal is about to open the file `wanted`."""
        real, waiting = service_lock.HeldObject.open, [act]

        def open_(folder, name, delete=False):
            if waiting and name == wanted:
                waiting.pop()()
            return real(folder, name, delete)
        monkeypatch.setattr(service_lock.HeldObject, "open", open_)

    @pytest.mark.parametrize("deleting", [False, True])
    def test_a_folder_swapped_for_a_junction_is_not_followed(self, tree, outside, tmp_path, monkeypatch, deleting):
        folder, sub, log = tree
        aside = tmp_path / "aside"

        def swap():
            sub.rename(aside)
            self._run("cmd", "/c", "mklink", "/J", sub, outside)
        if deleting:
            service_lock.reset_private_folder(folder, None)
            monkeypatch.setattr(service_lock, "reset_private_folder", lambda *a: [])
        self._just_before(monkeypatch, "x.log", swap)
        if deleting:
            service_lock.remove_private_folder(folder)
            assert not folder.exists()
        else:
            assert service_lock.reset_private_folder(folder, self.SERVICE) == [str(sub)]
        assert aside.exists()

    def test_a_file_that_gets_another_name_just_then_is_reset_too(self, tree, monkeypatch):
        folder, sub, log = tree
        self._run("icacls", log, "/grant", "*S-1-5-32-545:F")

        def rotate():
            log.rename(sub / "older.log")
            log.write_text("new", encoding="utf-8")
        self._just_before(monkeypatch, "x.log", rotate)
        assert service_lock.reset_private_folder(folder, self.SERVICE) == []
        for file in (log, sub / "older.log"):
            assert service_lock.security_sddl(file) == self._rights("AI", "ID")

    def test_a_program_started_meanwhile_may_not_open_any_file(self, tree, monkeypatch, may_do_at_first):
        meanwhile = []
        self._just_before(monkeypatch, "x.log", lambda: meanwhile.append(self._may_do()))
        service_lock.reset_private_folder(tree[0], self.SERVICE)
        assert meanwhile == [may_do_at_first] == [self._may_do()]
        # Nor does this thread keep it: it has no token of its own again (ERROR_NO_TOKEN).
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        assert not advapi32.OpenThreadToken(ctypes.c_void_p(-2), 0x8, True, ctypes.byref(ctypes.c_void_p()))
        assert ctypes.get_last_error() == 1008

    def test_a_file_in_use_is_reset_and_goes_once_it_is_shared_or_closed(self, tree):
        folder, sub, log = tree
        with self._held(log, share=0):
            assert service_lock.reset_private_folder(folder, self.SERVICE) == []
            assert service_lock.security_sddl(log) == self._rights("AI", "ID")
            with pytest.raises(PermissionError, match="x.log"):
                service_lock.remove_private_folder(folder)
            assert log.exists()
        # Virus scanners share what they read, and keep neither the file nor its folder.
        with self._held(log):
            service_lock.remove_private_folder(folder)
            assert not folder.exists()

    def test_a_deleted_file_that_is_still_open_somewhere_is_waited_for(self, tree):
        folder, sub, log = tree
        with ThreadPoolExecutor() as other, self._held(log):
            with self._held(log, access=0x10000) as (kernel32, handle):
                # FileDispositionInfo: deleted, but listed until the last program closes it
                assert kernel32.SetFileInformationByHandle(handle, 4, ctypes.byref(ctypes.c_ubyte(1)), 1)
            reset = other.submit(service_lock.reset_private_folder, folder, self.SERVICE)
            time.sleep(0.5)
            assert log.name in os.listdir(sub) and not reset.done()
        assert reset.result() == [] and not log.exists()
        assert service_lock.security_sddl(sub) == self._rights("AI", "OICIID")

    @pytest.mark.parametrize("deleting", [False, True])
    def test_a_program_that_never_answers_windows_holds_it_up_only_for_a_while(self, tree, monkeypatch, deleting):
        folder, sub, log = tree
        reset = service_lock.reset_private_folder
        with self._held(log, flags=0x40000000) as (kernel32, handle):       # FILE_FLAG_OVERLAPPED
            # FSCTL_REQUEST_OPLOCK: to be told, and waited for, before anybody changes the file
            ask, told = (ctypes.c_ushort * 6)(1, 12, 3, 0, 1, 0), (ctypes.c_ubyte * 24)()
            overlapped = (ctypes.c_size_t * 4)(0, 0, 0, kernel32.CreateEventW(None, True, False, None))
            assert not kernel32.DeviceIoControl(handle, 0x90240, ask, 12, told, 24,
                                                ctypes.byref(ctypes.c_ulong()), overlapped)
            assert ctypes.get_last_error() == 997                           # ERROR_IO_PENDING: granted
            monkeypatch.setattr(service_lock, "COMMAND_TIMEOUT", 1)
            started = time.monotonic()
            with pytest.raises(OSError, match="holds Windows up"):
                if deleting:
                    monkeypatch.setattr(service_lock, "reset_private_folder", lambda *a: [])
                    service_lock.remove_private_folder(folder)
                else:
                    reset(folder, self.SERVICE)
            assert time.monotonic() - started < 30 and log.exists()
        assert reset(folder, self.SERVICE) == []

    def test_read_only_long_many_and_oddly_named_files_go_too(self, tree):
        folder, sub, log = tree
        log.chmod(stat.S_IREAD)
        deep = "\\\\?\\" + os.path.join(str(folder), *["d" * 100] * 3)
        os.makedirs(deep)
        odd = [deep + "\\ends with a dot.", deep + "\\half a pair \ud800"]
        # More than Windows lists in one go.
        many = [f"\\\\?\\{sub}\\{'n' * 200} {number}" for number in range(400)]
        for name in (*odd, *many):
            with open(name, "w", encoding="utf-8"):
                pass
        assert service_lock.reset_private_folder(folder, self.SERVICE) == []
        for name in (*odd, *many):
            assert service_lock.security_sddl(name) == self._rights("AI", "ID")
        service_lock.remove_private_folder(folder)
        assert not folder.exists()


def test_a_failed_library_upgrade_is_undone_with_the_files_really_open(isolated_db, monkeypatch):
    """Renaming the copy's folder and writing into a library this process just had open is what Windows can refuse."""
    import api.__main__ as entry
    monkeypatch.setattr(isolated_db, "_running_app_version", lambda: "2.0.0")
    isolated_db.init_db()
    isolated_db.create_drama(title_en="Kept")
    monkeypatch.setattr(isolated_db, "_running_app_version", lambda: "2.1.0")

    def broken():
        isolated_db.create_drama(title_en="Half done")
        raise RuntimeError("migration broke")
    with monkeypatch.context() as m:
        m.setattr(isolated_db, "_create_account_reading_indexes", broken)
        with pytest.raises(SystemExit):
            entry._open_library(isolated_db)
    monkeypatch.setattr(isolated_db, "_running_app_version", lambda: "2.0.0")
    entry._open_library(isolated_db)
    assert [d["title_en"] for d in isolated_db.list_dramas()] == ["Kept"]


@windows_only
@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_a_backup_holds_the_media_behind_a_windows_link(isolated_db, tmp_path, kind):
    """os.walk goes into a junction by itself but not into a directory symlink."""
    from services import auto_backup_settings
    from services import library_backup_service as lbs
    did = isolated_db.create_drama(title_en="Linked")
    isolated_db.update_drama(did, audio_filename="audio.wav")
    with open(os.path.join(isolated_db.drama_dir(did), "audio.wav"), "wb") as fh:
        fh.write(b"RIFF")
    dramas, elsewhere = isolated_db.DRAMAS_DIR, tmp_path / "other drive"
    os.rename(dramas, elsewhere)
    if kind == "junction":
        subprocess.run(["cmd", "/c", "mklink", "/J", dramas, str(elsewhere)], check=True, capture_output=True)
    else:
        os.symlink(elsewhere, dramas, target_is_directory=True)
    assert auto_backup_settings.folder_refusal(str(elsewhere))   # it would hold its own copies
    report = {}
    assert lbs.write_backup_zip(str(tmp_path / "b.zip"), report=report) == []
    assert report["media"] == {"titles": 1, "missing": 0, "lacking": [], "whole": True}
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        assert zf.read(f"dramas/{did}/audio.wav") == b"RIFF"


@windows_only
def test_a_file_windows_has_locked_is_left_out_of_a_backup_and_the_rest_is_in_it(isolated_db, tmp_path):
    import msvcrt
    from services import library_backup_service as lbs
    did = isolated_db.create_drama(title_en="Locked")
    folder = isolated_db.drama_dir(did)
    for name in ("free.wav", "locked.wav"):
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(b"RIFF" * 100)
    report = {}
    with open(os.path.join(folder, "locked.wav"), "r+b") as held:
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 400)   # opening still works, reading is refused
        try:
            assert lbs.write_backup_zip(str(tmp_path / "b.zip"), report=report) == []
        finally:
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 400)
    assert "locked.wav (Locked)" in report["note"]
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        assert zf.testzip() is None
        assert [n for n in zf.namelist() if n.startswith("dramas/")] == [f"dramas/{did}/free.wav"]


@windows_only
def test_a_file_dated_before_1970_goes_into_a_backup(isolated_db, tmp_path):
    """time.localtime refuses such a date on Windows, and a zip can't hold it."""
    from services import library_backup_service as lbs
    did = isolated_db.create_drama(title_en="Old")
    path = os.path.join(isolated_db.drama_dir(did), "old.wav")
    with open(path, "wb") as fh:
        fh.write(b"RIFF")
    os.utime(path, (-86400 * 400, -86400 * 400))
    report = {}
    assert lbs.write_backup_zip(str(tmp_path / "b.zip"), report=report) == []
    assert report["note"] is None
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        assert zf.testzip() is None
        assert zf.read(f"dramas/{did}/old.wav") == b"RIFF"


@windows_only
@pytest.mark.parametrize("connected", [True, False])
def test_a_title_folder_moved_away_with_a_junction_is_restored_as_the_junction(isolated_db, tmp_path, connected):
    """mklink /J needs no special right, so this is how a folder ends up on another drive."""
    import _winapi

    from services import library_backup_restore_service as lbr
    from services import library_backup_service as lbs
    title = isolated_db.create_drama(title_en="On another drive")
    isolated_db.update_drama(title, audio_filename="source.wav")
    folder, outside = os.path.join(isolated_db.DRAMAS_DIR, str(title)), str(tmp_path / "other drive")
    os.makedirs(outside)
    with open(os.path.join(outside, "source.wav"), "wb") as f:
        f.write(b"RIFF")
    os.makedirs(isolated_db.DRAMAS_DIR, exist_ok=True)
    _winapi.CreateJunction(outside, folder)
    backup = str(tmp_path / "backup.zip")
    lbs.write_backup_zip(backup, include_media=False)
    if not connected:
        os.rename(outside, outside + " unplugged")
    with open(backup, "rb") as f:
        result = lbr.restore_backup(f, confirm=True, confirm_text="RESTORE")
    if not connected:
        os.rename(outside + " unplugged", outside)
    assert os.path.isjunction(folder)
    with open(os.path.join(folder, "source.wav"), "rb") as f:
        assert f.read() == b"RIFF"
    assert result["previous_library_kept"] is False


@windows_only
def test_a_dramas_folder_behind_a_junction_stays_linked_after_a_restore(isolated_db, tmp_path):
    import _winapi

    from services import library_backup_restore_service as lbr
    from services import library_backup_service as lbs
    title = isolated_db.create_drama(title_en="On another drive")
    isolated_db.update_drama(title, audio_filename="source.wav")
    outside = str(tmp_path / "other drive")
    os.makedirs(os.path.join(outside, str(title)))
    with open(os.path.join(outside, str(title), "source.wav"), "wb") as f:
        f.write(b"RIFF")
    if os.path.isdir(isolated_db.DRAMAS_DIR):
        os.rmdir(isolated_db.DRAMAS_DIR)
    _winapi.CreateJunction(outside, isolated_db.DRAMAS_DIR)
    backup = str(tmp_path / "backup.zip")
    lbs.write_backup_zip(backup, include_media=False)
    with open(backup, "rb") as f:
        result = lbr.restore_backup(f, confirm=True, confirm_text="RESTORE")
    assert os.path.islink(isolated_db.DRAMAS_DIR) or os.path.isjunction(isolated_db.DRAMAS_DIR)
    with open(os.path.join(isolated_db.DRAMAS_DIR, str(title), "source.wav"), "rb") as f:
        assert f.read() == b"RIFF"
    assert result["previous_library_kept"] is False
