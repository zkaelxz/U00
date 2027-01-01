"""Starting size of English for Korean lettering that only the text mask measures fully."""
import numpy as np
import pytest

from scanlate import scanlate_regions, scanlate_render

pytest.importorskip("cv2")


def _page_and_mask():
    gray = np.full((200, 300), 255, np.uint8)
    mask = np.zeros((200, 300), bool)
    for top in (40, 100):
        mask[top:top + 40, 80:220] = True
        gray[top:top + 40, 80:220] = 215
    return gray, mask


def test_the_mask_measures_pale_lettering_the_dark_ink_threshold_misses():
    gray, mask = _page_and_mask()
    box = {"x": 20, "y": 10, "w": 260, "h": 170}
    assert scanlate_regions.lettering_size(gray, box, None) is None
    assert scanlate_regions.lettering_size_in_mask(mask, box, None) == pytest.approx(40)


def test_a_korean_balloon_starts_from_the_mask_size_and_an_english_one_is_left_alone():
    gray, mask = _page_and_mask()
    box = {"x": 20, "y": 10, "w": 260, "h": 170, "language": "ko", "font_size": 18}
    assert scanlate_render._sized_from_the_mask(box, gray, mask)["font_size"] > 18
    assert scanlate_render._sized_from_the_mask(dict(box, language="ja"), gray, mask)["font_size"] == 18
