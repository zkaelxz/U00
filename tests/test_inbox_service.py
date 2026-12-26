"""services/inbox_service.py: the watch folder. Uploads are real (a tiny .mp3 body); the queue is
checked through its saved document, and time is passed in so no test sleeps."""
import contextlib
import errno
import io
import os
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

import core
import db
from jobs import job_launch
from lib.errors import ConflictError, InvalidInputError
from services import inbox_service as inbox, queue_service as q, series_service
from tests.job_helpers import wait_for_job


def _restart(monkeypatch):
    """What the module keeps in memory goes, as when Baihe is started again; what is stored stays."""
    for name in ("_candidates", "_awaiting", "_unwanted", "_failed"):
        monkeypatch.setattr(inbox, name, {})
    monkeypatch.setattr(inbox, "_status", {"message": "", "folder": "", "in_use": "", "last_title_id": None,
                                           "imported": 0})
    monkeypatch.setattr(inbox, "_taken_over", False)


@pytest.fixture
def folder(isolated_db, tmp_path, monkeypatch):
    root = tmp_path / "drop"
    root.mkdir()
    _restart(monkeypatch)  # title ids start at 1 again in every test, so nothing may be left over from the last one
    return root


@pytest.fixture
def made(monkeypatch):
    """The name of each title the watch folder makes: one per try, whatever comes of it."""
    names, create = [], inbox.drama_service.create_drama

    def noted(**fields):
        names.append(fields["title_en"])
        return create(**fields)
    monkeypatch.setattr(inbox.drama_service, "create_drama", noted)
    return names


def _on(folder, **kw):
    args = dict(on=True, path=str(folder), source_language="ja", series_id=None, move=False)
    args.update(kw)
    return inbox.configure(**args)


def _scan_until_started(now0=1000.0):
    """Two passes STABLE_SECONDS apart, then wait for the import thread."""
    inbox.scan(now0)
    inbox.scan(now0 + inbox.STABLE_SECONDS + 1)
    if inbox._worker is not None:
        inbox._worker.join(10)


def _scan(now):
    """One pass, waiting for the import it started, if any: right after the pass there is no title either way."""
    inbox.scan(now)
    if inbox._worker is not None:
        inbox._worker.join(10)


def _drop(folder, name="ep1.mp3", body=b"abc" * 100):
    path = folder / name
    path.write_bytes(body)
    return path


def _titles():
    return db.list_dramas()


def _stored_size(title):
    return os.path.getsize(os.path.join(db.drama_dir(title["id"]), title["audio_filename"]))


def _message():
    return inbox.get_state()["message"]


def _free_space(monkeypatch, free):
    monkeypatch.setattr(inbox.media_upload_service.shutil, "disk_usage", lambda path: SimpleNamespace(free=free))


def _database_locked(*args, **kw):
    raise sqlite3.OperationalError("database is locked")


def _no_sound(cmd):
    return subprocess.CalledProcessError(1, cmd, stderr=b"Output file does not contain any stream")


def _no_ffmpeg(cmd):
    return FileNotFoundError(2, "No such file or directory", cmd[0])


def _ffmpeg(monkeypatch, error=None, first=lambda: None):
    """Stands in for the ffmpeg run that takes the audio out of a dropped video: writes it, or raises `error`."""
    def run(job_id, cmd, **kw):
        first()
        with open(cmd[-1], "wb") as fh:
            fh.write(b"fLaC")
        if error is not None:
            raise error(cmd)
    monkeypatch.setattr(inbox.background_jobs, "run_cancellable", run)


def _scan_after_extraction(now):
    """One pass once the audio extractions under way have ended: a pass is what notices their end."""
    for title in _titles():
        wait_for_job(f"extract_audio_{title['id']}", missing_ok=True)
    _scan(now)


def _in_use(path):
    """What opening a file does on Windows while another program is writing it."""
    exc = PermissionError(13, "The process cannot access the file because it is being used by another process", path)
    exc.winerror = 32
    raise exc


def test_off_by_default_imports_nothing(folder):
    _drop(folder)
    _scan_until_started()
    assert _titles() == []


def test_stable_file_becomes_title_and_a_transcribe_item(folder):
    _on(folder)
    _drop(folder)
    _scan_until_started()
    titles = _titles()
    assert [t["title_en"] for t in titles] == ["ep1"]
    items = q._load()["items"]
    assert [(i["drama_id"], i["step"]) for i in items] == [(titles[0]["id"], "transcribe")]
    assert (folder / "ep1.mp3").exists()   # the original is left alone


def test_file_still_changing_is_not_taken(folder):
    _on(folder)
    path = _drop(folder)
    inbox.scan(1000.0)
    path.write_bytes(b"abc" * 200)   # still being copied
    inbox.scan(1000.0 + inbox.STABLE_SECONDS + 1)
    assert _titles() == []


def test_unreadable_file_is_left_for_later(folder, monkeypatch):
    _on(folder)
    _drop(folder)
    monkeypatch.setattr(inbox, "_openable", lambda path: False)
    _scan_until_started()
    assert _titles() == []


def test_same_file_is_not_imported_twice(folder):
    _on(folder)
    _drop(folder)
    _scan_until_started()
    inbox.scan(5000.0)
    inbox.scan(5000.0 + inbox.STABLE_SECONDS + 1)
    assert len(_titles()) == 1


def test_an_added_file_copied_in_again_is_the_same_episode(folder):
    _on(folder)
    path = _drop(folder)
    _scan_until_started()
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9))
    _scan_until_started(5000.0)
    assert len(_titles()) == 1
    assert inbox.get_state()["message"] == 'Added "ep1".'   # not tried again and refused as a copy


