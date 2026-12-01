"""Grab leaves out wide ad banners that sit among tall chapter pages (android/app/src/main/assets/grab.js):
the script runs in Node on a fake page of plain pictures with the given natural sizes."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { now += ms || 0; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const calls = [];
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => calls.push([name, ...args.slice(1)]) });
globalThis.window = globalThis;
globalThis.fetch = () => Promise.reject(new Error("offline"));
const box = { scrollTop: 0, scrollHeight: 800, clientHeight: 800, scrollTo() { this.scrollTop = 0; } };
const sizes = JSON.parse(process.argv[1]);
const make = ([w, h], i) => ({
  _i: i,
  tagName: "IMG", src: "https://cdn.example/p" + i + ".jpg", currentSrc: "https://cdn.example/p" + i + ".jpg",
  naturalWidth: w, naturalHeight: h, width: 400, height: Math.round(400 * h / w), complete: true, className: "", id: "",
  parentElement: null, isConnected: true, getRootNode() { return document; },
  getAttribute: () => null,
  getBoundingClientRect: () => ({ top: 0, bottom: 800, left: 0, width: 400, height: 600 }),
  scrollIntoView() {}, compareDocumentPosition: () => 4,
  contains: () => false, querySelector: () => null, querySelectorAll: () => [],
});
const images = sizes.map(make);
globalThis.innerHeight = 800;
globalThis.innerWidth = 400;
globalThis.scrollBy = () => {};
globalThis.location = new URL("https://reader.example/owl/1");
globalThis.getComputedStyle = () => ({ overflowY: "visible", backgroundImage: "none", position: "static", visibility: "visible" });
globalThis.WheelEvent = globalThis.KeyboardEvent = class { constructor() {} };
const body = { innerText: "Chapter 1", dispatchEvent() {}, contains: () => true };
globalThis.document = {
  title: "Night Owl 1", body, scrollingElement: box, documentElement: { lang: "", clientWidth: 400 }, images,
  querySelectorAll: (sel) => (/img/.test(sel) ? images : []),
  querySelector: () => null, elementFromPoint: () => body,
};
process.on("exit", () => console.log(JSON.stringify(calls)));
"""

PAGE = [800, 1200]
BANNER = [800, 220]


def _count(sizes):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, json.dumps(sizes)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    calls = json.loads(done.stdout.strip().splitlines()[-1])
    return json.loads(calls[0][1])["count"]


def test_wide_banners_among_tall_pages_are_left_out():
    assert _count([BANNER, BANNER, PAGE, PAGE, PAGE, PAGE, PAGE, PAGE, BANNER]) == 6


def test_a_wide_spread_among_wide_pages_is_kept():
    spread = [1600, 1000]
    assert _count([spread] * 6) == 6


def test_a_chapter_of_only_wide_strips_is_not_emptied():
    assert _count([BANNER] * 6) == 6


def test_a_slightly_wide_page_among_tall_ones_is_kept():
    assert _count([PAGE, PAGE, PAGE, PAGE, PAGE, [1200, 800]]) == 6
