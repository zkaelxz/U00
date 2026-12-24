"""A translated sound effect is glossed beside the art, never over it, and only when asked for."""

import numpy as np
import pytest

pytest.importorskip("PIL")
from PIL import Image

from scanlate import scanlate_sfx
from services import scanlate_run_service as run_svc
from tests.saved_settings import patch_setting


def _sfx(**kw):
    return {"x": 100, "y": 100, "w": 80, "h": 60, "kind": "sfx", "skip": False,
            "source_text": "털썩", "translated_text": "thud", **kw}


def test_only_a_translated_sound_effect_left_as_it_is_is_glossed():
    assert scanlate_sfx.is_glossed(_sfx())
    assert not scanlate_sfx.is_glossed(_sfx(translated_text=""))
    assert not scanlate_sfx.is_glossed(_sfx(skip=True))
    assert not scanlate_sfx.is_glossed(_sfx(include_sfx=True))      # replaced like a bubble instead
    assert not scanlate_sfx.is_glossed(_sfx(kind="bubble"))


def test_the_gloss_lands_beside_the_effect_and_leaves_its_lettering_alone():
    page = Image.new("RGB", (400, 300), (90, 90, 90))
    region = _sfx()
    scanlate_sfx.draw_gloss(page, region)
    pixels = page.load()
    inside = [pixels[x, y] for x in range(100, 180) for y in range(100, 160)]
    assert set(inside) == {(90, 90, 90)}
    assert any(pixels[x, y] != (90, 90, 90) for x in range(180, 400) for y in range(95, 165))


def test_a_gloss_at_the_page_edge_stays_on_the_page():
    page = Image.new("RGB", (200, 120), "white")
    scanlate_sfx.draw_gloss(page, _sfx(x=130, y=70, w=70, h=50, translated_text="thump thump"))
    assert page.getbbox() is not None and page.getpixel((0, 0)) == (255, 255, 255)


@pytest.mark.parametrize("on, sent", [(False, []), (True, ["0"])])
def test_sound_effects_join_the_translation_request_only_with_the_setting(monkeypatch, on, sent):
    patch_setting(monkeypatch, "scanlate_sfx_gloss", on)
    asked = {}

    def by_id(keyed, engine, drama, **kw):
        asked.update(keyed)
        return {k: "thud" for k in keyed}, None

    from scanlate import scanlate_translate
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", by_id)
    region = _sfx(translated_text="")
    ok, _ = run_svc._translate([region], object(), "claude", {}, None, "", 1, [])
    assert ok and list(asked) == sent
    assert region["translated_text"] == ("thud" if on else "")


def test_gloss_uses_sampled_ink_colour_when_page_bgr_given(monkeypatch):
    """The English gloss inherits the SFX's ink colour when the original page is available."""
    from scanlate import scanlate_ink
    monkeypatch.setattr(scanlate_ink, "sampled_ink_color", lambda page_bgr, box: (0, 100, 255))
    fill, stroke = scanlate_sfx._gloss_colours(_sfx(), page_bgr=np.zeros((100, 100, 3), np.uint8))
    assert fill == (0, 100, 255)
    assert stroke == (255, 255, 255)   # dark ink → white outline


def test_gloss_falls_back_to_white_on_black_without_page_bgr():
    fill, stroke = scanlate_sfx._gloss_colours(_sfx(), page_bgr=None)
    assert fill == (255, 255, 255)
    assert stroke == (0, 0, 0)


def test_gloss_light_ink_gets_dark_outline(monkeypatch):
    from scanlate import scanlate_ink
    monkeypatch.setattr(scanlate_ink, "sampled_ink_color", lambda page_bgr, box: (255, 230, 200))
    fill, stroke = scanlate_sfx._gloss_colours(_sfx(), page_bgr=np.zeros((100, 100, 3), np.uint8))
    assert fill == (255, 230, 200)
    assert stroke == (0, 0, 0)         # light ink → black outline


@pytest.mark.parametrize("gloss_art, drawn", [(True, 1), (False, 0)])
def test_art_taken_for_a_sign_gets_no_small_english_unless_the_setting_is_on(monkeypatch, tmp_path, gloss_art, drawn):
    cv2 = pytest.importorskip("cv2")
    from scanlate import scanlate_render
    src, out = str(tmp_path / "page.png"), str(tmp_path / "out.png")
    cv2.imwrite(src, np.full((200, 300, 3), 90, np.uint8))
    sign = {"x": 40, "y": 40, "w": 80, "h": 40, "kind": "sign", "translated_text": "Eyes.",
            "source_text": "目", "skip": False, "font_size": 18}
    monkeypatch.setattr(scanlate_render, "_split_art_signs", lambda page, regions, _mask: ([], list(regions)))
    seen = []
    monkeypatch.setattr(scanlate_sfx, "draw_gloss", lambda *a, **kw: seen.append(1))
    scanlate_render.process_page(src, [sign], out, gloss_art=gloss_art)
    assert len(seen) == drawn


def test_a_gloss_beside_a_large_art_region_is_set_larger_than_beside_a_small_one():
    def drawn_height(side):
        page = Image.new("RGB", (900, 900), (90, 90, 90))
        scanlate_sfx.draw_gloss(page, _sfx(x=50, y=50, w=side, h=side, translated_text="BOOM"))
        return page.convert("L").point(lambda v: 255 if v != 90 else 0).getbbox()[3] - \
            page.convert("L").point(lambda v: 255 if v != 90 else 0).getbbox()[1]
    assert drawn_height(300) > drawn_height(80)
