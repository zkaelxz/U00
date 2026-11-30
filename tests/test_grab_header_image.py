"""Grab leaves out a series thumbnail laid out far narrower than the chapter's pages (android/app/src/main/assets/grab.js):
the script runs in Node on a fake page of plain pictures."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# The thumbnail keeps a full-size file behind a 200 px box, so its natural size looks like a page's.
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
const widths = JSON.parse(process.argv[1]);
const make = (shown, i) => ({
  _i: i,
  tagName: "IMG", src: "https://cdn.example/p" + i + ".jpg", currentSrc: "https://cdn.example/p" + i + ".jpg",
  naturalWidth: 800, naturalHeight: 1200, width: shown, height: 1200, complete: i !== 1 || !process.argv[2], className: "", id: "",
  parentElement: null, isConnected: true, getRootNode() { return document; },
  getAttribute: () => null,
  getBoundingClientRect: () => ({ top: 0, bottom: 800, left: 0, width: shown, height: 600 }),
  scrollIntoView() {}, compareDocumentPosition: () => 4,
  contains: () => false, querySelector: () => null, querySelectorAll: () => [],
});
const images = widths.map(make);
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


def _count(widths):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, json.dumps(widths)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    calls = json.loads(done.stdout.strip().splitlines()[-1])
    return json.loads(calls[0][1])["count"]


def test_a_thumbnail_laid_out_far_narrower_than_the_pages_is_not_a_page():
    assert _count([200, 400, 400, 400, 400, 400]) == 5


def test_pages_laid_out_at_one_width_are_all_kept():
    assert _count([400, 400, 400, 400, 400, 400]) == 6


def test_a_page_a_little_narrower_than_the_rest_is_kept():
    assert _count([400, 400, 400, 400, 400, 300]) == 6


def _count_loading(widths):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, json.dumps(widths), "loading"], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(json.loads(done.stdout.strip().splitlines()[-1])[0][1])["count"]


def test_a_page_still_in_a_narrow_loading_box_is_kept():
    assert _count_loading([400, 50, 400, 400, 400, 400]) == 6
