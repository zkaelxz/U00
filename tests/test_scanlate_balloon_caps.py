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
             {"language": "ko", "translated_text": "No kind"},
             {"kind": "sign", "kind_rule": "wordy_sfx", "language": "ko", "translated_text": "Why is unnie crying?"}]
    shown = scanlate_render._in_balloon_capitals(boxes)
    assert [b["translated_text"] for b in shown] == [
        "HELLO THERE", "LATER", "Open Door", "Boom", "NO KIND", "WHY IS UNNIE CRYING?"]
    assert boxes[0]["translated_text"] == "Hello there"


class TestNeighbouringBalloonsKeepTheirOwnRoom:
    BIG = {"x": 305, "y": 68, "w": 400, "h": 358}
    SMALL = {"x": 204, "y": 304, "w": 224, "h": 200}

    def _masks(self, boxes):
        return [np.ones((b["h"], b["w"]), bool) for b in boxes]

    def test_a_traced_balloon_loses_the_shared_area_from_its_mask(self):
        from scanlate import scanlate_render
        boxes = [self.BIG, self.SMALL]
        regions, masks = scanlate_render._clear_of_neighbouring_balloons(boxes, self._masks(boxes))
        assert not masks[0][304 - 68:, :428 - 305].any() and masks[0][:304 - 68].all()
        assert masks[1].all() and regions == boxes

    def test_a_balloon_set_in_its_box_has_the_box_cut_clear_of_the_neighbour(self):
        from scanlate import scanlate_render
        regions, masks = scanlate_render._clear_of_neighbouring_balloons([self.BIG, self.SMALL], [None, None])
        big = regions[0]
        assert big["y"] + big["h"] == 304 and (big["x"], big["w"], big["y"]) == (305, 400, 68)
        assert regions[1] == self.SMALL and masks == [None, None]

    def test_a_box_mostly_inside_another_is_a_piece_of_it_and_nothing_is_cut(self):
        from scanlate import scanlate_render
        boxes = [self.BIG, {"x": 350, "y": 100, "w": 200, "h": 100}]
        regions, masks = scanlate_render._clear_of_neighbouring_balloons(boxes, [None, None])
        assert regions == boxes

    def test_a_cut_that_would_take_most_of_the_balloon_is_not_made(self):
        from scanlate import scanlate_render
        big = {"x": 0, "y": 0, "w": 400, "h": 300}
        small = {"x": 150, "y": 150, "w": 600, "h": 600}
        regions, _ = scanlate_render._clear_of_neighbouring_balloons([big, small], [None, None])
        assert regions[0] == big
