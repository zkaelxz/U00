"""Balloon English is set in capitals for Korean and Chinese sources only."""
import numpy as np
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


class TestNeighbouringBalloonsKeepTheirOwnRoom:
    def _boxes(self, small):
        return [{"x": 300, "y": 60, "w": 400, "h": 360}, small]

    def _masks(self, boxes):
        return [np.ones((b["h"], b["w"]), bool) for b in boxes]

    def test_a_smaller_balloon_mostly_outside_takes_its_room_out_of_the_bigger_ones_mask(self):
        from scanlate import scanlate_render
        boxes = self._boxes({"x": 200, "y": 300, "w": 224, "h": 200})
        masks = scanlate_render._clear_of_neighbouring_balloons(boxes, self._masks(boxes))
        assert not masks[0][300 - 60:, :424 - 300].any() and masks[0][:300 - 60].all()
        assert masks[1].all()

    def test_a_box_mostly_inside_another_is_a_piece_of_it_and_nothing_is_carved(self):
        from scanlate import scanlate_render
        boxes = self._boxes({"x": 350, "y": 100, "w": 200, "h": 100})
        masks = scanlate_render._clear_of_neighbouring_balloons(boxes, self._masks(boxes))
        assert masks[0].all()
