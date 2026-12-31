"""The extension bridge loads no models when it starts; a page loads what it needs, and the text
readers are freed IDLE_RELEASE_SECONDS after the last page read, under the pipeline lock.
Model loading and freeing are faked."""
import threading
import time

import pytest

from services import page_server


@pytest.fixture
def freed(monkeypatch):
    from image_ocr import ocr
    calls = []

    def release_models(empty_cuda=True, keep_text_reader=False):
        calls.append({"keep_text_reader": keep_text_reader, "locked": page_server.PIPELINE_LOCK.locked()})
    monkeypatch.setattr(ocr, "release_models", release_models)
    monkeypatch.setattr(page_server, "IDLE_RELEASE_SECONDS", 0.1)
    monkeypatch.setattr(page_server, "_IDLE_RETRY_SECONDS", 0.05)
    page_server.cancel_idle_release()
    yield calls
    page_server.cancel_idle_release()


def _until(check, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return check()


def test_the_readers_are_freed_after_the_idle_time_under_the_pipeline_lock(freed):
    page_server._note_read_done()
    assert freed == []
    assert _until(lambda: freed)
    assert freed == [{"keep_text_reader": True, "locked": True}]
    assert _until(lambda: not page_server.PIPELINE_LOCK.locked())


def test_a_later_page_puts_the_release_off(freed, monkeypatch):
    monkeypatch.setattr(page_server, "IDLE_RELEASE_SECONDS", 0.5)
    page_server._note_read_done()
    for _ in range(4):
        time.sleep(0.05)
        page_server._note_read_done()
    assert freed == [], "pages kept coming, so the readers stay"
    assert _until(lambda: freed)
    assert len(freed) == 1


def test_nothing_is_freed_while_a_page_or_job_holds_the_pipeline_lock(freed):
    page_server.PIPELINE_LOCK.acquire()
    try:
        page_server._note_read_done()
        time.sleep(0.3)
        assert freed == []
    finally:
        page_server.PIPELINE_LOCK.release()
    assert _until(lambda: freed)


def test_a_failed_release_is_only_logged(freed, monkeypatch):
    from image_ocr import ocr

    def boom(**kwargs):
        raise RuntimeError("C:\\Users\\me\\model.safetensors")
    monkeypatch.setattr(ocr, "release_models", boom)
    page_server._note_read_done()
    assert _until(lambda: page_server._idle_timer is None)
    assert _until(lambda: not page_server.PIPELINE_LOCK.locked())


def test_starting_the_bridge_loads_no_model(isolated_db, monkeypatch):
    from api import background
    from image_ocr import ocr
    from scanlate import scanlate
    from sources import store as src_store
    loaded = []
    monkeypatch.setattr(ocr, "load_hayai_ocr", lambda: loaded.append("hayai"))
    monkeypatch.setattr(ocr, "load_manga_ocr", lambda: loaded.append("manga"))
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: loaded.append("detector") or [])
    monkeypatch.setattr(page_server, "ensure_server_started", lambda *a, **k: True)
    monkeypatch.setattr(page_server, "server_running", lambda: True)
    monkeypatch.setattr(background, "_started", None)
    src_store.set_setting("page_server_enabled", True)
    background.start_background_services()
    time.sleep(0.2)
    assert loaded == []
    assert not any(t.name == "page-server-warmup" for t in threading.enumerate())


def test_a_manga_ocr_model_already_on_disk_is_used_without_asking_the_server(tmp_path, monkeypatch):
    from image_ocr import ocr
    from lib import model_offline
    monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: str(tmp_path))
    monkeypatch.setattr(model_offline, "active", lambda: False)
    assert ocr._manga_ocr_source() == (str(tmp_path),)
