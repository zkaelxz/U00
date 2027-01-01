"""See-through grey and brown balloons, balloons in a pale outline, and the slant read from the corners round them."""
import numpy as np
import pytest

from scanlate import scanlate_balloons, scanlate_ink, scanlate_render, scanlate_tilt, scanlate_tuning
from scanlate.scanlate_flat_tone import flat_paper_inside

cv2 = pytest.importorskip("cv2")

BOX = {"x": 60, "y": 60, "w": 320, "h": 260, "kind": "bubble", "kind_confidence": 0.8, "font_size": 24}
CENTRE, AXES = (220, 190), (156, 126)
BROWN = (87, 103, 115)


def _balloon(colour, letters, halo, page=(225, 240, 250)):
    """A page with one balloon of `colour` in a white outline, two lines of `letters` in a soft `halo`."""
    image = np.full((400, 460, 3), page, np.uint8)
    cv2.ellipse(image, CENTRE, AXES, 0, 0, 360, colour, -1)
    glow = np.zeros(image.shape[:2], np.uint8)
    for y in (180, 225):
        cv2.putText(glow, "HOHOHO", (125, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 255, 9)
    share = (cv2.GaussianBlur(glow, (0, 0), 4).astype(float) / 255)[..., None]
    image = (image * (1 - share) + np.array(halo) * share).astype(np.uint8)
    for y in (180, 225):
        cv2.putText(image, "HOHOHO", (125, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, letters, 3)
    cv2.ellipse(image, CENTRE, AXES, 0, 0, 360, (255, 255, 255), 4)
    return image


def _erased(image, box=BOX):
    page = image.copy()
    box = scanlate_balloons.with_kind_rule(box)
    assert scanlate_render._flat_erase_dark_balloon(page, cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), box)
    return page


@pytest.mark.parametrize("colour, letters, halo", [
    (BROWN, (255, 255, 255), (60, 70, 80)), ((179, 179, 179), (0, 0, 0), (255, 255, 255))])
def test_a_see_through_balloon_is_cleaned_to_its_own_tone(colour, letters, halo):
    image = _balloon(colour, letters, halo)
    page = _erased(image)
    middle = page[130:250, 110:330].astype(int)
    assert np.abs(middle - np.array(colour)).max() <= 6
    outside = np.ones(page.shape[:2], np.uint8)
    cv2.ellipse(outside, CENTRE, (AXES[0] - 6, AXES[1] - 6), 0, 0, 360, 0, -1)
    assert (page[outside > 0] == image[outside > 0]).all()


@pytest.mark.parametrize("colour, white", [(BROWN, True), ((179, 179, 179), False), ((143, 143, 143), False)])
def test_the_letters_read_on_the_balloon_and_not_on_the_page_round_it(colour, white):
    from PIL import Image
    image = _balloon(colour, colour, colour)
    fill = scanlate_ink._text_fill(Image.fromarray(image[:, :, ::-1]), scanlate_balloons.with_kind_rule(BOX))
    assert fill == ((255, 255, 255) if white else (0, 0, 0))


def test_only_the_detector_makes_a_grey_patch_a_balloon():
    gray = cv2.cvtColor(_balloon((179, 179, 179), (0, 0, 0), (255, 255, 255)), cv2.COLOR_BGR2GRAY)
    assert scanlate_render._traced_dark_balloon(gray, dict(BOX, kind_confidence=0.35)) is None
    assert scanlate_render._traced_dark_balloon(gray, scanlate_balloons.with_kind_rule(BOX)) is not None


def test_a_balloon_that_fades_to_a_light_foot_is_not_taken_for_its_dark_part():
    image = _balloon(BROWN, BROWN, BROWN)
    inside = np.zeros(image.shape[:2], np.uint8)
    cv2.ellipse(inside, CENTRE, (AXES[0] - 3, AXES[1] - 3), 0, 0, 360, 1, -1)
    fade = np.clip((np.arange(400) - 70) * 1.0, 0, 235)[:, None, None]
    image = np.where(inside[..., None] > 0, fade, image).astype(np.uint8)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    assert scanlate_render._traced_dark_balloon(gray, scanlate_balloons.with_kind_rule(BOX)) is None


def test_lettering_cut_by_the_page_edge_belongs_to_its_balloon():
    image = _balloon(BROWN, (255, 255, 255), BROWN)[160:]
    page = _erased(image, dict(BOX, y=0, h=160))
    assert np.abs(page[:75, 110:330].astype(int) - np.array(BROWN)).max() <= 6


def test_text_stays_inside_a_frame_too_pale_to_trace():
    page = np.full((400, 460), 255, np.uint8)
    cv2.rectangle(page, (85, 85), (355, 295), 228, 3)
    cv2.putText(page, "HOHO", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 40, 3)
    room = scanlate_render._layout_mask("", scanlate_balloons.with_kind_rule(BOX), page)
    rows, cols = np.nonzero(room)
    assert cols.min() + BOX["x"] > 88 and cols.max() + BOX["x"] < 352
    assert rows.min() + BOX["y"] > 88 and rows.max() + BOX["y"] < 292


def test_plain_paper_without_a_frame_gives_no_inside():
    page = np.full((400, 460), 255, np.uint8)
    cv2.putText(page, "HOHO", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 40, 3)
    assert flat_paper_inside(page, BOX) is None


@pytest.mark.parametrize("confidence, kind, rule", [
    (scanlate_tuning.CLASSIFY_DETECTOR_KIND_CONFIDENCE, "bubble", "detector"),
    (scanlate_balloons.LIGHT_KIND_CONFIDENCE, "bubble", "light"), (0.35, "bubble", "fallback"), (0.6, "bubble", None), (0.8, "sign", None),
    (scanlate_balloons.SENTENCE_SIGN_CONFIDENCE, "sign", "wordy_sfx"),
    (scanlate_balloons.SENTENCE_SIGN_CONFIDENCE, "bubble", None), (0.5, "sign", None)])
def test_a_page_of_the_library_gets_back_the_rule_that_set_a_kind(confidence, kind, rule):
    assert scanlate_balloons.with_kind_rule({"kind": kind, "kind_confidence": confidence}).get("kind_rule") == rule


def test_the_corners_round_a_balloon_give_no_slant():
    page = np.full((300, 300, 3), 180, np.uint8)
    for corner in ((0, 0), (299, 299)):
        cv2.circle(page, corner, 105, (0, 0, 0), -1)
    box = {"x": 0, "y": 0, "w": 300, "h": 300, "source_text": "가나다라마"}
    assert scanlate_tilt.estimate_text_angle(page, box) == 0.0


def test_hair_that_crosses_a_balloon_at_the_page_edge_is_not_its_lettering():
    page = np.full((460, 500, 3), 255, np.uint8)
    cv2.ellipse(page, (250, 60), (170, 150), 0, 0, 360, (15, 15, 15), -1)
    cv2.ellipse(page, (190, 0), (35, 45), 0, 0, 360, (232, 232, 232), -1)
    cv2.putText(page, "HOHO", (190, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
    before, box = page.copy(), dict(BOX, x=90, y=0, w=320, h=205)
    scanlate_render._flat_erase_dark_balloon(page, cv2.cvtColor(page, cv2.COLOR_BGR2GRAY),
                                             scanlate_balloons.with_kind_rule(box))
    hair = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(hair, (190, 0), (33, 43), 0, 0, 360, 1, -1)
    assert (page[hair > 0] == before[hair > 0]).all()


@pytest.mark.parametrize("slant", [-45, 40, 45])
def test_steep_rows_of_lettering_keep_their_slant(slant):
    page = np.full((400, 400), 255, np.uint8)
    for y in (190, 235):
        cv2.putText(page, "HOHOHOHO", (80, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 0, 3)
    turned = cv2.warpAffine(page, cv2.getRotationMatrix2D((200, 200), -slant, 1), (400, 400), borderValue=255)
    box = {"x": 0, "y": 0, "w": 400, "h": 400, "source_text": "가나다라마"}
    angle = scanlate_tilt.estimate_text_angle(cv2.cvtColor(turned, cv2.COLOR_GRAY2BGR), box)
    assert abs(angle - slant) <= 1
