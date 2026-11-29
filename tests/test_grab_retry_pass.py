"""Grab's second look at pages it could not photograph (android/app/src/main/assets/grab.js): the script
runs in Node on a fake reader whose photos fail on chosen attempts, so a chapter cannot lose a page that
a second attempt would have got."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# One 1600-row canvas on an 800-row screen, so a page takes two strips. argv[1] lists the answers to
# the first photos (1 kept, 0 failed); every photo after that is kept.
FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { if (ms >= 20000) return 0; now += ms || 0; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const calls = [];
const answers = process.argv[1].split(",").filter(Boolean).map(Number);
let offset = 0;
globalThis.window = globalThis;
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => {
  calls.push([name, ...args.slice(name === "why" ? 1 : 2)]);
  if (name === "snap" || name === "stitch" || name === "drop") {
    let code = 1;
    if (name === "snap") { code = answers.length ? answers.shift() : 1; if (process.argv[2] === "slow") now += 7 * 60 * 1000; }
    if (name === "drop" && process.argv[2] === "nodrop") code = 0;
    setImmediate(() => globalThis["__baiheSnap__NONCE__"](args[1], code));
  }
} });
const stubborn = 0;
let ignored = 0;
let top = 0;
const box = { get scrollTop() { return top; }, set scrollTop(v) { if (v === 1000 && ignored < stubborn) { ignored++; return; } top = v; },
  scrollHeight: 2400, clientHeight: 800, scrollTo(o) { top = 0; } };
const canvas = {
  tagName: "CANVAS", width: 400, height: 1600, className: "", parentElement: null,
  toDataURL: () => "data:,",
  getBoundingClientRect: () => { const top = 1000 - box.scrollTop + offset; return { top, bottom: top + 1600, left: 0, width: 400, height: 1600 }; },
  scrollIntoView() { if (!stubborn) box.scrollTop = 1000; }, contains: () => false, querySelector: () => null, querySelectorAll: () => [],
};
globalThis.visualViewport = { width: 400 };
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
  querySelector: () => null, elementFromPoint: () => body,
};
process.on("exit", () => console.log(JSON.stringify(calls)));
"""


def _run(answers, mode="ok"):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, answers, mode], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _names(calls):
    return [c[0] for c in calls]


def test_a_page_whose_first_photo_failed_is_photographed_on_the_second_look():
    calls = _run("0")
    names = _names(calls)
    assert "stitch" in names and "skipped" not in names and "why" not in names


def test_a_page_that_fails_twice_is_named_as_skipped_with_its_reason():
    # Two photos per attempt would be needed; the first photo of each attempt fails.
    calls = _run("0,0")
    names = _names(calls)
    assert "stitch" not in names and names.count("skipped") == 1 and ["why", "photo failed"] in calls


def test_strips_kept_by_a_failed_attempt_are_given_back_before_the_second_look():
    # First attempt keeps one strip, then its second photo fails: the strip must be dropped, or the
    # second attempt would be joined onto it and the page would repeat its top half.
    calls = _run("1,0")
    names = _names(calls)
    assert names.count("drop") == 1
    assert names.index("drop") < names.index("stitch")
    assert names.count("snap") == 4 and "skipped" not in names


def test_a_page_that_works_first_time_is_not_photographed_again():
    names = _names(_run(""))
    assert names.count("snap") == 2 and "drop" not in names and names.count("stitch") == 1


def test_a_page_whose_strip_cannot_be_given_back_is_not_photographed_again():
    # The second photo fails after one strip was kept and that strip cannot be removed: a second
    # attempt would be joined onto it, so the page is named as missing instead.
    calls = _run("1,0", "nodrop")
    names = _names(calls)
    assert names.count("snap") == 2 and "stitch" not in names and names.count("skipped") == 1


def test_the_second_look_stops_before_the_apps_own_time_limit_and_names_the_pages_it_skipped():
    calls = _run("0", "slow")
    names = _names(calls)
    assert names.count("snap") == 1 and "stitch" not in names
    assert ["why", "out of time"] in calls and names.count("skipped") == 1
