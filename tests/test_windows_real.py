"""Windows primitives run for real (kernel32 mutexes, job objects, process handles) on the windows-scripts CI job; the rest of the suite fakes them."""
import os
import subprocess
import sys
import time
import zipfile

import pytest

from installer import setup_lock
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
    from pathlib import Path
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
    import ctypes
    from installer import service_config, service_layout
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
