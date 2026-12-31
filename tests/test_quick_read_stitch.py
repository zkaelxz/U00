"""Joining consecutive webtoon slices into chunks for Quick read."""
import io

from PIL import Image

from services import extension_bridge_service as bridge
from services import quick_read_stitch


def _slice(key, width=800, height=700, colour=(200, 200, 200)):
    out = io.BytesIO()
    image = Image.new("RGB", (width, height), colour)
    # Stripes, so the blank-page check does not reject the picture.
    for x in range(0, width, 40):
        image.paste((0, 0, 0), (x, 0, x + 10, height))
    image.save(out, "PNG")
    return {"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()}


def _size(image):
    return Image.open(io.BytesIO(image["content"])).size


def test_slices_join_in_order_up_to_the_height():
    slices = [_slice(f"k{i}", height=600, colour=(100 + i * 20, 0, 0)) for i in range(5)]
    chunks = quick_read_stitch.stitch(slices, 12 * 1024 * 1024, target_height=2000)
    assert [c["key"] for c in chunks] == ["k0", "k3"]
    assert chunks[0]["merged_keys"] == ["k1", "k2"] and chunks[1]["merged_keys"] == ["k4"]
    assert _size(chunks[0]) == (800, 1800) and _size(chunks[1]) == (800, 1200)
    # Order: the first slice's colour is at the top, the third's at the bottom.
    img = Image.open(io.BytesIO(chunks[0]["content"]))
    assert img.getpixel((20, 5))[0] == 100 and img.getpixel((20, img.size[1] - 5))[0] == 140
    # Drawing crosses every slice edge, so the full chunk is cut where it is and both sides say so.
    assert chunks[0]["cut_edges"] == ("bottom",) and chunks[1]["cut_edges"] == ("top",)


def _plain_slice(key, height=600, drawn_rows=(), outline_rows=()):
    """A slice of plain paper with a drawn band over `drawn_rows`, or only a balloon's two thin
    side outlines over `outline_rows` (a balloon crossing its edge between lines of lettering)."""
    out = io.BytesIO()
    image = Image.new("RGB", (800, height), (250, 250, 250))
    for x in range(0, 800, 40):
        image.paste((0, 0, 0), (x, height // 3, x + 10, 2 * height // 3))
    for top, bottom in drawn_rows:
        for x in range(0, 800, 40):
            image.paste((0, 0, 0), (x, top, x + 10, bottom))
    for top, bottom in outline_rows:
        for x in (200, 600):
            image.paste((0, 0, 0), (x, top, x + 3, bottom))
    image.save(out, "PNG")
    return {"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()}


def test_a_full_chunk_ends_at_the_last_slice_edge_nothing_crosses():
    # k2|k3 is where the height runs out, but a balloon crosses it; k1|k2 is plain paper.
    slices = [_plain_slice("k0"), _plain_slice("k1"), _plain_slice("k2", drawn_rows=[(580, 600)]),
              _plain_slice("k3", drawn_rows=[(0, 20)]), _plain_slice("k4")]
    chunks = quick_read_stitch.stitch(slices, 12 * 1024 * 1024, target_height=2000)
    assert [c["key"] for c in chunks] == ["k0", "k2"]
    assert chunks[0]["merged_keys"] == ["k1"] and chunks[1]["merged_keys"] == ["k3", "k4"]
    assert not any(c.get("cut_edges") for c in chunks)


def test_a_different_width_or_tall_or_missing_picture_stays_alone():
    tall = _slice("tall", height=1500)
    narrow = _slice("narrow", width=400)
    unread = {"key": "u", "url": "x", "content_type": "", "content": None}
    images = [_slice("a"), _slice("b"), tall, narrow, unread, _slice("c")]
    out = quick_read_stitch.stitch(images, 12 * 1024 * 1024)
    assert [i["key"] for i in out] == ["a", "tall", "narrow", "u", "c"]
    assert out[0]["merged_keys"] == ["b"]
    assert out[1] is tall and out[2] is narrow and out[3] is unread


def test_a_failed_join_leaves_the_slices(monkeypatch):
    monkeypatch.setattr(quick_read_stitch, "_join", lambda parts: (_ for _ in ()).throw(MemoryError()))
    images = [_slice("a"), _slice("b")]
    assert quick_read_stitch.stitch(images, 12 * 1024 * 1024) == images


def test_a_chunk_over_the_byte_cap_leaves_the_slices():
    images = [_slice("a"), _slice("b")]
    assert quick_read_stitch.stitch(images, 10) == images


def test_chunk_releases_every_slice_claim_when_it_fails():
    chunk = {"key": "a", "run_claim": ["d1", "d2"]}
    bridge._runs_seen["r"] = {"d1": "a", "d2": "b", "d3": "c"}
    bridge._release_unread([chunk], [("failed", {})], "r")
    assert bridge._runs_seen["r"] == {"d3": "c"}
    bridge._runs_seen.pop("r")


def test_health_says_slices_can_be_joined(isolated_db):
    assert bridge.health_payload()["stitch_slices"] is True


def _run(monkeypatch, payload, images):
    from services import page_server
    seen = []

    def fake(content, content_type, **kwargs):
        seen.append(Image.open(io.BytesIO(content)).size)
        return {"regions": [], "seconds": {}}

    monkeypatch.setattr(page_server, "translate_image", fake)
    answer = bridge.run_images({"drama_id": None, "store": False, **payload}, images)
    return seen, answer


def _wire(slices):
    import base64
    return [{"data": base64.b64encode(s["content"]).decode(), "content_type": "image/png", "key": s["key"]}
            for s in slices]


def test_quick_read_joins_only_when_asked(isolated_db, monkeypatch):
    slices = [_slice(f"k{i}", height=600, colour=(i * 30, 9, 9)) for i in range(3)]
    seen, answer = _run(monkeypatch, {"stitch": True, "filter_pages": False}, _wire(slices))
    assert seen == [(800, 1800)]
    assert answer["pages"][0]["key"] == "k0" and answer["pages"][0]["merged_keys"] == ["k1", "k2"]
    seen, answer = _run(monkeypatch, {"filter_pages": False, "run_id": "r2"},
                        _wire([_slice(f"j{i}", height=600, colour=(i * 30 + 1, 9, 9)) for i in range(3)]))
    assert seen == [(800, 600)] * 3
    assert all("merged_keys" not in p for p in answer["pages"])


def test_a_saved_send_is_never_joined(isolated_db, monkeypatch):
    import db
    drama = db.create_drama(title_en="Sample")
    slices = [_slice(f"s{i}", height=600, colour=(i * 30 + 5, 9, 9)) for i in range(2)]
    seen, _answer = _run(monkeypatch, {"stitch": True, "store": True, "drama_id": drama,
                                       "filter_pages": False}, _wire(slices))
    assert seen == [(800, 600)] * 2


def _page(key, height=1130, stripes_from=0, colour=(250, 250, 250)):
    """A page-shaped picture with dark stripes from column `stripes_from` every 40 px."""
    out = io.BytesIO()
    image = Image.new("RGB", (800, height), colour)
    for x in range(stripes_from, 800, 40):
        image.paste((0, 0, 0), (x, 0, x + 10, height))
    image.save(out, "PNG")
    return {"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()}


def test_whole_comic_pages_are_never_joined():
    # Each page's drawing stops at its edge: the stripes do not line up across the seams.
    pages = [_page(f"p{i}", stripes_from=i * 13, colour=(i * 60, 0, 0)) for i in range(3)]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024) == pages


def test_two_pages_a_drawing_runs_across_are_joined():
    # A strip cut into page-shaped pictures through a balloon: read apart, each half came back
    # line by line.
    pages = [_page("p0"), _page("p1")]
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0"] and out[0]["merged_keys"] == ["p1"]
    assert _size(out[0]) == (800, 2260) and "cut_edges" not in out[0]


def test_a_joined_pair_of_pages_is_never_joined_to_a_third():
    pages = [_page("p0"), _page("p1"), _page("p2")]
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0", "p2"] and out[0]["merged_keys"] == ["p1"]
    # The seam between the pair and the third page has drawing across it, so both sides name it as cut.
    assert out[1]["content"] == pages[2]["content"] and out[1]["cut_edges"] == ("top",)
    assert out[0]["cut_edges"] == ("bottom",)


def test_two_pairs_of_pages_with_drawing_across_every_seam_mark_the_seam_between_the_pairs():
    pages = [_page(f"p{i}") for i in range(4)]
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0", "p2"] and [c["merged_keys"] for c in out] == [["p1"], ["p3"]]
    assert out[0]["cut_edges"] == ("bottom",) and out[1]["cut_edges"] == ("top",)


def test_a_seam_between_pairs_with_no_drawing_across_it_is_not_marked():
    pages = [_page("p0"), _page("p1"), _page("p2", stripes_from=20), _page("p3", stripes_from=20)]
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0", "p2"]
    assert not any("cut_edges" in c for c in out)


def test_pages_with_plain_paper_across_the_seam_stay_apart():
    pages = [_page("p0", stripes_from=900), _page("p1", stripes_from=900)]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024) == pages


def test_white_pages_with_a_mark_near_the_edge_stay_apart():
    # The edge rows are plain white on both sides, so nothing runs across; a page number just
    # above the edge must not make them look drawn.
    pages = []
    for key in ("p0", "p1"):
        out = io.BytesIO()
        image = Image.new("RGB", (800, 1130), (255, 255, 255))
        image.paste((0, 0, 0), (390, 1122, 410, 1127))
        image.paste((0, 0, 0), (390, 3, 410, 8))
        image.save(out, "PNG")
        pages.append({"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()})
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024) == pages


def test_a_page_left_alone_by_a_failed_join_can_still_pair_with_the_next(monkeypatch):
    real_join, calls = quick_read_stitch._join, []

    def first_fails(parts):
        calls.append(len(parts))
        if len(calls) == 1:
            raise OSError("no room")
        return real_join(parts)
    monkeypatch.setattr(quick_read_stitch, "_join", first_fails)
    pages = [_page("p0"), _page("p1"), _page("p2")]
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0", "p1"] and out[1]["merged_keys"] == ["p2"]


def _strip_cut_in_two(key_a, key_b, gutter_at=None, height=2300, width=800):
    """Two tall pages of one striped strip, the drawing running across their seam, with a blank
    band (a gutter) at `gutter_at` rows of the joined strip when given."""
    strip = Image.new("RGB", (width, 2 * height), (250, 250, 250))
    for x in range(0, width, 40):
        strip.paste((0, 0, 0), (x, 0, x + 10, 2 * height))
    if gutter_at is not None:
        strip.paste((250, 250, 250), (0, gutter_at, width, gutter_at + 40))
    pages = []
    for key, box in ((key_a, (0, 0, width, height)), (key_b, (0, height, width, 2 * height))):
        out = io.BytesIO()
        strip.crop(box).save(out, "PNG")
        pages.append({"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()})
    return pages


def test_a_pair_over_the_readers_size_is_marked_for_a_cut_at_a_gutter_near_its_seam():
    pages = _strip_cut_in_two("p0", "p1", gutter_at=2100)
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0", "p1"] and not any("merged_keys" in c for c in out)
    assert [c["content"] for c in out] == [p["content"] for p in pages]
    assert [(c["pair_role"], c["pair_cut"]) for c in out] == [("upper", 2120), ("lower", 2120)]
    assert not any("cut_edges" in c for c in out)


def test_a_pair_over_the_readers_size_with_no_gutter_names_the_cut_edges():
    pages = _strip_cut_in_two("p0", "p1")
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [_size(c) for c in out] == [_size(p) for p in pages]
    assert out[0]["cut_edges"] == ("bottom",) and out[1]["cut_edges"] == ("top",)


def test_a_gutter_too_far_from_the_seam_is_not_used():
    pages = _strip_cut_in_two("p0", "p1", gutter_at=1500)
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [_size(c) for c in out] == [_size(p) for p in pages] and out[0]["cut_edges"] == ("bottom",)


def test_a_page_whose_seam_had_no_gutter_still_pairs_with_the_next_one():
    height, width = 2300, 800
    strip = Image.new("RGB", (width, 3 * height), (250, 250, 250))
    for x in range(0, width, 40):
        strip.paste((0, 0, 0), (x, 0, x + 10, 3 * height))
    strip.paste((250, 250, 250), (0, 2 * height - 200, width, 2 * height - 160))   # a gutter only at the second seam
    pages = []
    for i in range(3):
        out = io.BytesIO()
        strip.crop((0, i * height, width, (i + 1) * height)).save(out, "PNG")
        pages.append({"key": f"p{i}", "url": f"u/p{i}", "content_type": "image/png", "content": out.getvalue()})
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["cut_edges"] for c in out[:2]] == [("bottom",), ("top",)] and "cut_edges" not in out[2]
    assert [c.get("pair_role") for c in out] == [None, "upper", "lower"]


def test_a_page_marked_cut_at_its_top_keeps_the_mark_when_joined_to_the_page_below():
    third = _page("p2", height=300)
    pages = _strip_cut_in_two("p0", "p1") + [third]
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0", "p1"] and out[1]["merged_keys"] == ["p2"]
    assert out[0]["cut_edges"] == ("bottom",) and out[1]["cut_edges"] == ("top",)


def test_tall_pages_of_different_widths_are_left_alone():
    narrow = _strip_cut_in_two("p0", "p1", width=700)[0]
    wide = _strip_cut_in_two("p2", "p3")[1]
    assert quick_read_stitch.stitch([narrow, wide], 12 * 1024 * 1024) == [narrow, wide]


def test_a_tall_page_whose_neighbour_never_arrives_is_left_as_it_was():
    page = _strip_cut_in_two("p0", "p1", gutter_at=2100)[0]
    assert quick_read_stitch.stitch([page], 12 * 1024 * 1024) == [page]


def test_landscape_frames_are_never_joined():
    frames = [_slice(f"f{i}", width=1280, height=720, colour=(i * 20, 0, 0)) for i in range(2)]
    assert quick_read_stitch.stitch(frames, 12 * 1024 * 1024) == frames


def test_a_chunk_carries_the_claims_of_its_slices():
    slices = [{**_slice(f"c{i}", height=600), "run_claim": [f"d{i}", f"url:u{i}"]} for i in range(2)]
    assert quick_read_stitch.stitch(slices, 12 * 1024 * 1024)[0]["run_claim"] == ["d0", "url:u0", "d1", "url:u1"]


def test_a_chunk_cut_through_drawing_tells_the_reader_its_cut_edges(isolated_db, monkeypatch):
    seen = []
    from services import page_server

    def fake(content, content_type, **kwargs):
        seen.append(kwargs.get("cut_edges"))
        return {"regions": [], "seconds": {}}

    monkeypatch.setattr(page_server, "translate_image", fake)
    slices = [_slice(f"k{i}", height=600, colour=(100 + i * 20, 9, 9)) for i in range(5)]
    bridge.run_images({"drama_id": None, "store": False, "stitch": True, "filter_pages": False},
                      _wire(slices))
    assert sorted(seen) == [("bottom",), ("top",)]   # pages are read two at a time


def test_lettering_on_a_cut_edge_is_left_as_drawn_and_named():
    from comic import page_capture_checks
    picture = _slice("c", height=2000)["content"]
    bubbles = [{"x": 10, "y": 0, "w": 100, "h": 50}, {"x": 10, "y": 900, "w": 100, "h": 50},
               {"x": 10, "y": 1940, "w": 100, "h": 58}]
    notes = []
    page_capture_checks.leave_cut_lines(bubbles, ("bottom",), picture, notes)
    assert [bool(b.get("skip")) for b in bubbles] == [False, False, True]
    assert len(notes) == 1
    page_capture_checks.leave_cut_lines(bubbles, ("top",), picture, notes)
    assert [bool(b.get("skip")) for b in bubbles] == [True, False, True]
    untouched = [{"x": 10, "y": 0, "w": 100, "h": 50}]
    page_capture_checks.leave_cut_lines(untouched, (), picture, notes)
    assert not untouched[0].get("skip") and len(notes) == 2


def _lettered_picture(height: int, line_rows: list, outline_row=None, ground=255) -> bytes:
    """A picture with dark lettering lines at `line_rows` (start, end) across its middle, and
    optionally a full-width outline row."""
    import io

    from PIL import Image, ImageDraw
    img = Image.new("L", (400, height), ground)
    draw = ImageDraw.Draw(img)
    for start, end in line_rows:
        for x in range(150, 250, 12):
            draw.rectangle([x, start, x + 6, end], fill=0)
    if outline_row is not None:
        draw.rectangle([60, outline_row, 340, outline_row + 4], fill=0)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _bottom_balloon(height: int) -> dict:
    return {"x": 50, "y": height - 260, "w": 300, "h": 260, "source_text": "한국어"}


def test_lettering_clear_of_a_cut_edge_is_read_and_lettering_running_to_it_is_not():
    from comic import page_capture_checks
    clear = _lettered_picture(1000, [(760, 790), (800, 830)])
    runs_on = _lettered_picture(1000, [(760, 790), (800, 830), (900, 930), (960, 990)])
    for picture, left_alone in ((clear, False), (runs_on, True)):
        bubbles = [_bottom_balloon(1000)]
        page_capture_checks.leave_cut_lines(bubbles, ("bottom",), picture, [])
        assert bool(bubbles[0].get("skip")) is left_alone
        assert bool(bubbles[0].get("cut_left")) is left_alone


def test_a_top_edge_is_judged_from_the_top():
    from comic import page_capture_checks
    picture = _lettered_picture(1000, [(180, 210), (220, 250)])
    near = _lettered_picture(1000, [(6, 36), (46, 76)])
    for data, left_alone in ((picture, False), (near, True)):
        bubbles = [{"x": 50, "y": 0, "w": 300, "h": 260, "source_text": "한국어"}]
        page_capture_checks.leave_cut_lines(bubbles, ("top",), data, [])
        assert bool(bubbles[0].get("skip")) is left_alone


def test_a_thin_last_line_cut_by_the_edge_keeps_the_region_left_alone():
    import io

    from PIL import Image, ImageDraw
    from comic import page_capture_checks
    img = Image.new("L", (400, 1000), 255)
    draw = ImageDraw.Draw(img)
    draw.rectangle([195, 980, 199, 999], fill=0)             # a lone "!" running to the edge
    for x in range(150, 250, 12):
        draw.rectangle([x, 900, x + 6, 930], fill=0)         # a full line above it
    out = io.BytesIO()
    img.save(out, "PNG")
    bubbles = [_bottom_balloon(1000)]
    page_capture_checks.leave_cut_lines(bubbles, ("bottom",), out.getvalue(), [])
    assert bubbles[0].get("skip")


def test_a_heavy_bar_at_the_edge_is_not_taken_for_a_closed_balloon():
    from comic import page_capture_checks
    picture = _lettered_picture(1000, [(760, 790)], outline_row=996)
    bubbles = [_bottom_balloon(1000)]
    page_capture_checks.leave_cut_lines(bubbles, ("bottom",), picture, [])
    assert bubbles[0].get("skip")


def test_a_region_with_no_readable_lettering_or_a_dark_ground_stays_left_alone():
    from comic import page_capture_checks
    for picture in (_lettered_picture(1000, []), _lettered_picture(1000, [(760, 790)], ground=40)):
        bubbles = [_bottom_balloon(1000)]
        page_capture_checks.leave_cut_lines(bubbles, ("bottom",), picture, [])
        assert bubbles[0].get("skip")


def test_lettering_left_at_a_cut_edge_still_counts_as_untranslated():
    from services import page_server
    left = {"skip": True, "cut_left": True, "source_text": "한국어"}
    sound = {"skip": True, "source_text": "쿵"}
    empty = {"skip": True, "cut_left": True, "source_text": ""}
    assert page_server._cut_lines_left([left, sound, empty]) == 1
    assert page_server._lines_without_english([left]) == []


def test_a_balloons_thin_outlines_across_a_slice_edge_make_it_no_quiet_edge():
    # The height runs out at k2|k3, which a balloon crosses with only its two side outlines.
    slices = [_plain_slice("k0"), _plain_slice("k1"), _plain_slice("k2", outline_rows=[(560, 600)]),
              _plain_slice("k3", outline_rows=[(0, 40)])]
    chunks = quick_read_stitch.stitch(slices, 12 * 1024 * 1024, target_height=2000)
    assert [c["key"] for c in chunks] == ["k0", "k2"]
    assert chunks[0]["merged_keys"] == ["k1"] and not any(c.get("cut_edges") for c in chunks)


def test_slices_left_unjoined_still_carry_the_cut_edges(monkeypatch):
    monkeypatch.setattr(quick_read_stitch, "_join", lambda parts: (_ for _ in ()).throw(MemoryError()))
    slices = [_slice(f"k{i}", height=600, colour=(100 + i * 20, 0, 0)) for i in range(5)]
    out = quick_read_stitch.stitch(slices, 12 * 1024 * 1024, target_height=2000)
    assert [(i["key"], i.get("cut_edges")) for i in out] == [
        ("k0", None), ("k1", None), ("k2", ("bottom",)), ("k3", ("top",)), ("k4", None)]


def test_the_same_chunk_cut_otherwise_is_remembered_apart(isolated_db):
    job = {"store": False, "source_language": "", "typeset": False, "typeset_style": None,
           "typeset_max_width": None, "member": False, "drama_id": None, "source_url": "",
           "glossary_version": 0, "cover_pages": frozenset()}
    chunk = {"content": b"same bytes"}
    keys = {bridge._quick_read_key(dict(chunk, **extra), job)
            for extra in ({}, {"cut_edges": ("top",)}, {"cut_edges": ("bottom",)})}
    assert len(keys) == 3


def _dark_page(key, caption_rows, width=800, height=1130):
    """A page-shaped picture of flat black with white caption lines over `caption_rows` (row ranges)."""
    out = io.BytesIO()
    image = Image.new("RGB", (width, height), (0, 0, 0))
    for top, bottom in caption_rows:
        image.paste((255, 255, 255), (100, top, 700, bottom))
    image.save(out, "PNG")
    return {"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()}


def _caption_pair():
    # A caption a site cut between two of its lines: each half's lettering ends within 80 px of the seam.
    return [_dark_page("p0", [(1050, 1090)]), _dark_page("p1", [(40, 80)])]


def test_two_black_pages_cut_between_caption_lines_join_when_asked():
    out = quick_read_stitch.stitch(_caption_pair(), 12 * 1024 * 1024, dark_seams=True)
    assert [c["key"] for c in out] == ["p0"] and out[0]["merged_keys"] == ["p1"]
    pages = _caption_pair()
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024, dark_seams=False)[0]["content"] == pages[0]["content"]
    assert [c["key"] for c in quick_read_stitch.stitch(_caption_pair(), 12 * 1024 * 1024)] == ["p0", "p1"]


def test_black_pages_with_lettering_far_from_the_seam_stay_apart():
    pages = [_dark_page("p0", [(300, 340)]), _dark_page("p1", [(700, 740)])]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024, dark_seams=True) == pages


def test_an_unreadable_second_picture_leaves_both_as_they_were_and_raises_nothing():
    pages = [_caption_pair()[0], {"key": "p1", "url": "u/p1", "content_type": "image/png", "content": b"not an image"}]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024, dark_seams=True) == pages
    assert quick_read_stitch.dark_seam_runs_on(pages[0]["content"], b"not an image") is False


def test_the_plain_page_rules_hold_with_dark_seams_on():
    pages = [_page(f"p{i}", stripes_from=i * 13, colour=(i * 60, 0, 0)) for i in range(3)]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024, dark_seams=True) == pages
    pages = [_page("p0", stripes_from=900), _page("p1", stripes_from=900)]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024, dark_seams=True) == pages
    marked = []
    for key in ("p0", "p1"):
        out = io.BytesIO()
        image = Image.new("RGB", (800, 1130), (255, 255, 255))
        image.paste((0, 0, 0), (390, 1122, 410, 1127))
        image.paste((0, 0, 0), (390, 3, 410, 8))
        image.save(out, "PNG")
        marked.append({"key": key, "url": f"u/{key}", "content_type": "image/png", "content": out.getvalue()})
    assert quick_read_stitch.stitch(marked, 12 * 1024 * 1024, dark_seams=True) == marked


def test_a_dark_flat_seam_with_drawing_on_both_sides_is_joined():
    import numpy as np

    def png(pixels):
        buf = io.BytesIO()
        Image.fromarray(pixels).save(buf, "PNG")
        return buf.getvalue()
    width = 100
    black = np.zeros((1400, width, 3), dtype=np.uint8)
    black[650:690, 20:80] = 255       # caption lines either side of the seam
    black[710:750, 20:80] = 255
    assert quick_read_stitch.dark_seam_runs_on(png(black[:700]), png(black[700:])) is True
    glow = black.copy()
    glow[698:700, 20:40] = 200        # glow running right up to the seam on both sides
    glow[700:702, 20:40] = 200
    assert quick_read_stitch.dark_seam_runs_on(png(glow[:700]), png(glow[700:])) is True
    far = black.copy()
    far[650:690] = 0
    far[710:750] = 0
    far[300:340, 20:80] = 255         # drawing nowhere near the seam: a real gap
    far[1100:1140, 20:80] = 255
    assert quick_read_stitch.dark_seam_runs_on(png(far[:700]), png(far[700:])) is False
    white = png(np.full((700, width, 3), 255, np.uint8))
    assert quick_read_stitch.dark_seam_runs_on(white, white) is False


def test_only_korean_and_chinese_runs_join_dark_seams(isolated_db, monkeypatch):
    calls = []
    real = quick_read_stitch.stitch

    def spy(decoded, max_bytes, *args, **kwargs):
        calls.append(kwargs.get("dark_seams"))
        return real(decoded, max_bytes, *args, **kwargs)
    monkeypatch.setattr(quick_read_stitch, "stitch", spy)
    for language, run_id in (("ja", "r-ja"), ("", "r-none"), ("ko", "r-ko"), ("zh", "r-zh")):
        _run(monkeypatch, {"stitch": True, "filter_pages": False, "source_language": language, "run_id": run_id},
             _wire(_caption_pair()))
    assert calls == [False, False, True, True]


def test_separate_black_pages_with_art_near_both_edges_are_still_joined_only_by_the_option():
    # What the option trades off: this pair is indistinguishable from a cut caption, which is why
    # Japanese and unnamed-language runs never turn it on.
    pages = [_dark_page("p0", [(1100, 1120)]), _dark_page("p1", [(10, 30)])]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024) == pages


def test_two_full_height_pages_with_drawing_across_their_seam_join_into_one_picture():
    pages = _strip_cut_in_two("p0", "p1", height=2200, width=760)
    out = quick_read_stitch.stitch(pages, 12 * 1024 * 1024)
    assert [c["key"] for c in out] == ["p0"] and out[0]["merged_keys"] == ["p1"]
    assert "cut_edges" not in out[0] and "pair_role" not in out[0]
