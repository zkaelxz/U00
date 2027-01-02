"""Black lettering in a white rim on dark or toned art is found and painted out whole, rim included."""

import numpy as np
import pytest
from PIL import Image

cv2 = pytest.importorskip("cv2")

from scanlate import (  # noqa: E402
    scanlate_art_text,
    scanlate_lama,
    scanlate_outlined,
    scanlate_render,
    scanlate_room,
    scanlate_tuning,
)

BOX = {"x": 60, "y": 50, "w": 220, "h": 120, "kind": "sign"}
LINES = (("HOUSE", 95), ("TREES", 150))


def _toned(seed=1):
    """A grainy grey wall with a black column and a white star near the box."""
    grain = np.random.default_rng(seed).integers(85, 150, (220, 340), dtype=np.uint8)
    grain[:, 180:230] = 12
    cv2.circle(grain, (310, 190), 9, 255, -1)
    return cv2.cvtColor(grain, cv2.COLOR_GRAY2BGR)


def _lettered(page, missed="", rim=(255, 255, 255)):
    """(`page` with outlined lettering, its strokes and rim, the text mask: the strokes, without the letters
    `missed`, and no rim)."""
    ink, mask = np.zeros(page.shape[:2], np.uint8), np.zeros(page.shape[:2], np.uint8)
    for text, y in LINES:
        for i, letter in enumerate(text):
            for layer in (ink, mask)[:1 if letter in missed else 2]:
                cv2.putText(layer, letter, (70 + 40 * i, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 255, 3)
    lettering = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))) > 0
    drawn = page.copy()
    drawn[lettering] = rim
    drawn[ink > 100] = 0
    return drawn, lettering, mask > 100


@pytest.mark.parametrize("missed", ["", "R"])
def test_the_rim_and_a_letter_that_the_mask_missed_are_found(missed):
    page, lettering, mask = _lettered(_toned(), missed)
    found = scanlate_outlined.outlined_letters(page, BOX, mask)
    assert found is not None and (found & lettering).sum() == lettering.sum()
    near = cv2.dilate(lettering.astype(np.uint8), np.ones((21, 21), np.uint8)) > 0
    assert not (found & ~near).any()              # the star and the wall are left alone


def test_a_small_grey_reading_beside_a_letter_goes_with_it():
    page, _, mask = _lettered(_toned())
    cv2.circle(page, (260, 80), 8, (255, 255, 255), -1)
    cv2.line(page, (257, 80), (263, 80), (140, 140, 140), 3)
    found = scanlate_outlined.outlined_letters(page, BOX, mask)
    assert found is not None and found[74:87, 256:266].mean() > 0.9


def test_lettering_on_white_paper_or_without_a_rim_is_not_taken():
    white = np.full((220, 340, 3), 255, np.uint8)
    page, _, mask = _lettered(white)
    assert scanlate_outlined.outlined_letters(page, BOX, mask) is None
    page, _, mask = _lettered(_toned(), rim=(118, 118, 118))
    assert scanlate_outlined.outlined_letters(page, BOX, mask) is None


def test_lettering_of_the_text_beside_the_box_is_not_taken():
    page, _, mask = _lettered(_toned())
    first_line = dict(BOX, h=55)                  # its margin reaches into the letters of the second
    found = scanlate_outlined.outlined_letters(page, first_line, mask)
    assert found is not None and mask[120:130].any()
    assert found[70:95].any() and not found[125:].any()


