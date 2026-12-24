"""services/inbox_service.py: the watch folder. Uploads are real (a tiny .mp3 body); the queue is
checked through its saved document, and time is passed in so no test sleeps."""
import os
import threading

import pytest

import db
from lib.errors import InvalidInputError
from services import inbox_service as inbox, queue_service as q


@pytest.fixture
def folder(isolated_db, tmp_path):
    root = tmp_path / "drop"
    root.mkdir()
    return root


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
