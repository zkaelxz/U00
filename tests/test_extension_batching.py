"""extension/background.js batches a whole chapter to the bridge's per-request
cap and accounts for every page. The JS is run in Node with a fake `chrome` and
`fetch`, so nothing touches a network or a browser."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parent / "js" / "extension_harness.mjs"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def run(count, reply_src, cap=12, size=4, from_tab=False, run_id=None, positions=False):
    scenario = json.dumps({"count": count, "cap": cap, "replySrc": reply_src, "size": size,
                           "fromTab": from_tab, "runId": run_id, "positions": positions})
    out = subprocess.run(["node", str(HARNESS), "batching", scenario],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


ECHO = """(n, body) => ({ status: 200, body: {
    pages: body.images.map((i) => ({ key: i.key, regions: [] })),
    skipped: [], failed: [], received: body.images.length, stored: body.images.length } })"""


def test_forty_seven_pages_go_out_in_batches_within_the_cap():
    got = run(47, ECHO, cap=12)
    sizes = [len(r["keys"]) for r in got["requests"]]
    assert sum(sizes) == 47 and max(sizes) <= 12
    sent = [k for r in got["requests"] for k in r["keys"]]
    assert sent == [f"k{i}" for i in range(47)]


def test_a_capture_names_its_run_and_each_picture_keeps_its_position_in_every_batch():
    got = run(30, ECHO, cap=12, run_id="capture-0001-abcd", positions=True)
    assert {r["run"] for r in got["requests"]} == {"capture-0001-abcd"}
    assert [p for r in got["requests"] for p in r["positions"]] == list(range(1, 31))


def test_a_run_name_that_is_not_plain_letters_and_digits_is_replaced_by_a_fresh_one():
    got = run(2, ECHO, run_id="bad id; drop table")
    assert got["requests"][0]["run"] != "bad id; drop table" and len(got["requests"][0]["run"]) >= 8


def test_results_are_merged_in_order_with_totals():
    data = run(30, ECHO)["result"]["data"]
    assert [p["key"] for p in data["pages"]] == [f"k{i}" for i in range(30)]
    assert (data["sent"], data["received"], data["stored"]) == (30, 30, 30)
    assert data["failed"] == []


def test_a_failed_batch_is_named_and_later_batches_still_go():
    reply = """(n, body) => n === 2
        ? { status: 500, body: { error: "the app failed to answer this request" } }
        : { status: 200, body: { pages: body.images.map((i) => ({ key: i.key, regions: [] })),
              skipped: [], failed: [], received: body.images.length, stored: body.images.length } }"""
    data = run(30, reply, cap=10)["result"]["data"]
    assert data["sent"] == 30 and data["received"] == 20 and data["stored"] == 20
    assert [f["key"] for f in data["failed"]] == [f"k{i}" for i in range(10, 20)]
    assert "failed to answer" in data["failed"][0]["error"]


def test_batches_are_also_bounded_by_bytes():
    got = run(6, ECHO, cap=12, size=9 * 1024 * 1024)
    assert max(len(r["keys"]) for r in got["requests"]) <= 2


def test_older_app_without_the_advertised_cap_gets_small_batches():
    got = run(30, ECHO, cap=None)
    assert max(len(r["keys"]) for r in got["requests"]) <= 8


def test_a_filtered_chapter_never_ends_in_a_lone_image():
    got = run(25, ECHO, cap=12)
    sizes = [len(r["keys"]) for r in got["requests"]]
    assert sum(sizes) == 25 and min(sizes) >= 2 and max(sizes) <= 12


def test_a_batch_the_page_filter_rejects_is_skipped_not_failed():
    reply = """(n, body) => n === 2
        ? { status: 422, body: { error: "none of those images look like comic pages" } }
        : { status: 200, body: { pages: body.images.map((i) => ({ key: i.key, regions: [] })),
              skipped: [], failed: [], received: body.images.length, stored: body.images.length } }"""
    data = run(30, reply, cap=10)["result"]["data"]
    assert data["failed"] == []
    assert [s["key"] for s in data["skipped"]] == [f"k{i}" for i in range(10, 20)]
    assert data["received"] == 30


def test_already_stored_pages_are_totalled():
    reply = """(n, body) => ({ status: 200, body: {
        pages: body.images.map((i) => ({ key: i.key, regions: [], already_stored: true })),
        skipped: [], failed: [], received: body.images.length, stored: body.images.length,
        already_stored: body.images.length } })"""
    data = run(20, reply, cap=10)["result"]["data"]
    assert data["alreadyStored"] == 20


def test_a_byte_closed_batch_takes_the_short_tail_instead_of_leaving_it_alone():
    # Two 10MB images close a batch by bytes; the lone banner after them must
    # not go out alone, because the app only filters a request of 2+ images.
    got = run(3, ECHO, cap=12, size=10 * 1024 * 1024)
    sizes = [len(r["keys"]) for r in got["requests"]]
    assert sizes == [3]


def test_a_timed_out_batch_stops_the_chapter_instead_of_overlapping_the_next():
    # The app keeps working on a batch the extension gave up on; sending the
    # next one would run two at once and interleave the stored pages.
    reply = """(n, body) => n === 2
        ? { abort: true }
        : { status: 200, body: { pages: body.images.map((i) => ({ key: i.key, regions: [] })),
              skipped: [], failed: [], received: body.images.length, stored: body.images.length } }"""
    got = run(30, reply, cap=10)
    assert len(got["requests"]) == 2
    data = got["result"]["data"]
    assert data["received"] == 10 and data["stored"] == 10
    assert [f["key"] for f in data["failed"]] == [f"k{i}" for i in range(10, 30)]
    assert "still working" in data["failed"][0]["error"]
    assert "still working" in data["stopped"] and "later" in data["stopped"]


STREAMED = """(n, body) => ({ lines: [
    ...body.images.slice().reverse().map((i) => ({ page: { key: i.key, regions: [], stored: true } })),
    { done: { skipped: [], failed: [], received: body.images.length, stored: body.images.length } }] })"""


def test_a_streamed_answer_forwards_each_page_to_the_tab_as_it_arrives():
    got = run(3, STREAMED, from_tab=True)
    assert all(r["stream"] for r in got["requests"])
    assert [(f["tabId"], f["type"], f["key"], f["frameId"]) for f in got["forwarded"]] == [
        (7, "pageReady", "k2", 3), (7, "pageReady", "k1", 3), (7, "pageReady", "k0", 3)]
    data = got["result"]["data"]
    assert sorted(p["key"] for p in data["pages"]) == ["k0", "k1", "k2"]
    assert (data["sent"], data["received"], data["stored"]) == (3, 3, 3)


def test_a_stream_cut_off_keeps_the_pages_that_arrived_and_names_the_rest():
    reply = """(n, body) => ({ lines: [{ page: { key: body.images[0].key, regions: [], stored: true } },
                                     { error: "the app failed to answer this request", status: 500 }] })"""
    data = run(3, reply, from_tab=True)["result"]["data"]
    assert [p["key"] for p in data["pages"]] == ["k0"]
    assert [f["key"] for f in data["failed"]] == ["k1", "k2"]
    assert "failed to answer" in data["failed"][0]["error"]
    assert (data["received"], data["stored"]) == (1, 1)


@pytest.mark.parametrize("ending", ["tail: '{\"page\": {\"key\"'", "fail: true"])
def test_a_stream_broken_mid_line_or_by_the_network_still_keeps_the_pages_that_arrived(ending):
    reply = f"""(n, body) => ({{ lines: [{{ page: {{ key: body.images[0].key, regions: [], stored: true }} }}],
                                  {ending} }})"""
    data = run(3, reply, from_tab=True)["result"]["data"]
    assert [p["key"] for p in data["pages"]] == ["k0"]
    assert [f["key"] for f in data["failed"]] == ["k1", "k2"]
    assert "stopped answering" in data["failed"][0]["error"]
    assert (data["received"], data["stored"]) == (1, 1)


def test_a_stream_the_time_limit_cuts_keeps_its_pages_and_sends_no_later_batch():
    reply = """(n, body) => ({ lines: [{ page: { key: body.images[0].key, regions: [], stored: true } }],
                               fail: "timeout" })"""
    got = run(12, reply, cap=10, from_tab=True)
    assert len(got["requests"]) == 1
    data = got["result"]["data"]
    assert [p["key"] for p in data["pages"]] == ["k0"]
    assert [f["key"] for f in data["failed"]] == [f"k{i}" for i in range(1, 12)]
    assert "still working" in data["failed"][-1]["error"]
    assert "still working" in data["stopped"]


def test_a_page_heard_early_is_drawn_before_its_batch_answers():
    out = subprocess.run(["node", str(HARNESS), "content", "page_drawn_before_its_batch_answers"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got == {"ok": True, "sends": 1, "drawnWhileOut": ["draw baihe-layer notranslate"]}


@pytest.mark.parametrize("scenario,ending", [
    ("a_refused_later_batch_names_the_apps_reason", ": This month's limit for the extension is reached."),
    ("a_dropped_later_batch_names_only_the_place", " because the app stopped answering"),
])
def test_a_stopped_chapter_names_the_apps_reason_only_when_the_app_answered(scenario, ending):
    out = subprocess.run(["node", str(HARNESS), "content", scenario], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["sends"] == 3
    assert got["stopped"] == "Translated 1 of 2 pages; stopped at page 2" + ending


def test_a_page_swapped_in_place_hides_the_old_english_until_it_comes_back():
    out = subprocess.run(["node", str(HARNESS), "content", "a_page_swapped_in_place_hides_the_old_english"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"ok": True, "shown": [False], "swapped": [True], "back": [False],
                                                                  "unloaded": [True]}


def test_a_page_swapped_while_its_batch_is_out_does_not_get_the_old_english():
    out = subprocess.run(["node", str(HARNESS), "content", "a_page_swapped_while_its_batch_is_out_is_not_drawn"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"ok": True, "drawn": 0}