def _on_paper(pad, board):
    """(page, box, text mask) of two lines in a small balloon or on a board."""
    page, mask = _toned(), np.zeros((220, 340), np.uint8)
    for text, y in (("HELLO", 100), ("WORLD", 130)):
        cv2.putText(mask, text, (100, y), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 255, 2)
    rows, columns = np.nonzero(mask)
    x0, x1, y0, y1 = int(columns.min()), int(columns.max()), int(rows.min()), int(rows.max())
    paper = np.zeros(mask.shape, np.uint8)
    if board:
        cv2.rectangle(paper, (x0 - pad, y0 - pad), (x1 + pad, y1 + pad), 1, -1)
    else:
        axes = (int((x1 - x0) * 0.65 + pad), int((y1 - y0) * 0.65 + pad))
        cv2.ellipse(paper, ((x0 + x1) // 2, (y0 + y1) // 2), axes, 0, 0, 360, 1, -1)
        page[cv2.dilate(paper, np.ones((5, 5), np.uint8)) > 0] = 0
    page[paper > 0] = 255
    page[mask > 100] = 0
    box = {"x": x0 - 3, "y": y0 - 3, "w": x1 - x0 + 7, "h": y1 - y0 + 7, "kind": "bubble", "kind_rule": "light"}
    return page, box, mask > 100


@pytest.mark.parametrize("board", [True, False])
@pytest.mark.parametrize("pad", [6, 10, 14])
def test_the_paper_of_a_small_balloon_or_a_board_is_no_rim(pad, board):
    page, box, mask = _on_paper(pad, board)
    assert scanlate_outlined.outlined_letters(page, box, mask) is None


def test_a_small_balloon_in_the_box_of_a_caption_keeps_its_outline():
    page, lettering, mask = _lettered(_toned())
    balloon, _, its_mask = _on_paper(10, False)
    wide = np.vstack([page, balloon])
    masks = np.vstack([mask, its_mask])
    found = scanlate_outlined.outlined_letters(wide, dict(BOX, h=330), masks)
    assert found is not None and found[:220][lettering].all() and found[220:][its_mask].all()
    grown = cv2.dilate(its_mask.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    assert not (found[220:] & ~grown).any()


def _with_a_model(monkeypatch, tone=118):
    monkeypatch.setattr(scanlate_lama, "lama_ml_weights_cached", lambda: True)

    def paint(roi, mask, **_):
        out = roi.copy()
        out[mask > 0] = tone
        return out
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", paint)


@pytest.mark.parametrize("kind", ["sign", "caption"])
def test_nothing_of_the_lettering_stays_after_the_erase(monkeypatch, kind):
    _with_a_model(monkeypatch)
    art = _toned()
    page, lettering, mask = _lettered(art, "R")
    if kind == "sign":
        scanlate_render.erase_lettering("", BOX, page, cv2.cvtColor(page, cv2.COLOR_BGR2GRAY), text_mask=mask)
    else:
        monkeypatch.setattr("scanlate.scanlate_inpaint._resolve_inpaint_backend", lambda _: "ml")
        assert scanlate_art_text.paint_out_captions(page, [dict(BOX, kind=kind)], text_mask=mask)
    assert page[lettering].max() < 160 and page[lettering].min() > 5
    far = cv2.dilate(lettering.astype(np.uint8), np.ones((19, 19), np.uint8)) == 0
    assert (page[far] == art[far]).all()


def test_a_failing_model_leaves_the_page_to_the_callers_own_erase(monkeypatch):
    _with_a_model(monkeypatch)

    def fail(*_, **__):
        raise RuntimeError("out of memory")
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", fail)
    page, _, mask = _lettered(_toned())
    before = page.copy()
    assert not scanlate_outlined.erase(page, BOX, mask)
    assert (page == before).all()


@pytest.mark.parametrize("box, stands_on_art", [
    ({"kind": "sign"}, True), ({"kind": "caption"}, True), ({"kind": "bubble", "kind_rule": "light"}, True),
    ({"kind": "bubble", "kind_rule": "detector"}, False), ({"kind": "sfx", "kind_rule": "dark_busy"}, False)])
def test_sound_effects_and_found_balloons_keep_their_own_erase(box, stands_on_art):
    assert scanlate_outlined.may_have_rim(box) is stands_on_art


def test_english_for_outlined_lettering_gets_its_whole_box():
    page = np.full((220, 340), 90, np.uint8)
    page[150:158, 200:210] = 255                  # a speck of the art that passed for the lettering
    assert scanlate_render._lettering_box(page, BOX)["w"] < BOX["w"] / 2
    assert scanlate_render._lettering_box(page, dict(BOX, own_rim=True)) == dict(BOX, own_rim=True)


def _column(monkeypatch, drawn_on=False, **more):
    """(size, lines) of a sentence set over a column of letters on the picture, which is one tone or `drawn_on`."""
    page = np.full((400, 400), 40, np.uint8)
    if drawn_on:
        page[:, ::9] = 200
    column = {"x": 160, "y": 40, "w": 79, "h": 304, "kind": "sign", "kind_confidence": 0.45, "id": 1, "font_size": 50,
              "translated_text": "The gardener claimed to be the keeper of the forgotten greenhouse, abandoned a "
                                 "hundred summers ago.", **more}
    placed = []
    scanlate_render._letter_balloons(Image.fromarray(page).convert("RGB"), "p.png", [column], page, None, None, [None],
                                     placed=placed)
    return placed[0]["size"], [n["text"] for n in placed[0]["lines"]]


def test_an_outlined_column_is_widened_rather_than_cut_into_half_words(monkeypatch):
    size, lines = _column(monkeypatch)
    assert sum(n.endswith("-") for n in lines) > 1
    wider_size, wider = _column(monkeypatch, own_rim=True)
    assert not any(n.endswith("-") for n in wider) and wider_size >= size


@pytest.mark.comic_face
@pytest.mark.parametrize("own_rim", [False, True])
def test_a_column_on_the_picture_is_widened_at_a_readable_size_too(monkeypatch, own_rim):
    """A narrower face fits a column large enough, but only with its words cut."""
    short = {"kind_confidence": scanlate_tuning.ON_ART_SIGN_CONFIDENCE, "own_rim": own_rim, "w": 110, "h": 340,
             "translated_text": "Our preparations are entirely completed."}
    # A context, not monkeypatch.undo(): undo() also takes back the fixture's pin of the comic face, and the
    # second column would then be set in a system face, which is not the comparison this test makes.
    with monkeypatch.context() as patch:
        patch.setattr(scanlate_room, "is_column_over_art", lambda _: False)
        size, lines = _column(monkeypatch, **short)
    assert size >= scanlate_tuning.FLOATING_ROOM_BELOW_PX and sum(n.endswith("-") for n in lines) > 1
    wider_size, wider = _column(monkeypatch, **short)
    assert not any(n.endswith("-") for n in wider) and wider_size >= size


def test_speech_with_no_balloon_round_it_is_widened_rather_than_cut_into_half_words(monkeypatch):
    size, lines = _column(monkeypatch, drawn_on=True, kind="bubble", kind_rule="light", kind_confidence=0.75)
    assert sum(n.endswith("-") for n in lines) <= 1 and size >= scanlate_tuning.FLOATING_ROOM_BELOW_PX


@pytest.mark.parametrize("blank, whole, kept", [((24, 3), (20, 2), 20), ((20, 0), (24, 2), 20), ((20, 0), (22, 0), 20)])
def test_more_room_for_cut_words_is_never_taken_for_larger_letters_with_more_of_them(monkeypatch, blank, whole, kept):
    """`blank` and `whole`: the size and the number of cut words in the blank paper round it and across its box."""
    box = {"x": 100, "y": 100, "w": 100, "h": 100, "kind": "bubble"}
    monkeypatch.setattr(scanlate_room, "on_blank_paper", lambda *_: [(dict(box, x=90, w=120), np.ones((100, 120), bool))])

    def draw(_box, room, _start, report, balance):
        size, cut = blank if room is not None else whole
        report.update(size=size, lines=[{"text": "cut-", "x": 110, "w": 50, "y": 110, "h": 10}] * cut
                      + [{"text": "whole", "x": 110, "w": 50, "y": 110, "h": 10}] * (3 - cut))
    lines = [{"text": t, "x": 110, "w": 50, "y": 110, "h": 10} for t in ("one-", "two-", "three", "four")]
    fit = scanlate_render._roomier(np.full((400, 400), 255, np.uint8), (box, None, 20), [], 24, lines,
                                   scanlate_render.TypesetStyle(), draw)
    assert fit[2] == kept


def test_tilted_english_for_outlined_lettering_is_outlined_too(monkeypatch):
    strokes = []
    monkeypatch.setattr(scanlate_render, "render_text_in_box", lambda *_a, style, **_k: strokes.append(style.stroke))
    monkeypatch.setattr(scanlate_render.scanlate_halo, "over_art", lambda *_: False)
    page, box = Image.new("RGB", (340, 220), (90, 90, 90)), dict(BOX, translated_text="House of trees")
    for own_rim in (False, True):
        scanlate_render._letter_turned_or_effected(page, None, dict(box, own_rim=own_rim), None, 16, None, 8.0, None,
                                                   None, None, scanlate_render.TypesetStyle(), None, None, False)
    assert not strokes[0] and strokes[-1]


def test_a_box_set_by_hand_is_not_widened():
    column = {"x": 0, "y": 0, "w": 40, "h": 200, "kind": "sign", "own_rim": True}
    assert scanlate_room.is_column_over_art(column)
    assert not scanlate_room.is_column_over_art(dict(column, locked=True))
