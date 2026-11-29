"""Balloon English is set in capitals for Korean and Chinese sources only."""
from scanlate import scanlate_render


def test_balloon_text_is_capitals_for_korean_and_chinese():
    assert scanlate_render.balloon_text({"translated_text": "Forget it.", "language": "ko"}) == "FORGET IT."
    assert scanlate_render.balloon_text({"translated_text": "Forget it.", "language": "zh"}) == "FORGET IT."


def test_balloon_text_keeps_case_for_japanese_and_unknown():
    assert scanlate_render.balloon_text({"translated_text": "Forget it.", "language": "ja"}) == "Forget it."
    assert scanlate_render.balloon_text({"translated_text": "Forget it."}) == "Forget it."


def test_only_balloon_kinds_are_capitalised_and_stored_text_is_kept():
    boxes = [{"kind": "bubble", "language": "ko", "translated_text": "Hello there"},
             {"kind": "narration", "language": "zh", "translated_text": "Later"},
             {"kind": "sign", "language": "ko", "translated_text": "Open Door"},
             {"kind": "sfx", "language": "ko", "translated_text": "Boom"},
             {"language": "ko", "translated_text": "No kind"}]
    shown = scanlate_render._in_balloon_capitals(boxes)
    assert [b["translated_text"] for b in shown] == ["HELLO THERE", "LATER", "Open Door", "Boom", "NO KIND"]
    assert boxes[0]["translated_text"] == "Hello there"
