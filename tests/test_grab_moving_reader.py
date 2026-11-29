"""Grab's photographing pass on a reader whose pages keep moving (android/app/src/main/assets/grab.js): the
script runs in Node on a fake reader with six canvases it will not let the script read, so every page
is photographed from the screen."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# argv[1] "steady": every photo is kept. "restless": the pages from the third on shift by 40 rows
# every time a photo is taken, as a reader does when lazy pictures change the page height.
# "fractional": pages sit at fractional positions (a reader scaling pages to the screen width) and
# the scroll lands on whole pixels, as a real scroller's does.
# Scroll moves are written to `moves`, so the test can see the view jump back.
FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { if (ms >= 20000) return 0; now += ms || 0; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const calls = [];
const moves = [];
let shift = 0;
let snapped = false;
globalThis.window = globalThis;
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => {
  calls.push([name, ...args.slice(name === "why" || name === "skipped" ? 1 : 2)]);
  if (name === "snap") snapped = true;
  if (name === "snap" || name === "stitch" || name === "drop") {
    if (name === "snap") shift = process.argv[1] === "restless" && Number(args[2].slice(1)) >= 2 ? shift + 40 : 0;
    setImmediate(() => globalThis["__baiheSnap__NONCE__"](args[1], 1));
  }
} });
let top = 0;
const pitch = process.argv[1] === "fractional" ? 1000.6 : 1000;
const whole = (v) => (process.argv[1] === "fractional" ? Math.round(v) : v);
const box = { get scrollTop() { return top; }, set scrollTop(v) { if (snapped) moves.push(v); top = whole(v); },
  scrollHeight: 6400, clientHeight: 800, scrollTo(o) { top = Math.min(o.top, 5600); } };
function canvas(n) {
  return { tagName: "CANVAS", width: 400, height: 800, className: "", parentElement: null, toDataURL: () => "data:,",
    getBoundingClientRect: () => { const t = n * pitch - top + (n >= 2 ? shift : 0); return { top: t, bottom: t + 800, left: 0, width: 400, height: 800 }; },
    scrollIntoView(o) { top = whole(n * pitch - (o && o.block === "start" ? 0 : 100)); }, contains: () => false, querySelector: () => null, querySelectorAll: () => [],
    isConnected: true, getRootNode: () => globalThis.document, compareDocumentPosition: () => 4 };
}
const all = [0, 1, 2, 3, 4, 5].map(canvas);
globalThis.visualViewport = { width: 400 };
globalThis.innerHeight = 800;
globalThis.innerWidth = 400;
globalThis.scrollBy = () => {};
globalThis.location = new URL("https://reader.example/owl/1");
globalThis.getComputedStyle = () => ({ overflowY: "visible", backgroundImage: "none", position: "static", visibility: "visible" });
globalThis.WheelEvent = globalThis.KeyboardEvent = class { constructor() {} };
const body = { innerText: "", dispatchEvent() {}, contains: () => true };
globalThis.document = {
  title: "Night Owl 1", body, scrollingElement: box, documentElement: { lang: "", clientWidth: 400 }, images: [],
  querySelectorAll: (sel) => (sel === "img, canvas, amp-img" || sel === "canvas" || sel === "canvas, img" ? all : []),
  querySelector: () => null, elementFromPoint: () => body,
};
process.on("exit", () => console.log(JSON.stringify({ calls, moves, elapsed: now - 1e12 })));
"""


def _grab(mode):
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script, mode], capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_steady_reader_photographs_every_page_once_and_never_jumps_back_between_pages():
    out = _grab("steady")
    stitched = [c[1] for c in out["calls"] if c[0] == "stitch"]
    assert sorted(stitched) == [f"p{i}" for i in range(6)] and len(set(stitched)) == 6
    assert not [c for c in out["calls"] if c[0] in ("skipped", "why")]
    # Photographing goes down the chapter: once the first photo is taken, no scroll goes back up the page.
    assert out["moves"] and out["moves"] == sorted(out["moves"])


def test_a_reader_that_keeps_moving_ends_with_the_pages_named_and_inside_a_time_limit():
    out = _grab("restless")
    names = [c[0] for c in out["calls"]]
    # Pages that never held still are named as missing; the others are kept, each once.
    skipped = {c[1] for c in out["calls"] if c[0] == "skipped"}
    assert skipped and skipped <= {"p2", "p3", "p4", "p5"}
    stitched = [c[1] for c in out["calls"] if c[0] == "stitch"]
    assert len(stitched) == len(set(stitched)) and {"p0", "p1"} <= set(stitched)
    assert names[-1] == "done"
    # A walk plus the photographing pass and its one second look stay well inside the app's nine minutes.
    assert out["elapsed"] < 6 * 60 * 1000 + 3 * 60 * 1000


def test_pages_at_fractional_positions_are_photographed_not_called_off_screen():
    # The scroll lands on a whole pixel and left such a page's top a fraction above the screen, so
    # most pages of a long chapter were named "off screen above" and never photographed.
    out = _grab("fractional")
    stitched = [c[1] for c in out["calls"] if c[0] == "stitch"]
    assert sorted(stitched) == [f"p{i}" for i in range(6)]
    assert not [c for c in out["calls"] if c[0] in ("skipped", "why")]
