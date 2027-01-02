"""Balloon English is set in capitals for Korean and Chinese sources only."""
import numpy as np
import pytest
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


def test_an_all_capitals_face_sets_japanese_balloons_in_capitals_too_and_keeps_signs_and_sound_effects():
    boxes = [{"kind": "bubble", "language": "ja", "translated_text": "Hello there"},
             {"kind": "thought", "translated_text": "Hmm"},
             {"kind": "sfx", "language": "ja", "translated_text": "Boom"}]
    shown = scanlate_render._in_balloon_capitals(boxes, all_caps=True)
    assert [b["translated_text"] for b in shown] == ["HELLO THERE", "HMM", "Boom"]
    assert boxes[0]["translated_text"] == "Hello there"


class TestNeighbouringBalloonsKeepTheirOwnRoom:
    BIG = {"x": 305, "y": 68, "w": 400, "h": 358}
    SMALL = {"x": 204, "y": 304, "w": 224, "h": 200}

    def _masks(self, boxes):
        return [np.ones((b["h"], b["w"]), bool) for b in boxes]

    def test_a_traced_balloon_loses_the_area_it_shares_with_one_set_in_its_box(self):
        from scanlate import scanlate_render
        boxes = [self.BIG, self.SMALL]
        regions, masks = scanlate_render._clear_of_neighbouring_balloons(boxes, [self._masks(boxes)[0], None])
        assert not masks[0][304 - 68:, :428 - 305].any() and masks[0][:304 - 68].all()
        assert masks[1] is None and regions == boxes

    def _on_page(self, box, mask):
        page = np.zeros((600, 800), bool)
        page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]] = mask
        return page

    def test_two_balloons_drawn_into_each_other_are_parted_where_they_meet(self):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        boxes = [self.BIG, self.SMALL]
        regions, masks = scanlate_render._clear_of_neighbouring_balloons(boxes, self._masks(boxes))
        big, small = (self._on_page(b, m) for b, m in zip(boxes, masks))
        assert not (big & small).any() and regions == boxes
        # Each keeps its own corner of the shared area, up to the line between its crossing points.
        assert big[310, 420] and not small[310, 420]
        assert small[420, 310] and not big[420, 310]
        # And room is left between the two along that line.
        ys, xs = np.nonzero(small[304:426, 305:428])
        assert not big[np.minimum(ys + 304, 599), xs + 305 + 8].any()

    def test_boxes_that_only_touch_are_kept_apart_too(self):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        left, right = {"x": 100, "y": 100, "w": 200, "h": 200}, {"x": 300, "y": 120, "w": 100, "h": 150}
        _regions, masks = scanlate_render._clear_of_neighbouring_balloons([left, right], self._masks([left, right]))
        assert masks[1].all()
        assert masks[0][:, :190].all() and not masks[0][:, 193:].any()

    def test_a_small_balloon_under_a_wide_one_takes_only_the_room_round_itself(self):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        wide, small = {"x": 0, "y": 0, "w": 600, "h": 100}, {"x": 270, "y": 55, "w": 60, "h": 100}
        _regions, masks = scanlate_render._clear_of_neighbouring_balloons([wide, small], self._masks([wide, small]))
        assert masks[1].all()
        assert not masks[0][55:, 270:330].any() and masks[0][:, :250].all() and masks[0][:, 350:].all()

    def test_two_balloons_of_one_size_are_parted_too(self):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        boxes = [{"x": 0, "y": 0, "w": 100, "h": 100}, {"x": 80, "y": 60, "w": 100, "h": 100}]
        _regions, masks = scanlate_render._clear_of_neighbouring_balloons(boxes, self._masks(boxes))
        first, second = (self._on_page(b, m) for b, m in zip(boxes, masks))
        assert not (first & second).any() and first.any() and second.any()

    def test_a_balloon_with_its_own_outline_in_front_of_another_keeps_all_its_room(self):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        boxes = [self.BIG, self.SMALL]
        masks = self._masks(boxes)
        masks[1][:, :4] = masks[1][:, -4:] = masks[1][:4] = masks[1][-4:] = False
        masks[0][304 - 68:, :428 - 305] = False
        _regions, out = scanlate_render._clear_of_neighbouring_balloons(boxes, masks)
        assert (out[1] == masks[1]).all()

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
