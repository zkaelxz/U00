import numpy as np
import pytest
from PIL import Image

pytest.importorskip("cv2")

from scanlate import scanlate_balloons, scanlate_render, scanlate_room, scanlate_tuning  # noqa: E402

BOX = {"x": 100, "y": 60, "w": 40, "h": 100, "kind": "bubble", "kind_rule": "light"}


def _paper(size=(220, 300)):
    return np.full(size, 255, np.uint8)


def _whole(box):
    return np.ones((box["h"], box["w"]), bool)


def _drawn_box(page, box, text, mask, monkeypatch, size=30):
    """The report of one lettered box: its lines' areas and size, on `page`."""
    monkeypatch.setattr(scanlate_render, "_layout_mask", lambda *_a: mask)
    placed: list = []
    region = {**box, "id": 1, "translated_text": text, "font_size": size}
    scanlate_render._letter_balloons(Image.fromarray(page).convert("RGB"), "p.png", [region], page, None, None, [None],
                                     placed=placed)
    return placed[0]


def test_a_drawing_in_a_balloon_is_no_room_for_its_text():
    page, box = _paper(), dict(BOX, w=150, h=120)
    page[140:170, 120:150] = 0
    page[70:74, 110:114] = 0                      # a speck that an erase left
    room = scanlate_room.clear_of_drawings(page, box, _whole(box))
    assert not room[80:110, 20:50].any() and room[:70].all() and room[:, 60:].all()


def test_hatching_all_over_a_balloon_is_no_drawing():
    page, box = _paper(), dict(BOX, w=150, h=120)
    page[70:170, 110:240] = 0
    assert scanlate_room.clear_of_drawings(page, box, _whole(box)).all()


def test_floating_text_may_use_blank_paper_up_to_a_drawing_and_to_its_neighbours_box():
    page = _paper()
    page[:, 80:83] = 0
    neighbour = {"x": 160, "y": 90, "w": 60, "h": 60}
    wide, room = scanlate_room.on_blank_paper(page, BOX, _whole(BOX), [neighbour])[0]
    assert 83 < wide["x"] < 100 and 140 < wide["x"] + wide["w"] < 160
    assert wide["y"] < 60 and wide["y"] + wide["h"] > 160
    assert room.shape == (wide["h"], wide["w"]) and room.all()


def test_a_column_beside_a_drawing_can_still_grow_in_the_half_that_is_free():
    page = _paper()
    page[130:220, 60:100] = page[130:220, 140:180] = 0
    rooms = scanlate_room.on_blank_paper(page, BOX, _whole(BOX), [])
    assert max(box["w"] for box, _ in rooms) >= 100
    for box, _ in rooms:
        assert (page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]] == 255).all()


def test_a_long_column_can_grow_beside_its_top_when_a_drawing_starts_above_the_middle():
    page, box = np.full((420, 300), 255, np.uint8), dict(BOX, h=270)
    page[165:420, :90] = page[165:420, 150:] = 0
    page[90:94, 150:153] = 90                     # a speck that the erase left
    assert max(room["w"] for room, _ in scanlate_room.on_blank_paper(page, box, _whole(box), [])) >= 150


def test_the_dots_of_a_screen_are_no_blank_paper():
    page = _paper()
    page[::10, 145::10] = 90
    assert all(box["x"] + box["w"] <= 145 for box, _ in scanlate_room.on_blank_paper(page, BOX, _whole(BOX), []))


@pytest.mark.parametrize("box", [dict(BOX, x=-5), dict(BOX, y=200)])
def test_a_box_that_leaves_the_page_does_not_grow(box):
    assert scanlate_room.on_blank_paper(_paper(), box, _whole(box), []) == []


def test_small_floating_text_is_set_larger_on_the_paper_round_it_but_not_that_of_a_balloon(monkeypatch):
    floating = _drawn_box(_paper(), BOX, "Something extraordinary", _whole(BOX), monkeypatch)
    balloon = _drawn_box(_paper(), dict(BOX, kind_rule="detector"), "Something extraordinary", _whole(BOX), monkeypatch)
    assert floating["size"] > balloon["size"]


@pytest.mark.comic_face
def test_tiny_floating_text_on_art_goes_across_its_whole_box(monkeypatch):
    page = np.random.default_rng(0).integers(0, 255, (220, 300)).astype(np.uint8)
    box = dict(BOX, w=110)
    dented = _whole(box)
    dented[:, 47:63] = False                      # a line of the art, as the balloon finder sees it
    words = "You can just be a ghost member"
    on_art = _drawn_box(page, box, words, dented, monkeypatch)
    kept = _drawn_box(page, dict(box, kind_rule="detector"), words, dented, monkeypatch)
    assert on_art["size"] > kept["size"]


