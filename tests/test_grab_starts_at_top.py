"""Grab started on a reader that is already scrolled down (android/app/src/main/assets/grab.js): the walk
begins at the top of the chapter. The script runs in Node on a fake reader that keeps only the pages near
the screen in the document, with a fake clock."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Ten pages of 800 px; only the pages within one screen of the scroll position exist, like a reader that
# unloads pages it has scrolled past. argv[1] is where the reader is when the grab starts.
FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { now += ms || 0; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const calls = [];
globalThis.window = globalThis;
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => { calls.push([name, ...args.slice(1)]); } });
let top = Number(process.argv[1]);
const box = { get scrollTop() { return top; }, set scrollTop(v) { top = v; },
  scrollHeight: 8000, clientHeight: 800,
  scrollTo(o) { top = Math.max(0, Math.min(o.top, 7200)); } };
function picture(n) {
  const url = "https://pages.example/" + n + ".jpg";
  return { tagName: "IMG", naturalWidth: 800, naturalHeight: 800, width: 800, height: 800, complete: true, src: url,
    currentSrc: url, className: "", parentElement: null, getAttribute: (k) => (k === "src" ? url : null),
    getBoundingClientRect: () => ({ top: n * 800 - top, bottom: n * 800 + 800 - top, left: 0, width: 400, height: 800 }),
    querySelector: () => null, scrollIntoView() {}, contains: () => false,
    isConnected: true, getRootNode: () => globalThis.document,
    compareDocumentPosition: (other) => (other.currentSrc > url ? 4 : 2) };
}
const pics = Array.from({ length: 10 }, (_, n) => picture(n));
const shown = () => pics.filter((p, n) => n * 800 + 800 > top - 800 && n * 800 < top + 1600);
globalThis.innerHeight = 800;
globalThis.innerWidth = 400;
globalThis.scrollBy = () => {};
globalThis.location = new URL("https://reader.example/owl/1");
globalThis.getComputedStyle = () => ({ overflowY: "visible", backgroundImage: "none" });
globalThis.WheelEvent = globalThis.KeyboardEvent = class { constructor() {} };
const body = { innerText: "", dispatchEvent() {} };
globalThis.document = {
  title: "Night Owl 1", body, scrollingElement: box, documentElement: { lang: "" },
  get images() { return shown(); },
  querySelectorAll: (sel) => (sel === "img, canvas, amp-img" ? shown() : []),
  querySelector: () => null, elementFromPoint: () => body,
};
process.on("exit", () => console.log(JSON.stringify(calls)));
"""


def _pages_found(start):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, str(start)], capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    calls = json.loads(done.stdout.strip().splitlines()[-1])
    return json.loads(next(c for c in calls if c[0] == "begin")[1])["count"]


@pytest.mark.parametrize("start", [0, 7200], ids=["at-top", "scrolled-to-end"])
def test_a_reader_left_scrolled_down_still_gives_every_page(start):
    assert _pages_found(start) == 10
