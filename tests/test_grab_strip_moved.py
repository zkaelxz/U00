"""Grab's strip capture for a canvas the site will not let it read (android/app/src/main/assets/grab.js):
the script runs in Node on a fake page whose top shifts while a photo is taken."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# A 1600-row canvas in an 800-row screen, so it takes two strips. The photo of the first strip
# is taken while the page is still moving when argv[1] is "shift" (the first `moves` photos), in
# which case the script must discard that strip and take it again.
FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { if (ms >= 20000) return 0; now += ms || 0; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const calls = [];
let shifts = Number(process.argv[1]);
let offset = 0;
let awayLeft = process.argv[2] === "gone" ? 1e9 : 2;
// The reader lays a page out at a placeholder size and grows it once drawn when argv[2] is "grow".
let pageHeight = process.argv[2] === "grow" ? 800 : process.argv[2] === "keepgrowing" ? 800 : 1600;
globalThis.window = globalThis;
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => {
  calls.push([name, ...args.slice(name === "why" ? 1 : 2)]);
  if (name === "snap" || name === "stitch" || name === "drop") {
    if (name === "snap" && process.argv[2] === "grow") pageHeight = 1600;
    if (name === "snap" && process.argv[2] === "keepgrowing") pageHeight += 400;
    if (name === "drop" && process.argv[2] === "nodrop") { setImmediate(() => globalThis["__baiheSnap__NONCE__"](args[1], 0)); return; }
    if (name === "snap" && shifts > 0) { shifts--; offset = 40; } else offset = 0;
    // Baihe is in another app for the first two photo requests when argv[2] is "away".
    const code = name === "snap" && (process.argv[2] === "away" || process.argv[2] === "gone") && awayLeft > 0 ? (awayLeft--, 4)
      : name === "snap" && process.argv[2] === "short" ? 3 : 1;
    setImmediate(() => globalThis["__baiheSnap__NONCE__"](args[1], code));
  }
} });
const stubborn = process.argv[2] === "stubborn" ? 1 : process.argv[2] === "deaf" || process.argv[2] === "slider" ? 99 : 0;
let ignored = 0;
let sliderTaps = 0;
let top = 0;
const box = { get scrollTop() { return top; }, set scrollTop(v) { if (v === 1000 && ignored < stubborn && !(process.argv[2] === "slider" && sliderTaps)) { ignored++; return; } top = v; },
  scrollHeight: 2400, clientHeight: 800, scrollTo(o) { top = 0; } };
const canvas = {
  tagName: "CANVAS", width: 400, height: 1600, className: "", parentElement: null,
  toDataURL: () => "data:,",
  getBoundingClientRect: () => { const top = 1000 - box.scrollTop + offset; return { top, bottom: top + pageHeight, left: 0, width: 400, height: pageHeight }; },
  scrollIntoView() { if (!stubborn) box.scrollTop = 1000; }, contains: () => false, querySelector: () => null, querySelectorAll: () => [],
};
globalThis.visualViewport = { width: process.argv[2] === "zoomed" ? 200 : 400 };
globalThis.innerHeight = 800;
globalThis.innerWidth = 400;
globalThis.scrollBy = () => {};
globalThis.location = new URL("https://reader.example/owl/1");
globalThis.getComputedStyle = () => ({ overflowY: "visible", backgroundImage: "none", position: "static", visibility: "visible" });
globalThis.WheelEvent = globalThis.KeyboardEvent = class { constructor() {} };
const body = { innerText: "Page 1 / 1", dispatchEvent() {}, contains: () => true };
globalThis.document = {
  title: "Night Owl 1", body, scrollingElement: box, documentElement: { lang: "", clientWidth: 400 }, images: [],
  querySelectorAll: (sel) => (sel === "img, canvas, amp-img" || sel === "canvas" ? [canvas] : []),
  querySelector: (sel) => sel === "div.page-slider .slider-component .slider-body" && process.argv[2] === "slider"
    ? { getBoundingClientRect: () => ({ left: 0, top: 10, width: 300, height: 8 }), dispatchEvent(e) { if (e.type === "click") sliderTaps++; } } : null,
  elementFromPoint: () => body,
};
globalThis.MouseEvent = class { constructor(type) { this.type = type; } };
process.on("exit", () => console.log(JSON.stringify(calls)));
"""


