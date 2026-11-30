"""Sound-effect lettering is sized to its own box: filled when the box is roomy, contained when it is tight."""
import pytest

pytest.importorskip("cv2")
np = pytest.importorskip("numpy")
from PIL import Image, ImageDraw  # noqa: E402

from scanlate import scanlate_render  # noqa: E402

PAPER = (235, 200, 60)


def _ribbons(tmp_path, texts):
    img = Image.new("RGB", (520, 420), (60, 90, 150))
    draw = ImageDraw.Draw(img)
    rects = [(20, 20, 110, 380), (160, 20, 110, 380), (300, 150, 200, 110)]
    boxes = []
    for (x, y, w, h), text in zip(rects, texts):
        draw.rounded_rectangle((x, y, x + w, y + h), radius=18, fill=PAPER)
        draw.text((x + 25, y + h // 2 - 20), "XX", fill=(30, 30, 30))
        boxes.append(dict(x=x + 8, y=y + 8, w=w - 16, h=h - 16, kind="sfx", include_sfx=True, language="zh",
                          source_text="点赞", translated_text=text, font_size=24, label=None))
    src = tmp_path / "in.png"
    out = tmp_path / "out.png"
    img.save(src)
    scanlate_render.process_page(str(src), boxes, str(out), match_color=True)
    return np.asarray(Image.open(out).convert("RGB")).astype(int), boxes


def _ink(page, box):
    area = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    ys, xs = np.nonzero(area.sum(axis=2) < 200)
    return xs, ys


def test_a_short_word_in_a_tall_ribbon_fills_its_width_and_stays_inside(tmp_path):
    page, boxes = _ribbons(tmp_path, ["LIKE", "FAV", "PLACEHOLDER"])
    xs, _ = _ink(page, boxes[0])
    assert xs.max() - xs.min() >= 0.6 * boxes[0]["w"]


def test_a_long_word_in_a_short_ribbon_stays_inside_the_box(tmp_path):
    page, boxes = _ribbons(tmp_path, ["LIKE", "FAV", "PLACEHOLDER"])
    box = boxes[2]
    xs, _ = _ink(page, box)
    assert xs.size > 0
    for x0 in (box["x"] - 8, box["x"] + box["w"]):
        strip = page[box["y"]:box["y"] + box["h"], x0:x0 + 8]
        assert not (strip.sum(axis=2) < 200).any()


def test_a_phrase_in_a_tall_ribbon_is_not_shrunk_to_the_size_of_the_source_glyphs(tmp_path):
    page, boxes = _ribbons(tmp_path, ["Like this post", "FAV", "PLACEHOLDER"])
    _, ys = _ink(page, boxes[0])
    assert ys.max() - ys.min() >= 0.3 * boxes[0]["h"]