def test_an_import_that_ends_just_as_a_pass_starts_is_not_started_again(folder, monkeypatch):
    _on(folder)
    _drop(folder)
    end_import = threading.Event()
    upload, tidy = inbox.media_upload_service.upload_media, inbox._finish_extractions

    def slow_upload(*args):
        end_import.wait(10)
        return upload(*args)

    def import_ends_meanwhile(cfg):
        end_import.set()
        inbox._worker.join(10)
        tidy(cfg)
    monkeypatch.setattr(inbox.media_upload_service, "upload_media", slow_upload)
    inbox.scan(1000.0)
    inbox.scan(1000.0 + inbox.STABLE_SECONDS + 1)
    with monkeypatch.context() as m:
        m.setattr(inbox, "_finish_extractions", import_ends_meanwhile)
        _scan(1030.0)
    assert len(_titles()) == 1 and inbox.get_state()["message"] == 'Added "ep1".'


def test_symlink_hidden_and_other_files_are_ignored(folder, tmp_path):
    _on(folder)
    outside = tmp_path / "secret.mp3"
    outside.write_bytes(b"x" * 50)
    try:
        os.symlink(outside, folder / "link.mp3")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    _drop(folder, ".hidden.mp3")
    _drop(folder, "notes.txt")
    _scan_until_started()
    assert _titles() == []


def test_nas_and_system_junk_beside_a_real_file_is_left_out(folder):
    _on(folder)
    _drop(folder)
    for name in ("@eaDir", "#recycle", "@Recycle", "#snapshot", ".@__thumb", ".hidden"):
        (folder / name).mkdir()
        _drop(folder / name, "old.mp3")
    for name in ("._ep1.mp3", ".DS_Store", "Thumbs.db", "desktop.ini"):
        _drop(folder, name)
    for now in (1000.0, 2000.0, 3000.0):   # one file is added per pass
        _scan_until_started(now)
    assert [t["title_en"] for t in _titles()] == ["ep1"]


def test_a_growing_file_waits_and_is_then_added_whole_and_once(folder):
    _on(folder)
    path = _drop(folder)
    written = path.stat().st_mtime_ns
    for now in (1000.0, 1030.0, 1060.0):   # further apart than STABLE_SECONDS, so only the growth holds it back
        _scan(now)
        with path.open("ab") as fh:
            fh.write(b"abc" * 100)
        os.utime(path, ns=(0, written))   # Windows may move the time only once the writer is done
    _scan(1090.0)
    assert _titles() == [] and inbox._read()["seen"] == []
    for now in (2000.0, 3000.0):
        _scan_until_started(now)
    [title] = _titles()
    assert _stored_size(title) == path.stat().st_size == 1200


def test_a_file_already_at_full_size_waits_while_its_time_still_moves(folder):
    _on(folder)
    path = _drop(folder)
    for n in range(4):
        os.utime(path, ns=(0, 10**18 + n * 10**9))
        _scan(1000.0 + n * (inbox.STABLE_SECONDS + 1))
    assert _titles() == []


def test_a_growing_file_waits_when_the_folder_listing_still_shows_its_old_size(folder, monkeypatch):
    _on(folder)
    path = _drop(folder)

    class Listed:
        """A Windows folder listing: size and time as they were when the writer opened the file."""
        def __init__(self, entry):
            self.name, self.old = entry.name, entry.stat()

        def is_symlink(self):
            return False

        def is_file(self, follow_symlinks=True):
            return True

        def stat(self, follow_symlinks=True):
            return self.old

    with os.scandir(folder) as it:
        listing = [Listed(entry) for entry in it]
    with monkeypatch.context() as m:
        m.setattr(inbox.os, "scandir", lambda root: listing)
        _scan(1000.0)
        path.write_bytes(b"abc" * 200)
        _scan(1000.0 + inbox.STABLE_SECONDS + 1)
    assert _titles() == [] and inbox.get_state()["message"] == ""   # left alone, not tried and failed