def test_floating_text_does_not_go_over_art_for_a_size_that_splits_a_word(monkeypatch):
    page = np.random.default_rng(0).integers(0, 255, (260, 300)).astype(np.uint8)
    box = dict(BOX, w=70, h=120)
    beside_the_art = _whole(box)
    beside_the_art[:, :18] = False
    kept = _drawn_box(page, box, "Dammit... I can't think straight", beside_the_art, monkeypatch)
    assert not any(line["text"].endswith("-") for line in kept["lines"])


def test_floating_text_whose_middle_a_balloon_takes_goes_into_the_free_part(monkeypatch):
    page, box = _paper((300, 300)), dict(BOX, y=20, w=100, h=200)
    mask = _whole(box)
    mask[:115] = mask[:, 65:] = False
    drawn = _drawn_box(page, box, "CUT OFF", mask, monkeypatch, 50)
    assert drawn["size"] >= 13
    assert all(ln["x"] + ln["w"] <= 100 + 65 and ln["y"] >= 20 + 110 for ln in drawn["lines"])


def test_tiny_floating_text_on_art_keeps_off_the_balloon_beside_it(monkeypatch):
    page = np.random.default_rng(0).integers(0, 255, (220, 300)).astype(np.uint8)
    box = dict(BOX, w=110)
    dented = _whole(box)
    dented[:, 47:63] = False
    monkeypatch.setattr(scanlate_render, "_layout_mask", lambda *_a: dented)
    regions = [{**box, "id": 1, "translated_text": "You can just be a ghost member", "font_size": 30},
               {"x": 190, "y": 60, "w": 60, "h": 90, "id": 2, "kind": "sign", "translated_text": "Bar", "font_size": 12}]
    placed: list = []
    scanlate_render._letter_balloons(Image.fromarray(page).convert("RGB"), "p.png", regions, page, None, None,
                                     [None, None], placed=placed)
    assert placed[0]["size"] >= 13 and all(ln["x"] + ln["w"] <= 190 for ln in placed[0]["lines"])


@pytest.mark.parametrize("others,left", [
    ([], (100, 60, 40, 100)),
    ([{"x": 0, "y": 150, "w": 300, "h": 50}], (100, 60, 40, 90)),
    ([{"x": 90, "y": 0, "w": 15, "h": 300}, {"x": 90, "y": 0, "w": 100, "h": 70}], (105, 70, 35, 90)),
    ([{"x": 110, "y": 100, "w": 20, "h": 20}], None),
])
def test_a_box_gives_way_to_what_stands_beside_it_but_not_to_half_of_it(others, left):
    found = scanlate_room.beside(BOX, others)
    assert (found and (found["x"], found["y"], found["w"], found["h"])) == left


def test_a_planned_page_keeps_the_room_that_the_original_letters_stand_in(monkeypatch):
    page, box = _paper((300, 300)), dict(BOX, w=150, h=120, kind_rule="detector")
    page[90:130, 150:190] = 0                     # a letter that the finished page no longer has
    monkeypatch.setattr(scanlate_render, "_layout_mask", lambda *_a: _whole(box))
    region = {**box, "id": 1, "translated_text": "Placeholder words here", "font_size": 24}
    placed: dict = {}
    for plan_only, ground in ((True, page), (False, _paper((300, 300)))):
        placed[plan_only] = []
        scanlate_render._letter_balloons(Image.fromarray(ground).convert("RGB"), "p.png", [region], ground, None, None,
                                         [None], placed=placed[plan_only], plan_only=plan_only)
    assert placed[True] == placed[False]


def test_a_long_column_on_the_picture_gets_room_beside_it_for_a_readable_size(monkeypatch):
    page = np.random.default_rng(0).integers(0, 255, (400, 300)).astype(np.uint8)
    column = {"x": 130, "y": 40, "w": 40, "h": 280, "kind": "sign", "kind_confidence": 0.5}
    words = 'But this... is the wrong kind of "death"!'
    on_art = _drawn_box(page, column, words, None, monkeypatch, 50)
    plate = _drawn_box(page, dict(column, kind_confidence=0.9), words, None, monkeypatch, 50)
    assert on_art["size"] >= 1.5 * plate["size"]
    assert all(130 - 24 <= ln["x"] and ln["x"] + ln["w"] <= 170 + 24 for ln in on_art["lines"])


