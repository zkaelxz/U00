"""A Quick read page that was read once is redrawn from its kept read, not read and paid for again."""

import base64
import hashlib
import io
import json
import os

import pytest

from services import extension_bridge_service as bridge
from services import page_server, quick_read_cache

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")


def _page_bytes():
    img = Image.new("RGB", (400, 600), (120, 140, 200))
    draw = ImageDraw.Draw(img)
    draw.ellipse((100, 100, 300, 260), fill=(255, 255, 255))
    draw.text((160, 170), "HELLO", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def reads(isolated_db, monkeypatch):
    """Counts the detector and translator calls; the renderer is a stand-in."""
    from scanlate import scanlate, scanlate_render
    counts = {"detect": 0, "translate": 0, "draw": 0}

    def detect(image_path, language, **kw):
        counts["detect"] += 1
        return [{"x": 120, "y": 130, "w": 160, "h": 100, "orig": "안녕", "source_text": "안녕", "kind": "speech", "font_size": 18,
                 "skip": False, "reading_order": 0, "mask_points": [[1, 2], [3, 4]]}], []

    def translate(bubbles, *a, **kw):
        counts["translate"] += 1
        for b in bubbles:
            b["translated_text"] = "Hi there friend"
        return 0.1

    def draw(image_path, bubbles, out_path, **kw):
        # A stand-in renderer whose picture is a function of everything it was given, so the pixel test
        # sees any region field lost on the way, and it needs no fonts or models.
        counts["draw"] += 1
        digest = hashlib.sha256(json.dumps([bubbles, vars(kw["look"]) if kw.get("look") else None],
                                           sort_keys=True, default=str).encode()).digest()
        picture = Image.new("RGB", (400, 600), (255, 255, 255))
        for index, byte in enumerate(digest):
            ImageDraw.Draw(picture).rectangle((index * 12, 0, index * 12 + 11, 599), fill=(byte, 255 - byte, byte // 2))
        picture.save(out_path, "PNG")
        for b in bubbles:
            b["font_size"] = 99   # the real renderer changes the regions it is given
        return out_path, []

    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    monkeypatch.setattr(page_server, "_translate_read_page", translate)
    monkeypatch.setattr(scanlate_render, "process_page", draw)
    # The sandbox has no ML detector, and its "rougher detector" warning would stop every page being kept.
    monkeypatch.setattr(page_server, "_detect_notes", lambda *a, **k: [])
    return counts


def _run(**extra):
    image = {"key": "p0", "data": base64.b64encode(_page_bytes()).decode()}
    payload = {"store": False, "typeset": True, "filter_pages": False, "source_language": "ko",
               "typeset_max_width": 400, **extra}
    answer = bridge.run_images(payload, [image])
    assert not answer["failed"], answer["failed"]
    return answer["pages"][0]



def test_another_look_or_width_redraws_without_reading(reads):
    _run()
    assert reads == {"detect": 1, "translate": 1, "draw": 1}
    page = _run(typeset_max_width=300, typeset_style={"min_font": 30, "stroke": True})
    assert reads == {"detect": 1, "translate": 1, "draw": 2}
    assert page["cached"] is True and page["typeset_image"] and page["regions"]


def test_a_new_draw_version_redraws_without_reading(reads, monkeypatch):
    _run()
    monkeypatch.setattr(quick_read_cache, "DRAW_VERSION", "next")
    _run()
    assert reads["detect"] == 1 and reads["translate"] == 1 and reads["draw"] == 2


def test_a_new_read_version_reads_again(reads, monkeypatch):
    _run()
    monkeypatch.setattr(quick_read_cache, "READ_VERSION", "next")
    _run()
    assert reads["detect"] == 2 and reads["translate"] == 2


def test_another_engine_reads_again(reads, monkeypatch):
    _run()
    config = page_server.get_translation_config()
    monkeypatch.setattr(page_server, "get_translation_config", lambda: {**config, "model": "another-model"})
    _run()
    assert reads["detect"] == 2


def test_redo_reads_again_and_rewrites_the_kept_read(reads):
    _run()
    _run(redo=True)
    assert reads["detect"] == 2
    _run(typeset_max_width=300)
    assert reads["detect"] == 2   # the redo's read is the one kept


def test_a_page_whose_read_warned_keeps_no_read(reads, monkeypatch):
    monkeypatch.setattr(page_server, "_detect_notes", lambda *a, **k: [["warning", "the rougher detector was used"]])
    _run()
    _run(typeset_max_width=300)
    assert reads["detect"] == 2


def test_a_page_with_untranslated_lines_keeps_no_read(reads, monkeypatch):
    def translate(bubbles, *a, **kw):
        reads["translate"] += 1
        return 0.1   # no translated_text: the line stays untranslated

    monkeypatch.setattr(page_server, "_translate_read_page", translate)
    _run()
    _run(typeset_max_width=300)
    assert reads["detect"] == 2


def test_the_kept_regions_never_reach_the_phone_or_a_finished_entry(reads):
    page = _run()
    assert "_kept_read" not in page
    for name in os.listdir(quick_read_cache._dir()):
        text = open(os.path.join(quick_read_cache._dir(), name), encoding="utf-8").read()
        assert ("_kept_read" in text) is False
        assert ("mask_points" in text) is name.startswith(quick_read_cache.READ_PREFIX)
    assert "_kept_read" not in _run(typeset_max_width=300)


def test_a_redrawn_page_equals_a_fresh_read_at_that_look_and_width(reads, monkeypatch):
    look = {"min_font": 26, "stroke": True}
    _run()
    redrawn = _run(typeset_max_width=320, typeset_style=look)
    assert redrawn["cached"] is True and reads["detect"] == 1
    for name in list(os.listdir(quick_read_cache._dir())):
        os.remove(os.path.join(quick_read_cache._dir(), name))
    bridge._quick_read_cache.clear()
    fresh = _run(typeset_max_width=320, typeset_style=look)
    assert reads["detect"] == 2 and not fresh.get("cached")

    def pixels(page):
        import numpy as np
        raw = base64.b64decode(page["typeset_image"].split(",", 1)[1])
        return np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"))

    assert (pixels(redrawn) == pixels(fresh)).all()


def test_the_next_visit_at_the_same_width_is_a_plain_hit(reads):
    _run()
    _run(typeset_max_width=300)
    draws = reads["draw"]
    assert _run(typeset_max_width=300)["cached"] is True
    assert reads["draw"] == draws



def test_a_warning_from_the_drawing_does_not_stop_the_read_being_kept(reads, monkeypatch):
    from scanlate import scanlate_render
    stand_in = scanlate_render.process_page

    def failing(*a, **kw):
        raise OSError("no font")

    monkeypatch.setattr(scanlate_render, "process_page", failing)
    first = _run()
    assert any(n[0] == "warning" for n in first["notes"])   # the real _overlay_typeset reports the failed draw
    monkeypatch.setattr(scanlate_render, "process_page", stand_in)
    page = _run(typeset_max_width=300)
    assert reads["detect"] == 1 and reads["translate"] == 1
    assert page["cached"] is True and page["typeset_image"]
    assert not any(n[0] == "warning" for n in page["notes"])