def test_a_file_in_use_is_tried_again_and_added_once_it_is_let_go(folder, monkeypatch):
    _on(folder)
    _drop(folder)
    with monkeypatch.context() as m:
        m.setattr(inbox.file_lock, "open_without_writers", _in_use)
        for now in (1000.0, 2000.0):
            _scan_until_started(now)
        assert _titles() == [] and inbox._read()["seen"] == []
        assert inbox.get_state()["message"].startswith('"ep1.mp3" is still open in another program')
    _scan(3000.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"]
    assert inbox.get_state()["message"] == 'Added "ep1".'


def test_the_word_about_a_file_in_use_goes_when_the_file_does(folder, monkeypatch):
    _on(folder)
    _drop(folder)
    _scan_until_started()
    path = _drop(folder, "ep2.mp3", b"xyz" * 100)
    monkeypatch.setattr(inbox.file_lock, "open_without_writers", _in_use)
    _scan_until_started(2000.0)
    assert inbox.get_state()["message"].startswith('"ep2.mp3" is still open')
    path.unlink()
    _scan(3000.0)
    assert inbox.get_state()["message"] == 'Added "ep1".'   # the last event again


def test_the_card_keeps_naming_a_file_in_use_while_a_pass_is_under_way(folder, monkeypatch):
    """A pass over a slow share takes a while, and the card can ask at any moment of it."""
    _on(folder)
    _drop(folder)
    shown = []

    def in_use(path):
        shown.append(inbox.get_state()["message"])
        return _in_use(path)
    monkeypatch.setattr(inbox.file_lock, "open_without_writers", in_use)
    _scan_until_started()
    _scan(2000.0)
    assert shown[0] == "" and shown[1].startswith('"ep1.mp3" is still open')


def test_a_file_in_use_does_not_hide_that_the_folder_itself_is_out_of_reach(folder, monkeypatch):
    _on(folder)
    _drop(folder)
    monkeypatch.setattr(inbox.file_lock, "open_without_writers", _in_use)
    _scan_until_started()
    with monkeypatch.context() as m:
        m.setattr(inbox.os, "scandir", _in_use)
        _scan(2000.0)
    assert inbox.get_state()["message"].startswith("The watch folder can't be read")
    _scan(3000.0)
    assert inbox.get_state()["message"].startswith('"ep1.mp3" is still open')
    folder.rename(folder.with_name("elsewhere"))
    _scan(4000.0)
    assert inbox.get_state()["message"] == "The watch folder is missing."


def test_a_pass_that_ends_after_the_watch_is_turned_off_leaves_no_word_about_a_file(folder, monkeypatch):
    _on(folder)
    _drop(folder)

    def turned_off_meanwhile(path):
        inbox.configure(False, str(folder), "ja", None, False)
        return _in_use(path)
    monkeypatch.setattr(inbox.file_lock, "open_without_writers", turned_off_meanwhile)
    _scan_until_started()
    assert inbox.get_state()["message"] == ""


def test_a_file_locked_just_before_the_copy_leaves_no_title_and_is_tried_again(folder, monkeypatch, caplog):
    _on(folder)
    _drop(folder, name="moonlit_example_garden_01.mp3")
    with monkeypatch.context() as m, caplog.at_level("WARNING", logger=inbox.__name__):
        m.setattr(inbox, "open", lambda path, mode: _in_use(path), raising=False)
        _scan_until_started()
    assert _titles() == [] and inbox._read()["seen"] == []
    assert inbox.get_state()["message"].endswith("It will be tried again.")
    # The file's name is the title's, and app.log goes into Send logs.
    assert "being used by another process" in caplog.text
    assert "moonlit_example_garden" not in caplog.text and str(folder) not in caplog.text
    _scan_until_started(2000.0)
    assert [t["title_en"] for t in _titles()] == ["moonlit_example_garden_01"]


def test_a_copy_that_goes_on_while_the_file_is_added_is_dropped_and_added_whole_later(folder, monkeypatch):
    _on(folder)
    path = _drop(folder)
    upload = inbox.media_upload_service.upload_media

    def upload_while_it_grows(drama_id, name, fh):
        with path.open("ab") as writer:
            writer.write(b"abc" * 100)
        return upload(drama_id, name, fh)
    with monkeypatch.context() as m:
        m.setattr(inbox.media_upload_service, "upload_media", upload_while_it_grows)
        _scan_until_started()
    assert _titles() == [] and inbox._read()["seen"] == []
    assert os.listdir(db.DRAMAS_DIR) == []   # nor is part of it left behind
    _scan_until_started(2000.0)
    [title] = _titles()
    assert _stored_size(title) == 600


def test_a_file_being_written_again_when_the_copy_ends_is_dropped_and_added_later(folder, monkeypatch):
    """On Windows neither its size nor its time need have moved yet."""
    _on(folder)
    _drop(folder)
    opened = []

    def in_use_from_the_second_time_on(path):
        opened.append(path)
        return open(path, "rb") if len(opened) == 1 else _in_use(path)
    with monkeypatch.context() as m:
        m.setattr(inbox.file_lock, "open_without_writers", in_use_from_the_second_time_on)
        _scan_until_started()
    assert len(opened) == 2 and _titles() == [] and inbox._read()["seen"] == []
    _scan_until_started(2000.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"]


def test_a_refused_file_gets_another_look_only_after_it_changes(folder, monkeypatch):
    """A half-written copy can already have its full size, so the size alone can't say it has been seen."""
    _on(folder)
    path = _drop(folder)
    refusals = []

    def refuse(staged):
        refusals.append(staged)
        raise InvalidInputError("This file has no audio in it.")
    with monkeypatch.context() as m:
        m.setattr(inbox.media_upload_service, "refuse_unreadable_audio", refuse)
        for now in (1000.0, 2000.0):
            _scan_until_started(now)
    assert _titles() == [] and len(refusals) == 1
    path.write_bytes(b"xyz" * 100)
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9))
    _scan_until_started(3000.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"]


def test_files_already_added_cost_a_later_pass_nothing_but_the_listing(folder, monkeypatch):
    """On a network share each look at a file is a round trip, and the scan runs every few seconds."""
    _on(folder)
    _drop(folder)
    _scan_until_started()
    looked_at = []
    for name in ("plain_file_in", "_mark", "_openable"):
        monkeypatch.setattr(inbox, name, lambda *args: looked_at.append(args))
    for now in (2000.0, 3000.0):
        _scan_until_started(now)
    assert looked_at == [] and len(_titles()) == 1


def test_subfolder_files_are_not_read(folder):
    _on(folder)
    sub = folder / "inner"
    sub.mkdir()
    _drop(sub)
    _scan_until_started()
    assert _titles() == []


def test_move_puts_the_original_in_done(folder):
    _on(folder, move=True)
    _drop(folder)
    _scan_until_started()
    assert not (folder / "ep1.mp3").exists()
    assert (folder / inbox.DONE_FOLDER / "ep1.mp3").exists()


def test_a_failed_move_logs_no_file_name(folder, monkeypatch, caplog):
    def refuse(root, name, path):
        raise PermissionError(13, "Permission denied", path)
    monkeypatch.setattr(inbox, "_move_to_done", refuse)
    _on(folder, move=True)
    _drop(folder, name="moonlit_example_garden_01.mp3")
    with caplog.at_level("WARNING", logger=inbox.__name__):
        _scan_until_started()
    assert "a .mp3 file (300 bytes)" in caplog.text and "Permission denied" in caplog.text
    assert "moonlit_example_garden" not in caplog.text and str(folder) not in caplog.text


def test_an_original_that_cannot_be_renamed_into_done_is_not_copied_there(folder, monkeypatch):
    """A copy of a large video would hold up the job queue, whose thread moves it."""
    _on(folder, move=True)
    path = _drop(folder)
    rename = os.rename

    def refuse(source, target):
        if source == str(path):
            raise PermissionError(13, "Permission denied", source)
        return rename(source, target)
    monkeypatch.setattr(inbox.os, "rename", refuse)
    _scan_until_started()
    assert path.exists() and os.listdir(folder / inbox.DONE_FOLDER) == []
    assert _message() == 'Added "ep1". Its file could not be moved to Done.'


def test_a_file_that_could_not_be_queued_still_counts_as_added(folder, made, monkeypatch):
    monkeypatch.setattr(q, "add_item", _database_locked)
    _on(folder)
    _drop(folder)
    for now in (1000.0, 5000.0):
        _scan_until_started(now)
    assert made == ["ep1"] and inbox.get_state()["imported"] == 1
    assert _message() == "Title 1 was added but could not be queued: Baihe could not save the queue."


def test_series_mode_adds_to_the_series_and_queues_nothing_itself(folder):
    sid = db.get_or_create_series("Show")
    _on(folder, series_id=sid)
    _drop(folder)
    _scan_until_started()
    assert [t["series_id"] for t in _titles()] == [sid]
    assert q._load()["items"] == []


def test_configure_refuses_bad_input(folder, tmp_path):
    with pytest.raises(InvalidInputError):
        _on(tmp_path / "missing")
    with pytest.raises(InvalidInputError):
        _on(folder, source_language="en")
    with pytest.raises(InvalidInputError):
        _on(folder, series_id=999)
    with pytest.raises(InvalidInputError):
        _on(db.LIBRARY_DIR)


def test_state_never_returns_the_path(folder):
    state = _on(folder)
    assert state["folder_set"] and state["folder_name"] == "drop"
    assert str(folder) not in repr(state)


def test_routes_are_pc_only_and_never_return_the_path(folder):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    from tests.api_helpers import loopback_client
    app = create_app(ApiSettings(auth_mode="off", serve_frontend=False))
    c = loopback_client(app)
    body = {"on": True, "path": str(folder), "source_language": "ko", "series_id": None, "move": False}
    saved = c.post("/api/inbox", json=body).json()
    assert saved["on"] is True and saved["source_language"] == "ko" and saved["folder_name"] == "drop"
    assert str(folder) not in c.get("/api/inbox").text
    assert c.post("/api/inbox", json={**body, "path": "/nope/missing"}).status_code == 422
    remote = TestClient(create_app(ApiSettings(auth_mode="on", serve_frontend=False)),
                        base_url="https://baihe.example.com", raise_server_exceptions=False)
    assert remote.get("/api/inbox").status_code in (401, 403)


def test_a_full_disk_holds_a_file_up_only_until_there_is_room(folder, made, monkeypatch):
    _on(folder)
    _drop(folder)
    with monkeypatch.context() as m:
        _free_space(m, 0)
        _scan_until_started()   # tried at 1021
    waiting = _message()
    assert _titles() == []
    assert waiting.startswith('"ep1.mp3" was not added: There is not enough free disk space')
    assert waiting.endswith("It will be tried again.")
    for now in (1030.0, 1060.0, 1020.0 + inbox.RETRY_SECONDS):   # there is room by now
        _scan(now)
    assert made == ["ep1"] and _message() == waiting   # not on every pass, and the card goes on saying why
    _scan_until_started(1021.0 + inbox.RETRY_SECONDS)
    assert [t["title_en"] for t in _titles()] == ["ep1"]
    assert _message() == 'Added "ep1".'


def test_a_waiting_file_that_changes_is_looked_at_again_at_once(folder, made, monkeypatch):
    """Mostly a copy that had only stalled: it is whole soon after, and nothing is wrong with it."""
    _on(folder)
    path = _drop(folder)
    with monkeypatch.context() as m:
        _free_space(m, 0)
        _scan_until_started()
    path.write_bytes(b"xyz" * 100)
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9))
    _scan_until_started(1030.0)
    assert made == ["ep1", "ep1"] and _message() == 'Added "ep1".'