def _grab(shifts, drop="ok"):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, str(shifts), drop], capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return [c[0] for c in json.loads(done.stdout.strip().splitlines()[-1])]


def _calls(shifts):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, str(shifts), "ok"], capture_output=True, text=True,
                          timeout=60, check=False)
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_steady_page_is_photographed_in_two_strips_and_joined():
    names = _grab(0)
    assert names.count("snap") == 2 and "drop" not in names
    assert "stitch" in names and "skipped" not in names


def test_a_strip_taken_while_the_page_moved_is_dropped_and_retaken():
    names = _grab(1)
    assert names.count("drop") == 1 and names.count("snap") == 3
    assert "stitch" in names


def test_a_page_that_keeps_moving_is_skipped_not_joined_with_a_gap():
    names = _grab(10)
    assert "stitch" not in names and "skipped" in names and "why" in names


def test_the_retake_comes_after_the_drop_and_the_reason_is_named():
    calls = _calls(10)
    names = [c[0] for c in calls]
    assert names.index("drop") < names.index("snap", names.index("drop"))
    assert ["why", "kept moving"] in calls


def test_a_strip_that_cannot_be_dropped_is_not_retaken_on_top_of_it():
    names = _grab(1, drop="nodrop")
    assert names.count("snap") == 1 and "stitch" not in names and "skipped" in names


def test_a_zoomed_in_page_is_skipped_with_its_reason_and_never_photographed():
    names = _grab(0, drop="zoomed")
    assert "snap" not in names and "stitch" not in names and "why" in names and "skipped" in names


def _stubborn(kind):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, "0", kind], capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_reader_that_ignores_the_first_scroll_is_scrolled_another_way_before_giving_up():
    calls = _stubborn("stubborn")
    names = [c[0] for c in calls]
    assert "stitch" in names and "skipped" not in names


def test_a_reader_that_never_scrolls_is_skipped_with_which_side_it_missed():
    calls = _stubborn("deaf")
    assert ["why", "off screen below"] in calls and "stitch" not in [c[0] for c in calls]


def test_a_page_the_reader_will_not_scroll_to_is_reached_by_its_page_slider():
    calls = _stubborn("slider")
    names = [c[0] for c in calls]
    assert "stitch" in names and "skipped" not in names


def test_a_page_asked_for_while_baihe_is_in_another_app_waits_and_is_photographed_on_return():
    calls = _stubborn("away")
    names = [c[0] for c in calls]
    assert names.count("snap") == 4 and "stitch" in names and "skipped" not in names


def test_a_person_who_never_returns_costs_one_wait_for_the_walk_not_one_per_page():
    calls = _stubborn("gone")
    names = [c[0] for c in calls]
    assert "stitch" not in names and ["why", "photo failed"] in calls
    assert names.count("snap") < 2000


def test_a_photo_that_cannot_hold_the_whole_strip_is_never_joined_and_is_named():
    calls = _stubborn("short")
    names = [c[0] for c in calls]
    assert ["why", "cut short"] in calls and "stitch" not in names
    assert names.count("snap") == 1 and "skipped" in names


def test_a_page_that_grows_after_the_first_strip_is_taken_again_whole():
    calls = _stubborn("grow")
    names = [c[0] for c in calls]
    assert names.count("drop") == 1 and names.count("snap") == 3
    assert "stitch" in names and "skipped" not in names


def test_a_page_that_never_stops_growing_is_skipped_and_named():
    calls = _stubborn("keepgrowing")
    assert ["why", "kept resizing"] in calls and "stitch" not in [c[0] for c in calls]


def test_the_walk_reports_what_it_measured_for_the_shape_check_before_joining():
    calls = _stubborn("ok")
    names = [c[0] for c in calls]
    info = next(c[1] for c in calls if c[0] == "pageInfo")
    assert names.index("pageInfo") < names.index("stitch")
    assert info.startswith("400,1600,800,1.00,1.00|") and info.endswith("0+800,0+800")
