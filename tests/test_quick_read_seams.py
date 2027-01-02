"""Quick read seams: a balloon cut between two pictures is read once across the seam and pasted into both."""
import time
import base64
import io
import threading

import pytest

pytest.importorskip("PIL")
from PIL import Image

from services import quick_read_seams as seams


def _url(color, size):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def _png(color, size):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


def _picture(key, region_at_bottom=None, region_at_top=None, height=800):
    regions = []
    if region_at_bottom:
        regions.append({"x": 40, "y": height - 60, "w": 200, "h": 60, "source_text": "한글", "translated_text": "Half one"})
    if region_at_top:
        regions.append({"x": 40, "y": 0, "w": 200, "h": 70, "source_text": "한글", "translated_text": "Half two"})
    result = {"width": 300, "height": height, "typeset": True, "typeset_image": _url((255, 255, 255), (300, height)),
              "regions": regions}
    return {"key": key, "content": _png((255, 255, 255), (300, height))}, result


def _window_reader(seen):
    def read(content):
        seen.append(content)
        with Image.open(io.BytesIO(content)) as window:
            rows = window.height // 2
        return {"width": 300, "height": 2 * rows, "typeset_image": _url((10, 10, 10), (300, 2 * rows)),
                "regions": [{"x": 40, "y": rows - 60, "w": 200, "h": 130, "source_text": "한글 한글",
                             "translated_text": "The whole sentence"}]}
    return read


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    seams._entries.clear()
    seams._ready.clear()
    seams._expected.clear()
    monkeypatch.setattr(seams, "HOLD_SECONDS", 0.3)
    yield
    seams._entries.clear()


def test_a_picture_with_nothing_on_its_edges_goes_out_at_once():
    sent = []
    image, result = _picture("p0")
    seams.submit("run-a", image, result, sent.append, object(), lambda c: None)
    assert sent == [result]