def test_a_file_that_goes_on_failing_is_tried_less_and_less_often(folder, made, monkeypatch):
    """A try can be a whole copy of a large video over a slow share."""
    _on(folder)
    _drop(folder)
    _free_space(monkeypatch, 0)
    tried = []
    for minute in range(205):
        before = len(made)
        _scan(minute * 60.0)
        tried += [minute] * (len(made) - before)
    # Each wait, and the minute until the pass after it has found the file still unchanged.
    assert [b - a for a, b in zip(tried, tried[1:])] == [5 + 1, 10 + 1, 20 + 1, 40 + 1, 60 + 1, 60 + 1]
    assert _titles() == []


def test_a_waiting_file_is_not_taken_for_a_refused_one_when_the_settings_are_saved_during_a_pass(
        folder, made, monkeypatch):
    _on(folder)
    _drop(folder, "a.mp3")
    with monkeypatch.context() as m:
        _free_space(m, 0)
        _scan_until_started()
    _drop(folder, "b.mp3", b"xyz" * 100)
    _scan(1030.0)
    openable = inbox._openable

    def saved_meanwhile(path):
        monkeypatch.setattr(inbox, "_openable", openable)   # once: the copy asks this too
        _on(folder)
        return True
    monkeypatch.setattr(inbox, "_openable", saved_meanwhile)
    _scan(1055.0)
    assert _message() == 'Added "b".'
    for now in (1060.0, 1085.0):   # "a" at once, since the settings were saved
        _scan(now)
    assert made == ["a", "b", "a"] and _message() == 'Added "a".'


@pytest.mark.parametrize("part_stays", [False, True])
def test_a_copy_that_breaks_off_waits_like_any_other_failure(folder, made, monkeypatch, part_stays):
    """Every try copies the file up to there again."""
    def connection_lost(self, size=-1):
        raise OSError(errno.EIO, "The network connection was lost")
    _on(folder)
    _drop(folder)
    with monkeypatch.context() as m:
        m.setattr(inbox._SettledFile, "read", connection_lost)
        if part_stays:
            m.setattr(inbox.media_upload_service.os, "remove", _held_by_a_virus_scanner)
        for now in (1000.0, 1050.0, 1100.0):
            _scan_until_started(now)
    assert made == ["ep1"] and _titles() == []
    assert _message() == '"ep1.mp3" was not added: It could not be read or saved. It will be tried again.'
    _scan_until_started(1021.0 + inbox.RETRY_SECONDS)
    assert made == ["ep1", "ep1"] and _message() == 'Added "ep1".'


def test_no_copy_starts_during_a_stop(folder, made, monkeypatch):
    """The end of the process would cut it off, and its title would stay."""
    _on(folder)
    _drop(folder)
    with monkeypatch.context() as m:
        m.setattr(job_launch, "_stopping", True)
        _scan_until_started()
    assert made == []
    _scan_until_started(2000.0)
    assert made == ["ep1"]


