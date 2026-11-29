"""Balloon English is set in capitals for Korean and Chinese sources only."""
from scanlate import scanlate_render


def test_balloon_text_is_capitals_for_korean_and_chinese():
    assert scanlate_render.balloon_text({"translated_text": "Forget it.", "language": "ko"}) == "FORGET IT."
    assert scanlate_render.balloon_text({"translated_text": "Forget it.", "language": "zh"}) == "FORGET IT."


def test_balloon_text_keeps_case_for_japanese_and_unknown():
    assert scanlate_render.balloon_text({"translated_text": "Forget it.", "language": "ja"}) == "Forget it."
    assert scanlate_render.balloon_text({"translated_text": "Forget it."}) == "Forget it."


def test_process_page_letters_capitals_only_in_balloons(monkeypatch, tmp_path):
    import numpy as np
    from PIL import Image
    drawn = []
    monkeypatch.setattr(scanlate_render, "render_text_in_box",
                        lambda target, box, text, **kw: drawn.append(text))
    monkeypatch.setattr(scanlate_render, "_erase_lettering_of", lambda *a, **k: None)
    src = tmp_path / "p.png"
    Image.fromarray(np.full((200, 200, 3), 255, np.uint8)).save(src)
    boxes = [{"x": 10, "y": 10, "w": 80, "h": 60, "kind": "bubble", "language": "ko",
              "translated_text": "Hello there", "font_size": 18, "skip": False},
             {"x": 10, "y": 100, "w": 80, "h": 60, "kind": "sign", "language": "ko",
              "translated_text": "Open Door", "font_size": 18, "skip": False}]
    scanlate_render.process_page(str(src), boxes, str(tmp_path / "o.png"), gloss_art=False)
    assert "HELLO THERE" in drawn
    assert "HELLO THERE" not in [b["translated_text"] for b in boxes]
    assert "OPEN DOOR" not in drawn
