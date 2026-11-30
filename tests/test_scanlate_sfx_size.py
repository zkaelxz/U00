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


def test_the_rim_of_a_ribbon_is_left_exactly_as_drawn(tmp_path):
    img = Image.new("RGB", (400, 400), (250, 245, 240))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((100, 40, 242, 288), radius=20, fill=PAPER, outline=(40, 40, 40), width=3)
    draw.text((150, 150), "XX", fill=(30, 30, 30))
    src, out = tmp_path / "in.png", tmp_path / "out.png"
    img.save(src)
    box = dict(x=100, y=40, w=143, h=249, kind="sfx", include_sfx=True, language="zh", source_text="点赞",
               translated_text="Like this post", font_size=64, label=None)
    scanlate_render.process_page(str(src), [box], str(out), match_color=True)
    before, after = np.asarray(img).astype(int), np.asarray(Image.open(out).convert("RGB")).astype(int)
    margin = np.ones(before.shape[:2], bool)
    pad_x, pad_y = int(143 * 0.1), int(249 * 0.1)
    margin[40 + pad_y:289 - pad_y, 100 + pad_x:243 - pad_x] = False
    assert (np.abs(before - after).sum(axis=2)[margin] > 0).sum() == 0


def test_a_dark_ribbon_with_a_notch_gets_no_glow_behind_its_lettering(tmp_path, monkeypatch):
    img = Image.new("RGB", (400, 400), (250, 245, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 40, 242, 288), fill=(25, 25, 25))
    draw.polygon([(100, 288), (171, 150), (242, 288)], fill=(250, 245, 240))   # a deep notch under the lettering
    speckle = np.random.default_rng(1).random((249, 143)) < 0.15   # faint ghosts the erase left on the fill
    ground = np.asarray(img).copy()
    ground[40:289, 100:243][speckle] = (70, 70, 70)
    img = Image.fromarray(ground)
    draw = ImageDraw.Draw(img)
    draw.text((150, 70), "XX", fill=(240, 240, 240))
    src, out = tmp_path / "in.png", tmp_path / "out.png"
    img.save(src)
    box = dict(x=100, y=40, w=143, h=249, kind="sfx", include_sfx=True, language="zh", source_text="点赞",
               translated_text="Like this post", font_size=64, label=None)
    scanlate_render.process_page(str(src), [box], str(out), match_color=True)
    page = np.asarray(Image.open(out).convert("L")).astype(int)
    beside = page[90:190, 103:112]   # dark fill beside the lettering, inside a glow's reach
    assert beside.max() < 80