def test_the_wait_starts_when_a_try_ends_however_long_it_took(folder, made, monkeypatch):
    copied = threading.Event()

    def slow_and_refused(*args):
        copied.wait(10)
        raise ConflictError("Another upload is in progress for this title.")
    monkeypatch.setattr(inbox.media_upload_service, "upload_media", slow_and_refused)
    _on(folder)
    _drop(folder)
    for now in (1000.0, 1021.0, 5000.0):   # still copying at 5000
        inbox.scan(now)
    copied.set()
    inbox._worker.join(10)
    for now in (5030.0, 5060.0, 5000.0 + inbox.RETRY_SECONDS - 1):
        _scan(now)
    assert made == ["ep1"]
    _scan_until_started(5000.0 + inbox.RETRY_SECONDS)
    assert made == ["ep1", "ep1"]


def _held_by_a_virus_scanner(*args):
    raise PermissionError(13, "Permission denied")


@pytest.mark.parametrize("module, name, refuse", [
    (db, "update_drama", _database_locked),
    (inbox.media_upload_service, "_move_no_clobber", _held_by_a_virus_scanner),
])
def test_a_file_that_could_not_be_put_in_place_is_tried_again(folder, monkeypatch, module, name, refuse):
    _on(folder)
    _drop(folder)
    with monkeypatch.context() as m:
        m.setattr(module, name, refuse)
        _scan_until_started()
    assert _titles() == []
    # Not in the upload's own words, which speak of a copy kept in the title that is gone.
    assert _message() == '"ep1.mp3" was not added: Baihe could not put it in the library. It will be tried again.'
    _scan_until_started(1021.0 + inbox.RETRY_SECONDS)
    assert [t["title_en"] for t in _titles()] == ["ep1"] and _message() == 'Added "ep1".'