def test_a_column_on_the_picture_does_not_go_over_the_text_beside_it(monkeypatch):
    page = np.random.default_rng(0).integers(0, 255, (400, 300)).astype(np.uint8)
    column = {"x": 130, "y": 40, "w": 40, "h": 280, "kind": "sign", "kind_confidence": 0.5, "id": 1, "font_size": 50,
              "translated_text": 'But this... is the wrong kind of "death"!'}
    placed: list = []
    scanlate_render._letter_balloons(Image.fromarray(page).convert("RGB"), "p.png", [column], page, None, None, [None],
                                     placed=placed, standing=[{"x": 174, "y": 60, "w": 30, "h": 200}])
    assert placed[0]["size"] > 8
    assert all(ln["x"] + ln["w"] <= 174 for ln in placed[0]["lines"])


def test_the_page_reader_names_the_text_that_stands_beside_the_balloons(tmp_path):
    Image.new("RGB", (300, 200), (255, 255, 255)).save(tmp_path / "p.png")
    balloon = {"x": 20, "y": 20, "w": 60, "h": 40, "kind": "bubble", "translated_text": "OK"}
    beside = [{**balloon, "x": 100, "kind": "caption"}, {**balloon, "x": 180, "skip": True},
              {**balloon, "x": 240, "translated_text": ""}]
    page = np.full((200, 300, 3), 255, np.uint8)
    found = scanlate_render._read_lettering(str(tmp_path / "p.png"), page, [balloon, *beside], False, None)
    assert found.standing == beside


def test_a_balloon_moved_to_its_letters_is_not_left_standing_in_its_old_box(tmp_path, monkeypatch):
    # Its old box holds that very text: standing, it would keep the text from growing at all.
    Image.new("RGB", (300, 200), (255, 255, 255)).save(tmp_path / "p.png")
    balloon = {"x": 20, "y": 20, "w": 120, "h": 80, "kind": "bubble", "translated_text": "Woof"}
    beside = {**balloon, "x": 200, "w": 60, "kind": "caption", "translated_text": ""}
    monkeypatch.setattr(scanlate_render.scanlate_text_mask, "at_its_letters",
                        lambda page, mask, b, inside: {**b, "x": 50, "y": 40, "w": 30, "h": 20, "kind_rule": "light"}
                        if b["x"] == 20 else b)
    page = np.full((200, 300, 3), 255, np.uint8)
    found = scanlate_render._read_lettering(str(tmp_path / "p.png"), page, [balloon, beside], False, None,
                                            text_mask=np.zeros((200, 300), bool))
    assert found.standing == [beside]


@pytest.mark.comic_face
def test_text_in_an_outline_guessed_from_the_picture_goes_into_the_free_half(monkeypatch):
    page, box = _paper((300, 300)), dict(BOX, y=20, w=60, h=220)
    page[130:, ::4] = page[130::4] = 0
    page[20:130, 150:] = 90
    room = _whole(box)
    guessed = _drawn_box(page, dict(box, kind_rule=None, kind_confidence=0.6), "This pressure!!", room, monkeypatch, 50)
    named = _drawn_box(page, dict(box, kind_rule="detector"), "This pressure!!", room, monkeypatch, 50)
    assert guessed["size"] >= 13 and guessed["size"] >= named["size"]
    assert all(ln["y"] + ln["h"] <= 134 for ln in guessed["lines"])


def test_text_in_a_guessed_outline_does_not_go_over_text_left_as_drawn(monkeypatch):
    page = np.random.default_rng(0).integers(0, 255, (220, 300)).astype(np.uint8)
    box = {"x": 100, "y": 60, "w": 110, "h": 100, "kind": "bubble", "kind_confidence": 0.6, "id": 1, "font_size": 30,
           "translated_text": "You can just be a ghost member"}
    room, placed = _whole(box), []
    room[:, 47:63] = False
    monkeypatch.setattr(scanlate_render, "_layout_mask", lambda *a: room)
    scanlate_render._letter_balloons(Image.fromarray(page).convert("RGB"), "p.png", [box], page, None, None, [None],
                                     placed=placed, standing=[{"x": 170, "y": 60, "w": 40, "h": 100}])
    assert max(ln["x"] + ln["w"] for ln in placed[0]["lines"]) <= 170


def test_only_an_outline_found_by_its_strokes_passes_for_a_guess():
    guesses = [shape for shape, sure in scanlate_balloons._SHAPE_CONFIDENCE.items()
               if scanlate_room.is_guessed_outline({"kind_confidence": sure})]
    assert guesses == ["outlined_interior"]


def test_a_widened_column_stays_on_the_page():
    box = scanlate_room.widened({"x": 5, "y": 0, "w": 50, "h": 300}, 70)
    assert (box["x"], box["w"]) == (0, 70)


def _column_between(left_edge: int, right_edge: int):
    """A narrow box of letters on paper that a dark drawing ends on both sides."""
    page = _paper((220, 300))
    page[:, :left_edge] = page[:, right_edge:] = 0
    return page, {"x": left_edge + 1, "y": 60, "w": right_edge - left_edge - 2, "h": 90, "kind": "bubble"}


