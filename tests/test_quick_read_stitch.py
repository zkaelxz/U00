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
    assert [c["key"] for c in out] == ["p0", "p2"] and out[1] is pages[2]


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


def test_a_pair_of_pages_over_the_readers_size_stays_apart():
    pages = [_page("p0", height=1900), _page("p1", height=1900)]
    assert quick_read_stitch.stitch(pages, 12 * 1024 * 1024) == pages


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
    import page_capture_checks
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