def test_a_file_dropped_during_a_restore_is_added_after_it_and_leaves_no_second_title(folder, made, monkeypatch):
    """Nothing is copied into a library that is about to be moved aside."""
    _ffmpeg(monkeypatch)
    _on(folder)
    _drop(folder, "ep1.mkv")
    assert job_launch.acquire_exclusive("Library restore", replaces_library=True)
    for now in (1000.0, 5000.0, 10000.0):
        _scan_until_started(now)
    assert made == [] and _titles() == [] and _message() == ""
    job_launch.release_exclusive()
    _scan_until_started(20000.0)
    _scan_after_extraction(20060.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"] and _message() == 'Added "ep1".'


def test_an_import_whose_pass_came_just_before_a_restore_leaves_the_library_alone(folder, made, monkeypatch):
    _on(folder)
    _drop(folder)
    inbox.scan(1000.0)
    start = inbox.threading.Thread.start

    def restore_first(thread):
        assert job_launch.acquire_exclusive("Library restore", replaces_library=True)
        start(thread)
    monkeypatch.setattr(inbox.threading.Thread, "start", restore_first)
    inbox.scan(1021.0)
    inbox._worker.join(10)
    job_launch.release_exclusive()
    assert made == [] and _titles() == [] and _message() == ""
    monkeypatch.undo()
    _scan_until_started(2000.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"]


def test_a_refused_file_is_still_named_after_a_restart(folder, made, monkeypatch):
    _ffmpeg(monkeypatch, _no_sound)
    _on(folder)
    _drop(folder, "a.mp3")
    _drop(folder, "b.mkv", b"xyz" * 100)
    for now in (1000.0, 1021.0, 1026.0):   # one file per pass
        _scan(now)
    _scan_after_extraction(1030.0)
    assert _message() == '"b.mkv" was not added: Could not read audio from that video file. Added "a".'
    _restart(monkeypatch)
    for now in (2000.0, 5000.0):
        _scan_until_started(now)
    assert made == ["a", "b"]
    assert _message() == '"b.mkv" was not added when it was last tried, and it has not changed since.'


@pytest.mark.parametrize("name, body, why", [
    ("copy.mp3", b"abc" * 100, "exact file"),   # ep1.mp3 under another name
    ("long.mp3", b"xyz" * 1000, "larger than"),
])
def test_a_file_refused_for_itself_is_not_tried_again(folder, made, monkeypatch, name, body, why):
    monkeypatch.setenv("BAIHE_MAX_UPLOAD_MB", "0.001")
    _on(folder)
    _drop(folder)
    _scan_until_started()
    _drop(folder, name, body)
    for now in (2000.0, 10000.0, 20000.0):
        _scan_until_started(now)
    assert made == ["ep1", name[:-4]] and [t["title_en"] for t in _titles()] == ["ep1"]
    assert _message().startswith(f'"{name}" was not added: ') and why in _message()
    assert "tried again" not in _message()


def test_the_card_goes_on_naming_a_file_that_was_not_added_while_others_are(folder, monkeypatch):
    _on(folder)
    upload = inbox.media_upload_service.upload_media
    refusals = {"a.mp3": InvalidInputError("This file has no audio in it."),
                "b.mp3": ConflictError("Another upload is in progress for this title.")}

    def some_refused(drama_id, name, fh):
        if name in refusals:
            raise refusals[name]
        return upload(drama_id, name, fh)
    monkeypatch.setattr(inbox.media_upload_service, "upload_media", some_refused)
    paths = [_drop(folder, name, name.encode() * 50) for name in ("a.mp3", "b.mp3", "c.mp3")]
    for now in (1000.0, 1021.0, 1026.0, 1031.0):   # one file per pass
        _scan(now)
    waits = '"b.mp3" was not added: Another upload is in progress for this title. It will be tried again.'
    assert _message() == f'{waits} In all, 2 files were not added. Added "c".'
    paths[1].unlink()
    _scan(1036.0)
    assert _message() == '"a.mp3" was not added: This file has no audio in it. Added "c".'
    paths[0].unlink()
    _scan(1041.0)
    assert _message() == 'Added "c".'


@pytest.mark.parametrize("move", [False, True])
def test_a_video_counts_as_added_once_its_audio_is_out(folder, made, monkeypatch, move):
    audio_is_out = threading.Event()
    _ffmpeg(monkeypatch, first=lambda: audio_is_out.wait(10))
    _on(folder, move=move)
    path = _drop(folder, "ep1.mkv")
    _scan_until_started()
    for now in (2000.0, 3000.0):   # still at it
        _scan(now)
    state = inbox.get_state()
    assert (state["message"], state["imported"]) == ("", 0) and path.exists()
    assert q._load()["items"] == []
    audio_is_out.set()
    for now in (4000.0, 5000.0, 6000.0):
        _scan_after_extraction(now)
    [title] = _titles()
    state = inbox.get_state()
    assert (state["message"], state["imported"], state["last_title_id"]) == ('Added "ep1".', 1, title["id"])
    assert made == ["ep1"]
    assert [(i["drama_id"], i["step"]) for i in q._load()["items"]] == [(title["id"], "transcribe")]
    assert path.exists() is not move and (folder / inbox.DONE_FOLDER / "ep1.mkv").exists() is move


def test_a_video_without_readable_audio_is_reported_and_leaves_no_title(folder, made, monkeypatch):
    _on(folder, move=True)
    path = _drop(folder, "ep1.mkv")
    with monkeypatch.context() as m:
        _ffmpeg(m, _no_sound)
        _scan_until_started()
        _scan_after_extraction(1030.0)
    assert _titles() == [] and os.listdir(db.DRAMAS_DIR) == [] and q._load()["items"] == []
    assert path.read_bytes() == b"abc" * 100 and not (folder / inbox.DONE_FOLDER).exists()
    state = inbox.get_state()
    assert state["message"] == '"ep1.mkv" was not added: Could not read audio from that video file.'
    assert state["imported"] == 0 and state["last_title_id"] is None
    _ffmpeg(monkeypatch)
    for now in (5000.0, 10000.0):
        _scan_until_started(now)
    assert made == ["ep1"]
    path.write_bytes(b"xyz" * 100)
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9))
    _scan_until_started(20000.0)
    _scan_after_extraction(20030.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"] and _message() == 'Added "ep1".'


def _ffmpeg_is_missing(monkeypatch):
    _ffmpeg(monkeypatch, _no_ffmpeg)


def _the_database_is_locked(monkeypatch):
    _ffmpeg(monkeypatch)
    monkeypatch.setattr(db, "update_drama", _database_locked)


def _the_disk_fills_up_meanwhile(monkeypatch):
    """ffmpeg fails as it does for a file without sound, and there is room again once its part of a file is gone."""
    _ffmpeg(monkeypatch, _no_sound)

    def usage(folder):
        return SimpleNamespace(free=0 if os.path.exists(os.path.join(folder, ".audio.extract.flac")) else 10**12)
    monkeypatch.setattr(inbox.media_upload_service.shutil, "disk_usage", usage)


@pytest.mark.parametrize("held_up, why", [
    (_ffmpeg_is_missing, "ffmpeg is not installed or not on PATH."),
    (_the_database_is_locked, "Baihe could not put it in the library."),
    (_the_disk_fills_up_meanwhile, "Baihe could not put it in the library."),
])
def test_a_video_held_up_by_something_that_passes_is_tried_again(folder, made, monkeypatch, held_up, why):
    _on(folder)
    _drop(folder, "ep1.mkv")
    with monkeypatch.context() as m:
        held_up(m)
        _scan_until_started()
        _scan_after_extraction(1030.0)
    assert _titles() == []
    assert _message() == f'"ep1.mkv" was not added: {why} It will be tried again.'
    _ffmpeg(monkeypatch)
    _scan(1060.0)
    assert made == ["ep1"]
    _scan_until_started(1030.0 + inbox.RETRY_SECONDS)
    _scan_after_extraction(2000.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"] and _message() == 'Added "ep1".'


@pytest.mark.parametrize("ended, can_pass", [
    (1, False),
    (183, False),           # invalid data
    (234, False),           # no sound in it
    (0xFFFFFFEA, False),    # the same on Windows
    (255, True),            # told to stop
    (-9, True),             # killed
    (0xC0000005, True),     # crashed, on Windows
    (None, True),           # took too long: the PC may have slept meanwhile
])
def test_only_an_error_of_ffmpegs_own_is_held_against_the_video(folder, monkeypatch, ended, can_pass):
    _ffmpeg(monkeypatch, lambda cmd: subprocess.TimeoutExpired(cmd, 1) if ended is None
            else subprocess.CalledProcessError(ended, cmd))
    _on(folder)
    _drop(folder, "ep1.mkv")
    _scan_until_started()
    _scan_after_extraction(1030.0)
    assert _titles() == []
    assert _message().endswith("It will be tried again.") is can_pass
    assert ("Could not read audio" in _message()) is not can_pass


@pytest.mark.parametrize("stopping", [False, True])
def test_an_extraction_someone_cancelled_stays_cancelled_but_not_one_the_stop_cut_off(
        folder, made, monkeypatch, stopping):
    def until_cancelled(job_id, cmd, **kw):
        while not inbox.background_jobs.is_cancel_requested(job_id):
            time.sleep(0.01)
        raise inbox.background_jobs.JobCancelled(job_id)
    _on(folder)
    _drop(folder, "ep1.mkv")
    with monkeypatch.context() as m:
        m.setattr(inbox.background_jobs, "run_cancellable", until_cancelled)
        _scan_until_started()
        m.setattr(job_launch, "_stopping", stopping)
        inbox.background_jobs.request_cancel(f"extract_audio_{_titles()[0]['id']}")
        _scan_after_extraction(1030.0)
    assert _titles() == []
    assert ("Its audio extraction was cancelled." in _message()) is not stopping
    _ffmpeg(monkeypatch)
    _scan_until_started(5000.0)
    assert made == ["ep1"] * (2 if stopping else 1)


def _deleted(path, monkeypatch):
    path.unlink()


def _deleted_but_still_shown(path, monkeypatch):
    """As Windows does for some seconds with a file on a network share."""
    mark = inbox._mark(path)
    path.unlink()
    monkeypatch.setattr(inbox, "_mark", lambda _path: mark)


def _replaced(path, monkeypatch):
    path.write_bytes(b"a newer version")


@pytest.mark.parametrize("since", [_deleted, _deleted_but_still_shown, _replaced])
def test_a_title_that_holds_the_only_copy_of_a_video_is_kept(folder, monkeypatch, since):
    _on(folder)
    path = _drop(folder, "ep1.mkv")
    _ffmpeg(monkeypatch, _no_sound, first=lambda: since(path, monkeypatch))
    _scan_until_started()
    _scan_after_extraction(1030.0)
    [title] = _titles()
    kept = os.path.join(db.drama_dir(title["id"]), "kept_media")
    [copy] = os.listdir(kept)
    with open(os.path.join(kept, copy), "rb") as fh:
        assert fh.read() == b"abc" * 100
    assert _message() == ('"ep1.mkv" was not added, but the title "ep1" was kept: '
                          'its folder has the only copy of the file.')


def _write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


@pytest.mark.parametrize("edit", [
    lambda drama_id: db.update_drama(drama_id, summary="Typed in while the audio was still being taken out."),
    lambda drama_id: db.save_lines(drama_id, [core.Line(idx=0, start=0.0, end=1.0, zh="A pasted line")]),
    lambda drama_id: db.save_personal_notes(drama_id, "Recommended by Alex Example."),
    lambda drama_id: _write(os.path.join(db.drama_dir(drama_id), "raw_novel_context.txt"), "The pasted novel."),
])
def test_a_title_someone_has_worked_on_is_kept(folder, monkeypatch, edit):
    edited = threading.Event()
    _on(folder)
    _drop(folder, "ep1.mkv")
    _ffmpeg(monkeypatch, _no_sound, first=lambda: edited.wait(10))
    _scan_until_started()
    edit(_titles()[0]["id"])
    edited.set()
    _scan_after_extraction(1030.0)
    assert len(_titles()) == 1
    assert _message().endswith('but the title "ep1" was kept: it has been edited.')


def test_a_title_someone_uploads_into_while_it_waits_to_be_deleted_is_kept(folder, monkeypatch):
    _ffmpeg(monkeypatch, _no_sound)
    _on(folder)
    _drop(folder, "ep1.mkv")
    _scan_until_started()
    wait_for_job("extract_audio_1")
    assert job_launch.acquire_exclusive("backup")   # the title can't be deleted yet
    _scan(1030.0)
    job_launch.release_exclusive()
    [title] = _titles()
    inbox.media_upload_service.upload_media(title["id"], "mine.mkv", io.BytesIO(b"my own cut"))
    _scan_after_extraction(1040.0)
    assert len(_titles()) == 1 and _message().endswith('but the title "ep1" was kept: it has been edited.')
    kept = os.path.join(db.drama_dir(title["id"]), "kept_media")
    assert sorted(os.path.getsize(os.path.join(kept, name)) for name in os.listdir(kept)) == [10, 300]


def test_something_put_into_the_title_just_before_it_is_deleted_keeps_it(folder, monkeypatch):
    def edited_meanwhile(taken):
        db.save_personal_notes(taken.title["id"], "Recommended by Alex Example.")
        return True
    _ffmpeg(monkeypatch, _no_sound)
    monkeypatch.setattr(inbox, "_still_there", edited_meanwhile)
    _on(folder)
    _drop(folder, "ep1.mkv")
    _scan_until_started()
    for now in (1030.0, 1035.0):
        _scan_after_extraction(now)
    assert len(_titles()) == 1 and _message().endswith('but the title "ep1" was kept: it has been edited.')


def test_a_video_is_settled_although_the_watch_was_turned_off_meanwhile(folder, monkeypatch):
    _ffmpeg(monkeypatch, _no_ffmpeg)
    _on(folder)
    _drop(folder, "ep1.mkv")
    _scan_until_started()
    _on(folder, on=False)
    _scan_after_extraction(2000.0)
    assert _titles() == []
    assert _message() == '"ep1.mkv" was not added: ffmpeg is not installed or not on PATH.'   # nor promised another try


def test_a_video_that_cannot_be_settled_yet_is_looked_at_again(folder, monkeypatch):
    def out_of_reach(row, drama_id):
        raise PermissionError(13, "Permission denied", str(folder / "moonlit_example_garden_01.mkv"))
    _ffmpeg(monkeypatch, _no_sound)
    _on(folder)
    _drop(folder, "moonlit_example_garden_01.mkv")
    _scan_until_started()
    with monkeypatch.context() as m:
        m.setattr(inbox.media_upload_service, "has_media", out_of_reach)
        _scan_after_extraction(1030.0)
    assert len(_titles()) == 1 and _message() == ""
    assert job_launch.acquire_exclusive("restore")   # now its title can't be deleted
    for now in (1035.0, 1040.0, 1045.0):
        _scan(now)
    job_launch.release_exclusive()
    _scan(1050.0)
    assert _titles() == [] and "Could not read audio" in _message()
    with open(os.path.join(db.LIBRARY_DIR, "logs", "app.log"), encoding="utf-8") as fh:
        log = fh.read()
    assert "could not be settled: Permission denied" in log
    assert log.count("could not be deleted yet") == 1   # not once per pass
    # The file's name is the title's, and app.log goes into Send logs.
    assert "moonlit_example_garden" not in log and str(folder) not in log


@pytest.mark.parametrize("why", ["The watch folder is missing.", "The watch folder can't be read: Host is down."])
def test_the_card_says_the_folder_is_out_of_reach_only_while_it_is(folder, monkeypatch, why):
    def host_is_down(path):
        raise OSError(112, "Host is down", path)
    _on(folder)
    _drop(folder)
    _scan_until_started()
    with monkeypatch.context() as m:
        m.setattr(*((inbox.os.path, "isdir", lambda path: False) if "missing" in why
                    else (inbox.os, "scandir", host_is_down)))
        _scan(2000.0)
        assert _message() == why
    _scan(2005.0)
    assert _message() == 'Added "ep1".'


def test_the_watch_can_be_changed_and_turned_off_while_its_folder_is_out_of_reach(folder, tmp_path):
    _on(folder)
    away = folder.rename(tmp_path / "away")
    series = db.get_or_create_series("Moonlit Garden")
    state = _on(folder, path="", source_language="zh", series_id=series, move=True)
    assert (state["on"], state["source_language"], state["series_id"], state["move"]) == (True, "zh", series, True)
    assert _on(folder, path="", on=False)["on"] is False
    for args in ({"path": ""}, {"path": str(folder), "on": False}):   # turned on again, or typed again
        with pytest.raises(InvalidInputError, match="doesn't exist"):
            _on(folder, **args)
    away.rename(folder)
    assert _on(folder, path="")["folder_name"] == "drop"


def test_a_deleted_series_counts_as_none(folder):
    series = db.get_or_create_series("Moonlit Garden")
    _on(folder, series_id=series)
    series_service.delete_series(None, series, confirm=True, confirm_text="DELETE")
    state = inbox.get_state()
    assert state["series_id"] is None and _on(folder, path="", series_id=state["series_id"], move=True)["move"]
    _drop(folder)
    _scan_until_started()
    assert [t["series_id"] for t in _titles()] == [None] and _message() == 'Added "ep1".'


def _open_titles():
    return [int(drama_id) for drama_id in inbox.settings_service.get(inbox.KEY)["open"]]


def _cut_off_in_the_copy(folder, monkeypatch):
    def half_copied(drama_id, *args):
        with open(os.path.join(db.drama_dir(drama_id), ".upload_example.part"), "wb") as fh:
            fh.write(b"abc")
        raise RuntimeError("the power goes")
    _on(folder)
    _drop(folder)
    with monkeypatch.context() as m:
        m.setattr(inbox.media_upload_service, "upload_media", half_copied)
        m.setattr(inbox, "_drop_title", lambda taken: None)
        _scan_until_started()
    _on(folder, path="")   # saved during the copy
    _restart(monkeypatch)
    [title] = _titles()
    assert _open_titles() == [title["id"]]
    return title


def _cut_off_in_the_extraction(folder, monkeypatch):
    _on(folder)
    _drop(folder, "ep1.mkv")
    with monkeypatch.context() as m:
        _ffmpeg(m, _no_sound)
        _scan_until_started()
        wait_for_job(f"extract_audio_{_titles()[0]['id']}")
    _restart(monkeypatch)
    return _titles()[0]


@pytest.mark.parametrize("cut_off", [_cut_off_in_the_copy, _cut_off_in_the_extraction])
def test_a_title_a_restart_cut_off_is_gone_and_its_file_is_added_once(folder, monkeypatch, cut_off):
    cut_off(folder, monkeypatch)
    _ffmpeg(monkeypatch)
    _scan(5000.0)
    assert _titles() == [] and os.listdir(db.DRAMAS_DIR) == [] and _message() == ""
    _scan_until_started(5005.0)
    _scan_after_extraction(5030.0)
    _scan_until_started(6000.0)
    assert [t["title_en"] for t in _titles()] == ["ep1"] and _open_titles() == []
    assert len(q._load()["items"]) == 1


def test_a_nas_that_starts_later_than_the_pc_does_not_make_a_cut_off_copy_the_only_one(folder, monkeypatch):
    left = _cut_off_in_the_extraction(folder, monkeypatch)
    away = folder.rename(folder.with_name("away"))
    _scan(5000.0)
    assert [t["id"] for t in _titles()] == [left["id"]] and _message() == "The watch folder is missing."
    away.rename(folder)
    _scan(5005.0)
    assert _titles() == [] and _open_titles() == [] and _message() == ""


def test_a_video_whose_audio_came_out_just_before_a_restart_is_added_not_copied_again(folder, made, monkeypatch):
    _ffmpeg(monkeypatch)
    _on(folder)
    _drop(folder, "ep1.mkv")
    _scan_until_started()
    wait_for_job(f"extract_audio_{_titles()[0]['id']}")
    _restart(monkeypatch)
    _scan_until_started(5000.0)
    assert made == ["ep1"] and _message() == 'Added "ep1".' and _open_titles() == []
    assert len(q._load()["items"]) == 1


def test_a_title_edited_before_the_restart_is_kept(folder, monkeypatch):
    title = _cut_off_in_the_copy(folder, monkeypatch)
    db.update_drama(title["id"], summary="Typed in while the file was still being copied.")
    _scan(5000.0)
    assert [t["id"] for t in _titles()] == [title["id"]] and _open_titles() == []
    assert _message().endswith('but the title "ep1" was kept: it has been edited.')


def test_a_title_another_running_server_is_filling_is_left_alone(folder, monkeypatch):
    title = _cut_off_in_the_copy(folder, monkeypatch)
    monkeypatch.setattr(inbox.job_store, "owner_gone", lambda left: left["owner_pid"] != os.getpid())
    _scan(5000.0)
    assert [t["id"] for t in _titles()] == [title["id"]] == _open_titles()


def _restored_under_the_same_id(drama_id):
    """As a restore whose library has another title, with media of its own, under this id."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET created_at = ?, title_en = ? WHERE id = ?",
                     ("2020-01-01T00:00:00", "Another title", drama_id))
        conn.commit()


@pytest.mark.parametrize("restart", [False, True])
def test_a_restored_title_under_the_same_id_is_not_taken_for_the_import(folder, made, monkeypatch, restart):
    _ffmpeg(monkeypatch)
    _on(folder, move=True)
    path = _drop(folder, "ep1.mkv")
    _scan_until_started()
    [title] = _titles()
    wait_for_job(f"extract_audio_{title['id']}")
    if restart:
        _restart(monkeypatch)
    _restored_under_the_same_id(title["id"])
    _scan(5000.0)
    assert [t["title_en"] for t in _titles()] == ["Another title"] and _open_titles() == []
    assert q._load()["items"] == [] and inbox._read()["seen"] == [] and path.exists()
    assert "Added" not in _message()
    _scan_until_started(5005.0)   # the file was never added to this library
    assert made == ["ep1", "ep1"]