def test_the_two_halves_of_a_balloon_across_a_seam_are_joined_and_sent_once_each():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p4", region_at_bottom=True)
    lower_image, lower = _picture("p5", region_at_top=True)
    seams.submit("run-b", upper_image, upper, sent.append, token, _window_reader(seen))
    assert sent == []      # held for its neighbour
    seams.submit("run-b", lower_image, lower, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert len(seen) == 1 and len(sent) == 2
    assert upper["regions"][0]["seam_joined"] and lower["regions"][0]["seam_joined"]
    assert upper["regions"][0]["translated_text"] == "The whole sentence"
    with Image.open(io.BytesIO(base64.b64decode(upper["typeset_image"].split(",", 1)[1]))) as picture:
        assert picture.getpixel((100, 790))[0] < 60     # the window's lettering, inside the balloon box
        assert picture.getpixel((280, 790))[0] > 240    # nothing outside it changed


def test_a_picture_waiting_for_a_neighbour_that_never_comes_goes_out_as_read_after_the_hold():
    sent, token = [], object()
    image, result = _picture("p9", region_at_bottom=True)
    seams.submit("run-c", image, result, sent.append, token, lambda c: pytest.fail("no neighbour"))
    seams.wait(token)
    assert sent == [result] and "seam_joined" not in result["regions"][0]


def test_a_neighbour_with_nothing_on_the_seam_frees_the_waiting_picture_at_once():
    sent, token = [], object()
    upper_image, upper = _picture("p1", region_at_bottom=True)
    lower_image, lower = _picture("p2")
    seams.submit("run-d", upper_image, upper, sent.append, token, lambda c: pytest.fail("nothing to join"))
    timer_free = threading.Event()
    seams.submit("run-d", lower_image, lower, lambda r: (sent.append(r), timer_free.set()), token, lambda c: None)
    seams.wait(token)
    assert {id(r) for r in sent} == {id(upper), id(lower)}


def test_keys_that_name_no_position_are_sent_at_once():
    sent = []
    image, result = _picture("3f9a1c", region_at_bottom=True)
    seams.submit("run-e", image, result, sent.append, object(), lambda c: None)
    assert sent == [result]


def test_address_hash_keys_join_by_the_position_the_extension_sends():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("3f9a1c", region_at_bottom=True)
    lower_image, lower = _picture("b71e02", region_at_top=True)
    upper_image["position"], lower_image["position"] = 4, 5
    seams.submit("run-x", upper_image, upper, sent.append, token, _window_reader(seen))
    assert sent == []      # held for its neighbour, as the phone's pictures are
    seams.submit("run-x", lower_image, lower, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert len(seen) == 1 and len(sent) == 2
    assert upper["regions"][0]["translated_text"] == "The whole sentence"


def test_hash_keyed_pictures_that_are_not_neighbours_are_not_joined():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("3f9a1c", region_at_bottom=True)
    lower_image, lower = _picture("b71e02", region_at_top=True)
    upper_image["position"], lower_image["position"] = 4, 7
    seams.submit("run-y", upper_image, upper, sent.append, token, _window_reader(seen))
    seams.submit("run-y", lower_image, lower, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert seen == [] and len(sent) == 2
    assert upper["regions"][0]["translated_text"] == "Half one"


def test_a_failed_window_leaves_both_pictures_as_read():
    sent, token = [], object()
    upper_image, upper = _picture("p6", region_at_bottom=True)
    lower_image, lower = _picture("p7", region_at_top=True)

    def broken(content):
        raise RuntimeError("no model")
    seams.submit("run-f", upper_image, upper, sent.append, token, broken)
    seams.submit("run-f", lower_image, lower, sent.append, token, broken)
    seams.wait(token)
    assert len(sent) == 2 and "seam_joined" not in upper["regions"][0]


def test_a_picture_between_two_seams_gets_both_joins_whichever_pair_arrives_last():
    sent, seen, token = [], [], object()
    a_image, a = _picture("p10", region_at_bottom=True)
    b_image, b = _picture("p11", region_at_bottom=True, region_at_top=True)
    c_image, c = _picture("p12", region_at_top=True)
    seams.expect("run-g", [a_image, b_image, c_image])      # the requests have all arrived; only the reading is late
    for image, result in ((a_image, a), (c_image, c), (b_image, b)):
        seams.submit("run-g", image, result, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert len(sent) == 3 and len(seen) == 2
    assert [r.get("seam_joined") for r in b["regions"]].count(True) == 2


def test_a_join_that_gives_a_cut_half_its_english_clears_the_missing_line_warning():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p20", region_at_bottom=True)
    lower_image, lower = _picture("p21", region_at_top=True)
    upper["regions"][0].update(translated_text="", untranslated=True)
    upper["untranslated_lines"] = 1
    upper["notes"] = [["warning", "1 line still had no translation after a retry"], ["info", "kept"]]
    seams.submit("run-h", upper_image, upper, sent.append, token, _window_reader(seen))
    seams.submit("run-h", lower_image, lower, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert upper["untranslated_lines"] == 0 and upper["notes"] == [["info", "kept"]]


def _joined_or_not(extra_page_box=None, extra_window_box=None):
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p30", region_at_bottom=True)
    lower_image, lower = _picture("p31", region_at_top=True)
    if extra_page_box:
        lower["regions"].append(extra_page_box)
    read = _window_reader(seen)

    def reader(content):
        answer = read(content)
        if extra_window_box:
            answer["regions"].append({**extra_window_box, "y": answer["height"] // 2 - 20})
        return answer
    seams.submit("run-i", upper_image, upper, sent.append, token, reader)
    seams.submit("run-i", lower_image, lower, sent.append, token, reader)
    seams.wait(token)
    assert len(sent) == 2
    return any(r.get("seam_joined") for r in lower["regions"] + upper["regions"]), lower


def test_a_window_read_that_joins_nothing_says_which_test_its_boxes_failed(monkeypatch):
    lines = []

    class _Log:
        def info(self, message, *args):
            lines.append(message % args)
    monkeypatch.setattr(seams, "get_logger", lambda: _Log())
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p30", region_at_bottom=True)
    lower_image, lower = _picture("p31", region_at_top=True)
    read = _window_reader(seen)

    def empty_window(content):
        return {**read(content), "regions": []}
    seams.submit("run-j", upper_image, upper, sent.append, token, empty_window)
    seams.submit("run-j", lower_image, lower, sent.append, token, empty_window)
    seams.wait(token)
    assert any("not joined, window cut row" in line and "0 across the cut" in line for line in lines)


def test_a_window_read_that_only_found_punctuation_leaves_both_halves_as_read():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p30", region_at_bottom=True)
    lower_image, lower = _picture("p31", region_at_top=True)
    read = _window_reader(seen)

    def junk(content):
        answer = read(content)
        answer["regions"][0]["translated_text"] = "."
        return answer
    seams.submit("run-k", upper_image, upper, sent.append, token, junk)
    seams.submit("run-k", lower_image, lower, sent.append, token, junk)
    seams.wait(token)
    assert not any(r.get("seam_joined") for r in upper["regions"] + lower["regions"])
    assert [r["translated_text"] for r in upper["regions"] + lower["regions"]] == ["Half one", "Half two"]


def test_a_seam_whose_joined_region_covers_a_balloon_of_the_page_is_left_as_read():
    box = {"x": 60, "y": 20, "w": 120, "h": 40, "source_text": "熱搜", "translated_text": "Trending"}
    joined, lower = _joined_or_not(extra_page_box=box)
    assert not joined and box in lower["regions"]


def test_a_seam_whose_joined_region_covers_another_region_of_the_window_is_left_as_read():
    box = {"x": 80, "y": 10, "w": 100, "h": 30, "source_text": "x", "translated_text": "Stray"}
    joined, _ = _joined_or_not(extra_window_box=box)
    assert not joined


def test_a_balloon_next_to_the_joined_region_does_not_stop_the_join():
    box = {"x": 60, "y": 300, "w": 120, "h": 40, "source_text": "x", "translated_text": "Elsewhere"}
    joined, lower = _joined_or_not(extra_page_box=box)
    assert joined and box in lower["regions"]


def test_the_last_picture_of_a_run_goes_out_once_nothing_else_is_in_flight(monkeypatch):
    monkeypatch.setattr(seams, "HOLD_SECONDS", 30.0)
    monkeypatch.setattr(seams, "IDLE_CHECK_SECONDS", 0.05)
    idle = {"now": False}
    monkeypatch.setattr(seams.quick_read_runs, "idle", lambda run_id: idle["now"])
    sent, token = [], object()
    image, result = _picture("p40", region_at_bottom=True)
    seams.submit("run-j", image, result, sent.append, token, _window_reader([]))
    time.sleep(0.2)
    assert sent == []      # another page of the run is still working: its neighbour may be coming
    idle["now"] = True
    seams.wait(token, timeout=2)
    assert len(sent) == 1


def test_a_short_gap_between_two_requests_does_not_free_a_held_picture(monkeypatch):
    monkeypatch.setattr(seams, "HOLD_SECONDS", 30.0)
    monkeypatch.setattr(seams, "IDLE_CHECK_SECONDS", 0.05)
    answers = iter([True, False, False, False, False, False, False, False, False, False])
    monkeypatch.setattr(seams.quick_read_runs, "idle", lambda run_id: next(answers, False))
    sent = []
    image, result = _picture("p50", region_at_bottom=True)
    seams.submit("run-k", image, result, sent.append, object(), _window_reader([]))
    time.sleep(0.4)
    assert sent == []



def _emptied(result, at_top):
    """The cut half the reader found no text in, as the detector boxes it."""
    for r in result["regions"]:
        if (r["y"] == 0) == at_top:
            r["source_text"], r["translated_text"] = "", ""


def test_a_cut_half_with_no_text_read_is_joined_when_the_other_half_was_read():
    for empty_side in ("upper", "lower"):
        sent, seen, token = [], [], object()
        upper_image, upper = _picture("p60", region_at_bottom=True)
        lower_image, lower = _picture("p61", region_at_top=True)
        _emptied(lower if empty_side == "lower" else upper, at_top=empty_side == "lower")
        seams.submit("run-m-" + empty_side, upper_image, upper, sent.append, token, _window_reader(seen))
        seams.submit("run-m-" + empty_side, lower_image, lower, sent.append, token, _window_reader(seen))
        seams.wait(token)
        assert len(seen) == 1 and len(sent) == 2, empty_side
        assert any(r.get("seam_joined") for r in upper["regions"]) and any(r.get("seam_joined") for r in lower["regions"])


def test_two_cut_boxes_with_no_text_read_on_either_side_are_not_joined():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p62", region_at_bottom=True)
    lower_image, lower = _picture("p63", region_at_top=True)
    _emptied(upper, at_top=False)
    _emptied(lower, at_top=True)
    seams.submit("run-n", upper_image, upper, sent.append, token, _window_reader(seen))
    seams.submit("run-n", lower_image, lower, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert seen == [] and len(sent) == 2


def test_an_empty_box_at_the_edge_that_shares_no_width_with_the_other_side_is_not_joined():
    sent, seen, token = [], [], object()
    upper_image, upper = _picture("p64", region_at_bottom=True)
    lower_image, lower = _picture("p65", region_at_top=True)
    _emptied(lower, at_top=True)
    lower["regions"][0]["x"] = 2000      # art at the page's edge elsewhere, not the other half of the balloon
    seams.submit("run-o", upper_image, upper, sent.append, token, _window_reader(seen))
    seams.submit("run-o", lower_image, lower, sent.append, token, _window_reader(seen))
    seams.wait(token)
    assert seen == [] and len(sent) == 2


def test_a_first_picture_does_not_wait_for_an_upper_neighbour_the_run_never_sent():
    sent, token = [], object()
    image, result = _picture("p16", region_at_top=True)
    seams.expect("run-p", [image])
    seams.submit("run-p", image, result, sent.append, token, _window_reader([]))
    assert len(sent) == 1       # out at once: the only edge with text is the top, and p15 was never sent


def test_a_picture_waits_for_an_upper_neighbour_its_run_has_sent():
    sent, token = [], object()
    above_image, _ = _picture("p16", region_at_bottom=True)
    image, result = _picture("p17", region_at_top=True)
    seams.expect("run-q", [above_image, image])
    seams.submit("run-q", image, result, sent.append, token, _window_reader([]))
    assert sent == []


def test_a_picture_keeps_the_position_its_sender_gave_and_ignores_a_bad_one():
    from services import extension_bridge_service as bridge
    data = base64.b64encode(_png((255, 255, 255), (30, 30))).decode()
    got = bridge._decode_images([
        {"key": "a", "data": data, "content_type": "image/png", "position": 3},
        {"key": "b", "data": data, "content_type": "image/png", "position": "3"},
        {"key": "c", "data": data, "content_type": "image/png", "position": True},
        {"key": "d", "data": data, "content_type": "image/png", "position": -1},
    ])
    assert [i.get("position") for i in got] == [3, None, None, None]


def test_two_hash_keyed_pictures_of_one_run_are_joined_through_the_bridge(monkeypatch):
    from services import extension_bridge_service as bridge
    upper_image, upper = _picture("3f9a1c", region_at_bottom=True)
    lower_image, lower = _picture("b71e02", region_at_top=True)
    for image, position in ((upper_image, 1), (lower_image, 2)):
        image.update(position=position, url="u", content_type="image/png")
    answers = {"3f9a1c": upper, "b71e02": lower}
    monkeypatch.setattr(bridge, "_translate_one", lambda image, job, turn: ("page", {**answers[image["key"]], "key": image["key"], "url": "u"}))
    monkeypatch.setattr(bridge, "_read_seam_window", lambda job: _window_reader([]))
    monkeypatch.setattr(bridge.quick_read_runs, "page_finished", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_run_cancelled", lambda run_id: False)
    job = {"store": False, "run_id": "capture-run-1", "redo": False, "source_url": "", "drama_id": None,
           "source_language": "ko", "reader": None, "typeset": False}
    sent = []
    bridge._translate_all([upper_image, lower_image], job, sent.append)
    assert sorted(p["key"] for p in sent) == ["3f9a1c", "b71e02"]
    assert all(p["regions"][0]["translated_text"] == "The whole sentence" for p in sent)