@pytest.mark.comic_face
def test_speech_without_a_balloon_is_set_larger_on_the_paper_round_it(monkeypatch):
    box = {"x": 130, "y": 50, "w": 25, "h": 100, "kind": "bubble"}
    on_paper = _drawn_box(_paper(), box, "Something extraordinary", None, monkeypatch)
    on_art = _drawn_box(np.random.default_rng(0).integers(0, 255, (220, 300)).astype(np.uint8), box,
                        "Something extraordinary", None, monkeypatch)
    assert on_paper["size"] >= 1.5 * on_art["size"]


@pytest.mark.parametrize("gap", [30, 26])
def test_a_word_wider_than_its_column_keeps_off_the_drawings_beside_it(monkeypatch, gap):
    page, box = _column_between(120, 120 + gap)
    drawn = _drawn_box(page, box, "Which should we take?", None, monkeypatch)
    over = scanlate_tuning.TYPESET_OVERFLOW_PX
    assert all(box["x"] - over <= ln["x"] and ln["x"] + ln["w"] <= box["x"] + box["w"] + over for ln in drawn["lines"])


def test_a_word_wider_than_its_column_stays_readable_where_only_a_screen_lies_beside_it(monkeypatch):
    page = _paper()
    page[::4, ::4] = page[1::4, ::4] = page[::4, 1::4] = page[1::4, 1::4] = 0
    drawn = _drawn_box(page, {"x": 130, "y": 60, "w": 28, "h": 60, "kind": "bubble"}, "Which should we take?", None,
                       monkeypatch)
    assert drawn["size"] >= 8
    middles = [ln["x"] + ln["w"] / 2 for ln in drawn["lines"]]
    assert all(abs(middle - (130 + 14)) <= 3 for middle in middles)


def test_a_text_that_fits_no_room_is_still_lettered(monkeypatch):
    page = _paper((220, 300))
    page[:, :110] = page[:, 179:] = 0
    drawn = _drawn_box(page, {"x": 130, "y": 60, "w": 29, "h": 19, "kind": "thought"},
                       "I take we No! circumstances a take of No!", None, monkeypatch)
    assert drawn["size"] >= 6 and drawn["lines"]


def test_speech_without_a_balloon_keeps_its_glow_when_it_is_kept_off_a_drawing(monkeypatch):
    page = np.random.default_rng(0).integers(90, 255, (220, 300)).astype(np.uint8)
    page[:, :129] = page[:, 161:] = 0
    glowed = []
    halo = scanlate_render._draw_with_halo
    monkeypatch.setattr(scanlate_render, "_draw_with_halo", lambda *a, **k: (glowed.append(a[1]), halo(*a, **k)))
    _drawn_box(page, {"x": 130, "y": 60, "w": 30, "h": 60, "kind": "bubble", "kind_rule": "detector"},
               "Which should we take?", None, monkeypatch)
    assert glowed


def _caption_room(page, room, text="*hesitates*", others=()):
    img = Image.fromarray(page).convert("RGB")
    gray = np.asarray(img.convert("L"))
    return scanlate_render._roomier_caption(img, gray, room, text, {"fill": (20, 20, 30), "glow": None}, None, list(others))


@pytest.mark.comic_face
def test_a_caption_that_would_come_out_tiny_gets_the_blank_ground_round_it():
    page = np.full((300, 400), 230, np.uint8)
    room = {"x": 150, "y": 100, "w": 108, "h": 87}
    wider = _caption_room(page, room)
    assert wider["w"] > 1.5 * room["w"]


@pytest.mark.comic_face
def test_it_stops_short_of_a_drawing_and_of_another_text():
    page = np.full((300, 400), 230, np.uint8)
    page[80:200, 90:110] = 60                        # a face to the left
    room = {"x": 150, "y": 100, "w": 108, "h": 87}
    wider = _caption_room(page, room, others=[{"x": 300, "y": 80, "w": 80, "h": 120}])
    assert wider["x"] >= 110 and wider["x"] + wider["w"] <= 300 and wider["w"] > room["w"]


def test_a_caption_that_is_already_readable_keeps_its_room():
    page = np.full((300, 400), 230, np.uint8)
    room = {"x": 100, "y": 100, "w": 200, "h": 100}
    assert _caption_room(page, room, text="Hm") == room


def test_asterisks_round_a_sound_word_are_not_drawn():
    assert scanlate_render._without_stage_marks("*hesitates*") == "hesitates"
    assert scanlate_render._without_stage_marks("Sob") == "Sob"
    assert scanlate_render._without_stage_marks("**") == "**"
