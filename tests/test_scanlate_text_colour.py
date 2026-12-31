"""Balloon text colour: the original lettering's colour is sampled only when it is a real colour."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw, ImageFont

from scanlate import scanlate_fonts
from scanlate import scanlate_ink
from scanlate import scanlate_render
from scanlate import scanlate_text_layout
from scanlate import scanlate_tuning
BOX = {"x": 20, "y": 20, "w": 120, "h": 50}


def _page(background, ink, ink_bgr_rows=slice(35, 55), cols=slice(40, 120)):
    page = np.full((100, 160, 3), background, np.uint8)
    page[ink_bgr_rows, cols] = ink
    return page


def test_coloured_ink_on_a_light_balloon_is_sampled():
    blue_bgr = (200, 60, 30)
    assert scanlate_ink.sampled_ink_color(_page(255, blue_bgr), BOX) == (30, 60, 200)


def test_plain_black_ink_stays_automatic():
    assert scanlate_ink.sampled_ink_color(_page(255, (20, 20, 20)), BOX) is None


def test_slightly_tinted_black_ink_stays_automatic():
    assert scanlate_ink.sampled_ink_color(_page(255, (40, 25, 20)), BOX) is None


def test_coloured_ink_on_a_dark_balloon_is_sampled():
    assert scanlate_ink.sampled_ink_color(_page(20, (60, 60, 230)), BOX) == (230, 60, 60)


def test_white_ink_on_a_dark_balloon_stays_automatic():
    assert scanlate_ink.sampled_ink_color(_page(20, (250, 250, 250)), BOX) is None


def test_a_region_with_almost_no_ink_stays_automatic():
    page = _page(255, (200, 60, 30), ink_bgr_rows=slice(40, 41), cols=slice(40, 45))
    assert scanlate_ink.sampled_ink_color(page, BOX) is None


def test_a_hand_set_colour_beats_the_sampled_one():
    img = Image.new("RGB", (50, 50), "white")
    box = dict(BOX, text_color="#00ff00")
    assert scanlate_ink._text_fill(img, box, (30, 60, 200)) == (0, 255, 0)


def _contrast(a, b):
    low, high = sorted((scanlate_ink._luminance(a), scanlate_ink._luminance(b)))
    return (high + 0.05) / (low + 0.05)


def test_a_sampled_colour_too_faint_on_the_paper_is_deepened_keeping_its_hue():
    paper = (250, 245, 235)
    fill = scanlate_ink._text_fill(Image.new("RGB", (200, 100), paper), BOX, (190, 160, 120))
    assert fill[0] > fill[1] > fill[2] and _contrast(fill, paper) >= 4.5


def test_a_sampled_colour_with_enough_contrast_is_kept():
    img = Image.new("RGB", (200, 100), (250, 245, 235))
    assert scanlate_ink._text_fill(img, BOX, (30, 60, 200)) == (30, 60, 200)


def test_a_bright_red_on_white_paper_stays_red_and_reads():
    fill = scanlate_ink._text_fill(Image.new("RGB", (200, 100), "white"), BOX, (255, 0, 0))
    assert fill[1] == fill[2] == 0 and fill[0] >= 180 and _contrast(fill, (255, 255, 255)) >= 4.5


def test_pale_yellow_on_white_is_deepened_not_left_unreadable():
    fill = scanlate_ink._text_fill(Image.new("RGB", (200, 100), "white"), BOX, (255, 225, 80))
    assert _contrast(fill, (255, 255, 255)) >= 4.5 and fill[0] > fill[2]


def test_a_box_hanging_off_the_page_edge_is_judged_on_the_page_part_only():
    img = Image.new("RGB", (200, 100), "white")
    assert scanlate_ink._text_fill(img, dict(BOX, x=160, w=120), (30, 60, 200)) == (30, 60, 200)


def test_a_faint_fade_is_deepened_at_both_ends_so_it_still_fades_and_reads():
    page = np.full((200, 320, 3), 255, np.uint8)
    for row in range(50, 110):
        share = (row - 50) / 59
        page[row, 50:230] = [round(t * (1 - share) + b * share) for t, b in zip((30, 120, 230), (200, 40, 120))]
    box = {"x": 20, "y": 20, "w": 240, "h": 120}
    raw = scanlate_ink.sampled_ink_fade(page, box)
    assert raw is not None and _contrast(raw[0], (255, 255, 255)) < 4.5
    inks, fades = scanlate_ink._sampled_inks(page, [box], True)
    assert fades[0] is not None and fades[0][0] != fades[0][1]
    assert all(_contrast(end, (255, 255, 255)) >= 4.5 for end in fades[0])
    assert inks[0] == fades[0][0]


def test_a_faint_sampled_colour_on_a_dark_balloon_is_lightened_keeping_its_hue():
    ground = (20, 20, 25)
    fill = scanlate_ink._text_fill(Image.new("RGB", (200, 100), ground), BOX, (50, 50, 70))
    assert fill[2] > fill[0] and _contrast(fill, ground) >= 4.5


def _render(tmp_path, match_color):
    src, out = tmp_path / "page.png", str(tmp_path / "out.png")
    cv2.imwrite(str(src), _page(255, (200, 60, 30)))
    region = dict(BOX, kind="bubble", translated_text="Hello there", source_text="안녕", skip=0)
    scanlate_render.process_page(str(src), [region], out, match_color=match_color)
    return np.asarray(Image.open(out).convert("RGB")).astype(int)


def _blue_pixels(rgb):
    return int(((rgb[..., 2] - rgb[..., 0]) > 80).sum())


def test_the_page_is_lettered_in_the_sampled_colour_only_when_asked(tmp_path):
    assert _blue_pixels(_render(tmp_path, True)) > 0
    assert _blue_pixels(_render(tmp_path, False)) == 0


def test_anti_aliased_edges_do_not_wash_out_the_sampled_colour():
    from PIL import ImageDraw, ImageFont
    font = ImageFont.load_default(24)
    img = Image.new("RGB", (200, 80), "white")
    ImageDraw.Draw(img).text((10, 20), "Yes Hello", font=font, fill=(214, 130, 40))
    page = np.asarray(img)[:, :, ::-1].copy()
    assert scanlate_ink.sampled_ink_color(page, {"x": 0, "y": 0, "w": 200, "h": 80}) == (214, 130, 40)


def _faded_page(top_bgr, bottom_bgr):
    page = np.full((100, 160, 3), 255, np.uint8)
    for row in range(35, 55):
        share = (row - 35) / 19
        page[row, 40:120] = [round(t * (1 - share) + b * share) for t, b in zip(top_bgr, bottom_bgr)]
    return page


def test_lettering_that_fades_between_two_colours_is_sampled_as_a_fade():
    fade = scanlate_ink.sampled_ink_fade(_faded_page((30, 120, 230), (200, 40, 120)), BOX)
    assert fade is not None
    top, bottom = fade
    assert top[0] > bottom[0] and top[2] < bottom[2]  # orange-ish above, purple-ish below


@pytest.mark.parametrize("ink", [(30, 60, 200), (20, 20, 20), (250, 250, 250)])
def test_single_colour_lettering_is_not_a_fade(ink):
    assert scanlate_ink.sampled_ink_fade(_faded_page(ink, ink), BOX) is None


def test_art_touching_the_box_edge_is_not_read_as_a_fade():
    page = _faded_page((30, 60, 200), (30, 60, 200))
    page[:, :10] = (40, 160, 40)  # a leaf running down the box edge
    page[:15, :] = (60, 40, 220)  # a rose along the top
    assert scanlate_ink.sampled_ink_fade(page, BOX) is None


def test_two_unrelated_colours_with_nothing_between_are_not_a_fade():
    page = np.full((100, 160, 3), 255, np.uint8)
    page[30:38, 40:120] = (30, 60, 200)
    page[38:47, 40:120] = (200, 200, 60)
    page[47:55, 40:120] = (40, 170, 40)
    assert scanlate_ink.sampled_ink_fade(page, BOX) is None


def test_a_two_line_balloon_with_a_step_between_the_lines_is_still_a_fade():
    page = np.full((100, 160, 3), 255, np.uint8)
    page[20:40, 40:120] = (160, 100, 50)
    page[60:80, 40:120] = (90, 50, 20)
    assert scanlate_ink.sampled_ink_fade(page, {"x": 20, "y": 10, "w": 120, "h": 80}) is not None


def test_a_thin_coloured_outline_is_not_read_as_a_fade():
    page = np.full((160, 160, 3), 255, np.uint8)
    for row in (20, 21, 120, 121):
        page[row, 30:130] = (100, 60, 200) if row < 60 else (110, 180, 230)
    for col in (30, 31, 128, 129):
        for row in range(20, 122):
            page[row, col] = (100, 60, 200) if row < 70 else (110, 180, 230)
    assert scanlate_ink.sampled_ink_fade(page, {"x": 10, "y": 5, "w": 140, "h": 140}) is None


def test_a_thick_balloon_outline_round_the_box_is_not_read_as_a_fade():
    page = np.full((160, 160, 3), 255, np.uint8)
    page[20:30, 20:140] = (60, 90, 180)
    page[130:140, 20:140] = (90, 170, 220)
    page[20:140, 20:30] = (75, 130, 200)
    page[20:140, 130:140] = (75, 130, 200)
    assert scanlate_ink.sampled_ink_fade(page, {"x": 10, "y": 10, "w": 140, "h": 140}) is None


def test_a_dark_dull_end_still_counts_when_the_other_end_is_a_real_colour():
    fade = scanlate_ink.sampled_ink_fade(_faded_page((90, 70, 50), (190, 100, 190)), BOX)
    assert fade is not None


def test_the_fade_recolours_the_drawn_lettering_from_top_to_bottom():
    from PIL import ImageDraw
    before = Image.new("RGB", (120, 60), "white")
    after = before.copy()
    ImageDraw.Draw(after).rectangle((10, 5, 110, 55), fill=(230, 120, 30))
    scanlate_ink._fade_lettering(before, after, (230, 120, 30), (120, 40, 200))
    assert after.getpixel((60, 6))[2] < 80      # still orange at the top
    assert after.getpixel((60, 54))[2] > 150    # purple at the bottom
    assert after.getpixel((2, 2)) == (255, 255, 255)  # paper is left alone


def test_a_hand_set_colour_beats_a_sampled_fade(tmp_path):
    src, out = tmp_path / "page.png", str(tmp_path / "out.png")
    cv2.imwrite(str(src), _faded_page((30, 120, 230), (200, 40, 120)))
    region = dict(BOX, kind="bubble", translated_text="Hello there", source_text="안녕", skip=0,
                  text_color="#00ff00")
    scanlate_render.process_page(str(src), [region], out, match_color=True)
    rendered = np.asarray(Image.open(out).convert("RGB")).astype(int)
    green = (rendered[:, :, 1] > 200) & (rendered[:, :, 0] < 60) & (rendered[:, :, 2] < 60)
    assert green.any()


@pytest.mark.parametrize("angle", [0.0, 6.0])
def test_a_faded_original_is_lettered_as_a_fade(tmp_path, monkeypatch, angle):
    monkeypatch.setattr(scanlate_render.scanlate_tilt, "estimate_text_angle", lambda page, box: angle)
    src, out = tmp_path / "page.png", str(tmp_path / "out.png")
    page = np.full((200, 320, 3), 255, np.uint8)
    for row in range(50, 110):
        share = (row - 50) / 59
        page[row, 50:230] = [round(t * (1 - share) + b * share) for t, b in zip((30, 120, 230), (200, 40, 120))]
    cv2.imwrite(str(src), page)
    region = {"x": 20, "y": 20, "w": 240, "h": 120, "kind": "bubble", "translated_text": "Hello there",
              "source_text": "안녕", "skip": 0}
    scanlate_render.process_page(str(src), [region], out, match_color=True)
    rendered = np.asarray(Image.open(out).convert("RGB")).astype(int)
    coloured = (rendered.max(axis=2) - rendered.min(axis=2)) > 60
    rows = np.where(coloured.any(axis=1))[0]
    top = rendered[rows.min() + 1][coloured[rows.min() + 1]].mean(axis=0)
    bottom = rendered[rows.max() - 1][coloured[rows.max() - 1]].mean(axis=0)
    assert top[0] > bottom[0] + 15 and bottom[2] > top[2] + 30


def test_a_dent_in_the_balloon_does_not_pull_the_text_off_centre():
    mask = np.zeros((60, 100), bool)
    mask[5:55, 5:95] = True
    mask[15:45, 75:95] = False  # hatching bites the right edge
    assert scanlate_render._without_small_dents(mask)[30, 90]


def test_the_notch_between_two_lobes_is_kept():
    mask = np.zeros((60, 100), bool)
    mask[5:55, 5:40] = True
    mask[5:55, 60:95] = True
    assert not scanlate_render._without_small_dents(mask)[30, 50]
    assert scanlate_render._without_small_dents(None) is None


def _dented_mask():
    mask = np.zeros((60, 100), bool)
    mask[5:55, 5:95] = True
    mask[15:45, 75:95] = False
    return mask


def test_a_toned_dent_is_filled_when_the_page_is_known():
    page = np.full((60, 100), 250, np.uint8)
    page[15:45, 75:95] = 150  # grey tone on the balloon's paper
    assert scanlate_render._without_small_dents(_dented_mask(), page, np.zeros((60, 100), bool))[30, 90]


def test_a_dent_of_art_strokes_beside_a_jagged_balloon_is_kept():
    page = np.full((60, 100), 250, np.uint8)
    page[15:45:3, 75:95] = 40  # the spikes of a burst balloon, light between the strokes
    assert not scanlate_render._without_small_dents(_dented_mask(), page, np.zeros((60, 100), bool))[30, 90]


def test_a_dent_of_lettering_cut_by_the_page_edge_is_filled():
    mask = np.zeros((60, 100), bool)
    mask[0:55, 5:95] = True
    mask[0:20, 35:65] = False  # the top line of lettering, cut in half by the top of the page
    page = np.full((60, 100), 250, np.uint8)
    page[0:20:3, 35:65] = 40
    nowhere = np.zeros((60, 100), bool)
    top = nowhere.copy()
    top[0, :] = True
    assert not scanlate_render._without_small_dents(mask, page, nowhere, nowhere)[10, 50]
    assert scanlate_render._without_small_dents(mask, page, nowhere, top)[10, 50]


def test_a_notch_over_dark_art_is_kept():
    page = np.full((60, 100), 250, np.uint8)
    page[15:45, 75:95] = 60  # the night sky beside a lobe
    assert not scanlate_render._without_small_dents(_dented_mask(), page, None)[30, 90]


def test_a_notch_over_the_page_beyond_the_outline_is_kept():
    page = np.full((60, 100), 250, np.uint8)
    outside = np.zeros((60, 100), bool)
    outside[15:45, 77:100] = True  # white page past a pale outline, reaching the box edge
    assert not scanlate_render._without_small_dents(_dented_mask(), page, outside)[30, 90]


def test_balloon_text_stays_off_the_art_in_the_notch_beside_it(tmp_path):
    src, out = tmp_path / "page.png", str(tmp_path / "out.png")
    page = np.full((260, 420, 3), 40, np.uint8)
    # Two lobes of a balloon meeting in a notch of dark art
    balloon = np.array([[30, 30], [140, 30], [200, 110], [260, 30], [390, 30], [390, 230], [30, 230]])
    cv2.fillPoly(page, [balloon], (255, 255, 255))
    art = np.ones(page.shape[:2], np.uint8)
    cv2.fillPoly(art, [balloon], 0)
    cv2.putText(page, "TEXT HERE", (150, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
    cv2.imwrite(str(src), page)
    region = {"x": 20, "y": 20, "w": 380, "h": 220, "kind": "bubble", "skip": 0, "font_size": 40,
              "translated_text": "The reason I was able to grow up without going astray"}
    scanlate_render.process_page(str(src), [region], out)
    rendered = np.asarray(Image.open(out).convert("L")).astype(int)
    assert not (np.abs(rendered - 40) > 20)[art > 0].any()


def _tailed_mask():
    mask = np.zeros((120, 200), np.uint8)
    mask[:80] = 1
    cv2.fillPoly(mask, [np.array([[20, 79], [60, 79], [30, 119]])], 1)
    return mask.astype(bool)


def test_a_line_keeps_clear_of_the_edge_of_a_balloon_with_a_tail():
    img = Image.new("RGB", (200, 120), "white")
    box = {"x": 0, "y": 0, "w": 200, "h": 120}
    report = {}
    scanlate_text_layout.render_text_in_box(img, box, "Unnie, how did you feel", font_size=24,
                                       mask=_tailed_mask(), report=report)
    ink = np.flatnonzero((np.asarray(img.convert("L")) < 128).any(axis=0))
    pad = 0.2 * report["size"]
    assert ink.min() >= pad and ink.max() <= 199 - pad


def test_a_narrow_balloon_with_a_tail_keeps_its_text_at_the_comfortable_size():
    word = "Honest!!"
    comfort = scanlate_tuning.TYPESET_COMFORT_PX
    path = scanlate_fonts._find_font(None)
    font = ImageFont.truetype(path, comfort) if path else ImageFont.load_default(comfort)
    left, _, right, _ = ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox((0, 0), word, font=font)
    width = right - left + 4
    mask = np.zeros((80, width), np.uint8)
    mask[:40] = 1
    cv2.fillPoly(mask, [np.array([[2, 39], [width // 2, 39], [4, 79]])], 1)
    assert scanlate_text_layout._has_notch(mask.astype(bool))
    img = Image.new("RGB", (width, 80), "white")
    report = {}
    scanlate_text_layout.render_text_in_box(img, {"x": 0, "y": 0, "w": width, "h": 80}, word,
                                       font_size=comfort, mask=mask.astype(bool), report=report)
    assert report["size"] == comfort


def test_a_line_in_a_balloon_without_a_notch_may_reach_its_outline_rather_than_shrink():
    text = "Unnie, how did you feel"
    path = scanlate_fonts._find_font(None)
    font = ImageFont.truetype(path, 24) if path else ImageFont.load_default(24)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    left, _, right, _ = probe.textbbox((0, 0), text, font=font)
    width = right - left + 4
    img = Image.new("RGB", (width, 40), "white")
    report = {}
    scanlate_text_layout.render_text_in_box(img, {"x": 0, "y": 0, "w": width, "h": 40}, text,
                                       font_size=24, mask=np.ones((40, width), bool), report=report)
    assert report["size"] == 24


def _round_balloon(hatched_corner, cut=120):
    yy, xx = np.mgrid[:325, :311]
    mask = ((xx - 155) / 150.0) ** 2 + ((yy - 162) / 158.0) ** 2 <= 1
    if hatched_corner:
        mask &= (xx - 155) + (155 - yy) < cut  # hatching cut off the upper right on a diagonal
    return mask


def _line_centres(mask, rect_layout):
    from PIL import Image, ImageDraw, ImageFont
    draw = ImageDraw.Draw(Image.new("RGB", (311, 325)))
    laid = scanlate_text_layout._layout_balloon_text(
        draw, "Me? Why?", mask, 28, lambda sz: ImageFont.load_default(sz), rect_layout)
    return [(left + right) / 2 for _, left, right, _ in laid[1]]


def test_hatching_cut_off_one_side_does_not_pull_the_text_off_the_balloon_centre():
    for rect_layout in (False, True):
        centres = _line_centres(_round_balloon(True, 100), rect_layout)
        assert all(abs(c - 155) < 4 for c in centres), (rect_layout, centres)


def test_a_cut_that_leaves_the_mask_nearly_full_width_is_still_seen():
    mask = _round_balloon(False)
    yy, xx = np.mgrid[:325, :311]
    mask &= (xx - 155) + (155 - yy) < 120  # shallower cut: the bounding box stays full width
    cols = np.nonzero(mask.any(axis=0))[0]
    assert cols[-1] - cols[0] > 0.9 * 311
    assert scanlate_text_layout._symmetrised(mask) is not None


def test_a_balloon_that_is_already_centred_is_laid_out_as_before():
    mask = _round_balloon(False)
    assert scanlate_text_layout._symmetrised(mask) is None


def test_a_narrow_balloon_a_pixel_or_two_off_centre_is_left_alone():
    mask = np.zeros((124, 66), bool)
    mask[5:119, 4:60] = True  # centre of mass 2 px off the box centre: 3% of 66 is 2 px
    assert scanlate_text_layout._symmetrised(mask) is None


def test_a_cut_that_would_move_the_text_across_the_balloon_is_left_as_it_is():
    mask = _round_balloon(True, 40)  # deep cut: centring would move the line 60 px of 311
    for rect_layout in (False, True):
        centres = _line_centres(mask, rect_layout)
        assert all(c < 140 for c in centres), (rect_layout, centres)


def test_centring_is_refused_when_it_puts_text_over_dark_pixels():
    from PIL import Image, ImageDraw, ImageFont
    text = "I never said that, did I? Think again!"
    mask = _round_balloon(True, 100)
    draw = ImageDraw.Draw(Image.new("RGB", mask.shape[::-1]))

    def centres(dark):
        laid = scanlate_text_layout._layout_balloon_text(
            draw, text, mask, 28, lambda sz: ImageFont.load_default(sz), False, dark=dark)
        inside.append(all(mask[top + 4:top + 28, left:right].all() for _, left, right, top in laid[1]))
        return [(left + right) / 2 for _, left, right, _ in laid[1]]

    inside: list = []
    assert all(abs(c - 155) < 4 for c in centres(np.zeros(mask.shape, bool)))  # hatching: light
    dark = np.zeros(mask.shape, bool)
    dark[:, 150:] = True  # art where the centred lines would reach
    assert min(centres(dark)) < 140
    assert inside == [False, True]          # set in the balloon's own free part, not across the art


def test_centring_falls_back_to_the_symmetric_core_when_the_full_mirror_reaches_art():
    from PIL import Image, ImageDraw, ImageFont
    text = "I understand. It's hard to believe."
    mask = _round_balloon(False)
    mask[:, :50] = False  # outline close on the left: mirroring would add 50 px that are not balloon
    draw = ImageDraw.Draw(Image.new("RGB", mask.shape[::-1]))
    laid = scanlate_text_layout._layout_balloon_text(
        draw, text, mask, 28, lambda sz: ImageFont.load_default(sz), False, dark=~mask)
    assert all(abs((left + right) / 2 - 155) < 4 for _, left, right, _ in laid[1])
    assert all(mask[:, int(left):int(right)].any() for _, left, right, _ in laid[1])


def test_speech_is_bold_a_thought_is_lighter_and_signs_keep_their_own_face():
    from scanlate import scanlate
    style = {"suggested_style": "handwritten"}
    assert scanlate._font_category({"kind": "bubble"}, style) == "bold"
    assert scanlate._font_category({"kind": "thought"}, style) == "regular"
    assert scanlate._font_category({"kind": "narration"}, style) == "bold"
    assert scanlate._font_category({"kind": "sign"}, style) == "handwritten"


def test_a_page_with_a_fading_balloon_is_lettered_to_the_end(tmp_path):
    page = np.vstack([_faded_page((30, 120, 230), (200, 40, 120))] * 2)
    src, out = tmp_path / "in.png", tmp_path / "out.png"
    cv2.imwrite(str(src), page)
    regions = [dict(BOX, id=i + 1, y=20 + 100 * i, kind="bubble", translated_text="HELLO", font_size=20)
               for i in range(2)]
    notes: list = []
    scanlate_render.process_page(str(src), regions, str(out), match_color=True, notes=notes)
    lettered = np.asarray(Image.open(out).convert("L"))
    assert (lettered[20:70, 20:140] < 200).any() and (lettered[120:170, 20:140] < 200).any()
