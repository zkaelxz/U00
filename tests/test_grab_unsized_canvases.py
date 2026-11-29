"""Grab's pass over canvases the reader has not sized yet (android/app/src/main/assets/grab.js): the
script runs in Node on a fake page whose canvases get their size only when scrolled into view."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GRAB_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "grab.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Four canvases in page order A, X, B, Y. X and Y have no size until scrolled to, as in a reader
# that draws a page only near the screen. The clock moves only when the script waits.
FAKE_PAGE = r"""
let now = 1e12;
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { now += ms || 0; setImmediate(fn); return 0; };
globalThis.clearTimeout = () => {};
const calls = [];
globalThis.Baihe = new Proxy({}, { get: (_, name) => (...args) => calls.push([name, ...args.slice(1)]) });
globalThis.window = globalThis;
const box = { scrollTop: 0, scrollHeight: 800, clientHeight: 800, scrollTo() { this.scrollTop = 0; } };
const make = (name, sized) => ({
  tagName: "CANVAS", name, width: sized ? 400 : 0, height: sized ? 800 : 0, className: "", parentElement: null,
  toDataURL() { return "data:image/png;base64," + name; },
  getBoundingClientRect: () => ({ top: 0, bottom: 800, left: 0, width: 400, height: 800 }),
  scrollIntoView() { this.width = 400; this.height = 800; },
  compareDocumentPosition(other) { return order.indexOf(other.name) > order.indexOf(this.name) ? 4 : 2; },
  contains: () => false, querySelector: () => null, querySelectorAll: () => [],
});
const canvases = [make("A", true), make("X", false), make("B", true), make("Y", false)];
const order = canvases.map((c) => c.name);
globalThis.innerHeight = 800;
globalThis.innerWidth = 400;
globalThis.scrollBy = () => {};
globalThis.location = new URL("https://reader.example/owl/1");
globalThis.getComputedStyle = () => ({ overflowY: "visible", backgroundImage: "none", position: "static", visibility: "visible" });
globalThis.WheelEvent = globalThis.KeyboardEvent = class { constructor() {} };
const body = { innerText: "Page 1 / 4", dispatchEvent() {}, contains: () => true };
globalThis.document = {
  title: "Night Owl 1", body, scrollingElement: box, documentElement: { lang: "", clientWidth: 400 }, images: [],
  querySelectorAll: (sel) => (/canvas/.test(sel) ? canvases : []),
  querySelector: () => null, elementFromPoint: () => body,
};
process.on("exit", () => console.log(JSON.stringify(calls)));
"""


def test_canvases_the_reader_had_not_sized_are_counted_and_filed_in_page_order():
    script = FAKE_PAGE + GRAB_JS.read_text(encoding="utf-8")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    calls = json.loads(done.stdout.strip().splitlines()[-1])
    assert json.loads(calls[0][1])["count"] == 4
    assert [c[4] for c in calls if c[0] == "image"] == ["A", "X", "B", "Y"]
