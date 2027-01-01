"""Quick read: a tall pair read as two parts and put back at its own seam."""
import io

import numpy as np
from PIL import Image

from comic import page_capture_checks
from services import extension_bridge_service as bridge
from services import quick_read_pairs

WIDTH, UPPER, LOWER, CUT = 200, 600, 500, 700


def _strip():
    rows = np.arange(UPPER + LOWER, dtype=np.uint16)
    picture = np.stack([(rows * 7) % 256, (rows * 3) % 256, np.full_like(rows, 90)], axis=1).astype(np.uint8)
    return Image.fromarray(np.repeat(picture[:, None, :], WIDTH, axis=1))


def _png(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _pair():
    strip = _strip()
    pages = []
    for key, role, box in (("p0", "upper", (0, 0, WIDTH, UPPER)), ("p1", "lower", (0, UPPER, WIDTH, UPPER + LOWER))):
        pages.append({"key": key, "url": f"u/{key}", "content_type": "image/png", "pair_role": role,
                      "pair_cut": CUT, "content": _png(strip.crop(box))})
    return strip, pages


def _answer(image, regions=()):
    """What reading `image` would answer when the page is redrawn exactly as it was."""
    width, height = Image.open(io.BytesIO(image["content"])).size
    return {"typeset": True, "typeset_image": page_capture_checks.jpeg_data_url(io.BytesIO(image["content"])),
            "width": width, "height": height, "regions": list(regions), "notes": []}


def _read(pages, translate, saved=lambda image: None, job=None):
    kept = []
    outs = quick_read_pairs.read_pair(pages[0], pages[1], job or {}, (None, None), translate, saved,
                                      lambda image, result: kept.append((image["key"], result)))
    return outs, kept


def test_the_two_redraws_cut_at_the_seam_are_the_two_pages_as_they_were():
    strip, pages = _pair()
    outs, kept = _read(pages, lambda image, turn: ("page", _answer(image)))
    for (outcome, page), box, source in zip(outs, ((0, 0, WIDTH, UPPER), (0, UPPER, WIDTH, UPPER + LOWER)), pages):
        assert outcome == "page" and (page["width"], page["height"]) == (WIDTH, box[3] - box[1])
        shown = Image.open(io.BytesIO(__import__("base64").b64decode(page["typeset_image"].split(",", 1)[1])))
        want = np.asarray(Image.open(io.BytesIO(source["content"])).convert("RGB"), dtype=int)
        assert shown.size == (WIDTH, box[3] - box[1])
        # JPEG twice over: the rows must line up, so the average miss stays small.
        assert np.abs(np.asarray(shown.convert("RGB"), dtype=int) - want).mean() < 6
        assert page["key"] == source["key"] and page["pair_half"] is True
    assert [key for key, _ in kept] == ["p0", "p1"]


def test_each_part_is_read_cut_at_the_gutter_not_at_the_seam():
    _, pages = _pair()
    heights = []
    _read(pages, lambda image, turn: heights.append(Image.open(io.BytesIO(image["content"])).size[1])
          or ("page", _answer(image)))
    assert heights == [CUT, UPPER + LOWER - CUT]


def test_regions_move_to_their_own_page_and_one_across_the_seam_is_split():
    _, pages = _pair()
    top = {"x": 5, "y": 100, "w": 50, "h": 20}
    across = {"x": 5, "y": 590, "w": 50, "h": 20}   # rows 590..610 of the strip, the seam is at 600
    low = {"x": 5, "y": 50, "w": 50, "h": 20}       # row 750 of the strip, 150 of the lower page

    def translate(image, turn):
        height = Image.open(io.BytesIO(image["content"])).size[1]
        return "page", _answer(image, [top, across] if height == CUT else [low])
    outs, _ = _read(pages, translate)
    assert [(r["y"], r["h"]) for r in outs[0][1]["regions"]] == [(100, 20), (590, 10)]
    assert [(r["y"], r["h"]) for r in outs[1][1]["regions"]] == [(0, 10), (150, 20)]


def test_a_part_that_failed_leaves_both_pages_read_alone():
    _, pages = _pair()
    sent = []

    def translate(image, turn):
        sent.append(len(image["content"]))
        return ("failed", {"error": "x"}) if len(sent) == 2 else ("page", _answer(image))
    outs, kept = _read(pages, translate)
    assert [o[0] for o in outs] == ["page", "page"] and not kept
    assert sent[2:] == [len(pages[0]["content"]), len(pages[1]["content"])]


def test_a_stopped_run_stops_both_pages_without_reading_on():
    _, pages = _pair()
    calls = []
    outs, _ = _read(pages, lambda image, turn: calls.append(1) or ("stopped", None))
    assert [o[0] for o in outs] == ["stopped", "stopped"] and len(calls) == 1


def test_a_page_already_read_alone_keeps_the_pair_apart():
    _, pages = _pair()
    sent = []
    alone = {"typeset_image": "x", "width": WIDTH, "height": UPPER, "regions": []}
    _read(pages, lambda image, turn: sent.append(len(image["content"])) or ("page", _answer(image)),
          saved=lambda image: alone if image["key"] == "p0" else None)
    assert sent == [len(pages[0]["content"]), len(pages[1]["content"])]


def test_a_saved_half_of_a_pair_brings_the_pair_back_together():
    _, pages = _pair()
    sent = []
    half = {"typeset_image": "x", "width": WIDTH, "height": UPPER, "regions": [], "pair_half": True}
    outs, _ = _read(pages, lambda image, turn: sent.append(Image.open(io.BytesIO(image["content"])).size[1])
                    or ("page", _answer(image)), saved=lambda image: half if image["key"] == "p0" else None)
    assert sent == [CUT, UPPER + LOWER - CUT] and outs[1][1]["pair_half"] is True


def test_a_redo_reads_the_pair_again_whatever_was_saved():
    _, pages = _pair()
    sent = []
    outs, _ = _read(pages, lambda image, turn: sent.append(1) or ("page", _answer(image)),
                    saved=lambda image: {"typeset_image": "x"}, job={"redo": True})
    assert len(sent) == 2 and outs[0][1]["pair_half"] is True


def test_a_part_with_no_redraw_leaves_both_pages_read_alone():
    _, pages = _pair()
    sent = []

    def translate(image, turn):
        sent.append(1)
        answer = _answer(image)
        if len(sent) == 1:
            answer.pop("typeset_image")
        return "page", answer
    outs, kept = _read(pages, translate)
    assert len(sent) == 4 and not kept and all("pair_half" not in o[1] for o in outs)


def test_a_saved_half_beside_a_page_read_alone_reads_the_pair_together():
    _, pages = _pair()
    sent = []
    saved = {"p0": {"typeset_image": "x", "pair_half": True}, "p1": {"typeset_image": "x"}}
    _read(pages, lambda image, turn: sent.append(Image.open(io.BytesIO(image["content"])).size[1]) or ("page", _answer(image)),
          saved=lambda image: saved[image["key"]])
    assert sent == [CUT, UPPER + LOWER - CUT]


def test_a_pair_that_must_be_read_alone_is_not_cut():
    _, pages = _pair()
    sent = []
    outs = quick_read_pairs.read_pair(pages[0], pages[1], {}, (None, None),
                                      lambda image, turn: sent.append(len(image["content"])) or ("page", _answer(image)),
                                      lambda image: None, lambda image, result: None, allowed=False)
    assert sent == [len(pages[0]["content"]), len(pages[1]["content"])] and len(outs) == 2


def test_a_fatal_answer_from_the_lower_part_is_reported_on_the_lower_page():
    _, pages = _pair()

    def translate(image, turn):
        if Image.open(io.BytesIO(image["content"])).size[1] == CUT:
            return "page", _answer(image)
        return "fatal", {"key": "p1", "error": "x"}
    outs, _ = _read(pages, translate)
    assert [o[0] for o in outs] == ["stopped", "fatal"] and outs[1][1]["key"] == "p1"


def test_a_part_that_came_back_as_the_original_leaves_the_pair_read_alone():
    _, pages = _pair()
    sent = []

    def translate(image, turn):
        sent.append(1)
        answer = _answer(image)
        if len(sent) == 1:
            answer.pop("typeset")
        return "page", answer
    outs, kept = _read(pages, translate)
    assert len(sent) == 4 and not kept


def test_a_top_edge_cut_by_the_page_before_stays_marked_on_the_upper_part():
    _, pages = _pair()
    pages[0]["cut_edges"] = ("top",)
    marks = []
    _read(pages, lambda image, turn: marks.append(image.get("cut_edges")) or ("page", _answer(image)))
    assert marks == [("top",), None]


def test_unit_ends_pairs_only_a_marked_upper_and_lower_of_one_cut():
    _, pages = _pair()
    plain = {"key": "p2", "content": b""}
    assert quick_read_pairs.unit_ends(pages + [plain], 0) == 2
    assert quick_read_pairs.unit_ends(pages + [plain], 1) == 1
    assert quick_read_pairs.unit_ends([pages[0], plain], 0) == 1
    assert quick_read_pairs.unit_ends([pages[0], dict(pages[1], pair_cut=CUT + 1)], 0) == 1


def test_a_chapter_run_answers_every_page_in_order_with_a_pair_between_two_plain_pages(monkeypatch):
    _, pair = _pair()
    for page, key in zip(pair, ("p4", "p5")):
        page["key"], page["url"] = key, f"u/{key}"
    plain = [{"key": f"s{i}", "url": f"u/s{i}", "content_type": "image/png", "content": _png(Image.new("RGB", (WIDTH, 100)))}
             for i in range(2)]
    decoded = [plain[0], *pair, plain[1]]
    monkeypatch.setattr(bridge, "_translate_one", lambda image, job, turn: (
        "page", {**_answer(image), "key": image["key"], "url": image["url"]}))
    monkeypatch.setattr(bridge, "_quick_read_key", lambda image, job: image["key"])
    monkeypatch.setattr(bridge, "_quick_read_url_key", lambda image, job: None)
    monkeypatch.setattr(bridge, "_cached_quick_read", lambda key: None)
    monkeypatch.setattr(bridge, "_disk_cached", lambda key: None)
    monkeypatch.setattr(bridge, "_remember_quick_read", lambda key, result: None)
    monkeypatch.setattr(bridge, "_remember_on_disk", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge.quick_read_runs, "page_finished", lambda *args, **kwargs: None)
    monkeypatch.setattr(bridge, "_run_cancelled", lambda run_id: False)
    job = {"store": False, "run_id": "r", "source_url": "", "drama_id": None, "source_language": "", "reader": None, "typeset": True}
    seen = []
    outcomes = bridge._translate_all(decoded, job, seen.append)
    assert [o[0] for o in outcomes] == ["page"] * 4
    assert [o[1]["key"] for o in outcomes] == ["s0", "p4", "p5", "s1"]
    assert sorted(p["key"] for p in seen) == ["p4", "p5", "s0", "s1"]
    assert [o[1]["height"] for o in outcomes] == [100, UPPER, LOWER, 100]


def test_a_part_is_read_without_its_pages_address():
    # Saved under the page's address, a part would be served as the whole page on the next visit.
    _, pages = _pair()
    for page in pages:
        page.update(fetch_url=f"https://img.example/{page['key']}.png", fetch_origin="https://site.example")
    seen = []
    outs, _ = _read(pages, lambda image, turn: (seen.append(image), ("page", _answer(image)))[1])
    assert len(seen) == 2 and not any(k in part for part in seen for k in ("fetch_url", "fetch_origin"))
    assert [page["pair_half"] for _, page in outs] == [True, True]


def test_a_lower_page_a_pixel_narrower_is_still_put_back_as_a_pair():
    # Its part is scaled to the upper's width, so its height in the stack is not its own height.
    strip, pages = _pair()
    narrower = strip.crop((0, UPPER, WIDTH, UPPER + LOWER)).resize((WIDTH - 1, LOWER + 7))
    pages[1]["content"] = _png(narrower)
    calls = []
    outs, kept = _read(pages, lambda image, turn: (calls.append(1), ("page", _answer(image)))[1])
    assert len(calls) == 2 and [outcome for outcome, _ in outs] == ["page", "page"]
    assert [page["pair_half"] for _, page in outs] == [True, True] and [key for key, _ in kept] == ["p0", "p1"]
