"""The phone's on-screen translator sends a picture of another app: nothing of it may be kept."""

import base64
import io

import pytest

import db
from services import extension_bridge_service as bridge
from services import page_server, quick_read_cache, quick_read_keep, quick_read_runs

Image = pytest.importorskip("PIL.Image")


@pytest.fixture
def reads(isolated_db, monkeypatch):
    from scanlate import scanlate
    counts = {"detect": 0}

    def detect(image_path, language, **kw):
        counts["detect"] += 1
        return [{"x": 20, "y": 30, "w": 100, "h": 60, "orig": "안녕", "source_text": "안녕", "kind": "speech",
                 "font_size": 18, "skip": False, "reading_order": 0}], []

    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    monkeypatch.setattr(page_server, "_translate_read_page",
                        lambda bubbles, *a, **k: [b.update(translated_text="Hi there") for b in bubbles] and 0.1)
    monkeypatch.setattr(page_server, "_detect_notes", lambda *a, **k: [])
    return counts


def _send(**extra):
    buf = io.BytesIO()
    picture = Image.new("RGB", (200, 300), (120, 140, 200))
    picture.putdata([(x * 7 % 256, x * 13 % 256, x * 29 % 256) for x in range(200 * 300)])
    picture.save(buf, "PNG")
    payload = {"screen": True, "source_language": "ko", "filter_pages": False, **extra}
    return bridge.run_images(payload, [{"key": "s0", "data": base64.b64encode(buf.getvalue()).decode()}])


def test_screen_read_answers_with_text_boxes_and_keeps_nothing(reads, monkeypatch):
    kept = []
    monkeypatch.setattr(quick_read_keep, "enabled", lambda: True)
    monkeypatch.setattr(quick_read_keep, "save", lambda *a, **k: kept.append(a))
    titles_before = len(db.list_dramas())
    stored = []
    monkeypatch.setattr(quick_read_cache, "put", lambda *a, **k: stored.append(a))
    begun = []
    monkeypatch.setattr(quick_read_runs, "begin", lambda *a, **k: begun.append(a))

    answer = _send(drama_id=1, store=True, source_url="https://example.com/x", run_id="run-1")

    assert not answer["failed"] and not answer.get("skipped"), answer
    page = answer["pages"][0]
    assert page["regions"][0]["translated_text"] == "Hi there"
    assert not page.get("typeset_image") and not page["stored"]
    assert not kept and not stored and not begun
    assert len(db.list_dramas()) == titles_before
    assert not bridge._quick_read_cache


def test_the_same_screen_read_twice_is_read_twice(reads):
    _send()
    _send()
    assert reads["detect"] == 2


def test_screen_picture_sits_in_its_own_folder_and_is_gone_after_the_read(reads, monkeypatch, tmp_path):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    seen = []
    from scanlate import scanlate
    real = scanlate.detect_and_ocr_page

    def detect(image_path, language, **kw):
        seen.append(image_path)
        return real(image_path, language, **kw)

    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    _send()
    assert seen and all(str(tmp_path / "baihe_screen_reads") in p for p in seen)
    assert not any((tmp_path / "baihe_screen_reads").iterdir())


def test_start_up_empties_the_screen_folder_at_any_age(tmp_path, monkeypatch):
    import storage
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    storage.screen_temp_dir()
    left = tmp_path / "baihe_screen_reads" / "baihe_page_x.jpg"
    left.write_bytes(b"x")
    assert storage.sweep_screen_temp() == 1 and not left.exists()
