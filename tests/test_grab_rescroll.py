"""Grab's second walk down a chapter (android/app/src/main/assets/grab.js): a reader that loads a page only
while it is near the screen, and says it holds more pages than were found, is walked again from the top.
The script runs in Node on a fake reader with a fake clock."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Three pictures; the third is in the page only after the reader has been taken back to the top and walked
# down again (argv[1] "lazy"), or from the start (argv[1] "all"). The body says "1 / 3".
FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { now += ms || 0; setImmediate(fn); return { ref() {}, unref() {}, refresh() {} }; };
globalThis.clearTimeout = () => {};
const calls = [];
globalThis.window = globalThis;
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => { calls.push([name, ...args.slice(1)]); } });
let top = 0;
let backAtTop = false;
const box = { get scrollTop() { return top; }, set scrollTop(v) { top = v; },
  scrollHeight: 2400, clientHeight: 800,
  scrollTo(o) { if (o.top === 0 && top > 0) backAtTop = true; top = Math.min(o.top, 1600); } };
function picture(n) {
  const url = "https://pages.example/" + n + ".jpg";
  return { tagName: "IMG", naturalWidth: 800, naturalHeight: 800, width: 800, height: 800, complete: true, src: url,
    currentSrc: url, className: "", parentElement: null, getAttribute: (k) => (k === "src" ? url : null),
    getBoundingClientRect: () => ({ top: n * 800 - top, bottom: n * 800 + 800 - top, left: 0, width: 400, height: 800 }),
    querySelector: () => null, scrollIntoView() {}, contains: () => false,
    isConnected: true, getRootNode: () => globalThis.document,
    compareDocumentPosition: (other) => (other.currentSrc > url ? 4 : 2) };
}
const pics = [picture(0), picture(1), picture(2)];
// "lazy": the middle page is missing until the reader has been taken back to the top.
const shown = () => (process.argv[1] === "all" || backAtTop ? pics : [pics[0], pics[2]]);
globalThis.innerHeight = 800;
globalThis.innerWidth = 400;
globalThis.scrollBy = () => {};
globalThis.location = new URL("https://reader.example/owl/1");
globalThis.getComputedStyle = () => ({ overflowY: "visible", backgroundImage: "none" });
globalThis.WheelEvent = globalThis.KeyboardEvent = class { constructor() {} };
const body = { innerText: "1 / 3", dispatchEvent() {} };
globalThis.document = {
  title: "Night Owl 1", body, scrollingElement: box, documentElement: { lang: "" },
  get images() { return shown(); },
  querySelectorAll: (sel) => (sel === "img, canvas, amp-img" ? shown() : []),
  querySelector: () => null, elementFromPoint: () => body,
};
process.on("exit", () => console.log(JSON.stringify(calls)));
"""


def _count(mode):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, mode], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    calls = json.loads(done.stdout.strip().splitlines()[-1])
    begin = next(c for c in calls if c[0] == "begin")
    return json.loads(begin[1])["count"], [c for c in calls if c[0] != "begin"]


def test_a_reader_that_shows_fewer_pages_than_it_says_it_holds_is_walked_a_second_time():
    count, calls = _count("lazy")
    assert count == 3
    # The page found only on the second walk is filed in its place, not after the last page.
    assert [c[2][-5:] for c in calls if c[0] == "pending"] == ["0.jpg", "1.jpg", "2.jpg"]


def test_a_reader_that_shows_every_page_the_first_time_is_not_walked_again():
    assert _count("all")[0] == 3
