"""Grab's pop-up closer (android/app/src/main/assets/popup_close.js), run in Node on a fake DOM."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "popup_close.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Elements are [tag, text, position, width, height, children]; the page is 400x800.
HARNESS = r"""
const clicked = [];
function build(spec, parent) {
  const [tag, text, position, width, height, kids] = spec;
  const el = { tagName: tag, own: text, position, width, height, parentElement: parent || null };
  el.children = (kids || []).map((k) => build(k, el));
  el.all = () => el.children.flatMap((c) => [c, ...c.all()]);
  Object.defineProperty(el, "textContent", { get: () => el.own + el.children.map((c) => c.textContent).join("") });
  el.getBoundingClientRect = () => ({ width: el.width, height: el.height });
  el.querySelectorAll = () => el.all();
  el.click = () => clicked.push(el.own);
  return el;
}
const body = build(JSON.parse(process.argv[1]));
global.window = { innerWidth: 400, innerHeight: 800 };
global.document = { body, querySelectorAll: () => body.all() };
global.getComputedStyle = (el) => ({ position: el.position });
"""


def _clicked(page):
    script = HARNESS + SCRIPT.read_text(encoding="utf-8") + "\nconsole.log(JSON.stringify(clicked));"
    done = subprocess.run([NODE, "-e", script, json.dumps(page)], capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _popup(*buttons, position="fixed", width=380, height=700):
    return ["div", "", position, width, height, [["button", b, "static", 80, 30] for b in buttons]]


def _page(*children):
    return ["body", "", "static", 400, 2000, list(children)]


def test_a_full_screen_pop_up_with_both_buttons_is_closed_by_its_close_button():
    assert _clicked(_page(_popup("닫기", "오늘 하루 보지 않기"))) == ["닫기"]
    assert _clicked(_page(_popup("Close", "Don't show today"))) == ["Close"]


def test_the_dont_show_today_button_is_never_clicked():
    assert _clicked(_page(_popup("오늘 하루 보지 않기"))) == []


def test_a_close_button_without_the_second_button_is_left_alone():
    assert _clicked(_page(_popup("Close"))) == []


def test_a_small_fixed_box_or_a_normal_page_box_is_left_alone():
    assert _clicked(_page(_popup("Close", "Don't show today", width=120, height=60))) == []
    assert _clicked(_page(_popup("Close", "Don't show today", position="static"))) == []


def test_a_button_inside_a_wrapper_is_the_one_clicked():
    wrapper = ["div", "", "static", 100, 40, [["button", "Close", "static", 80, 30]]]
    box = ["div", "", "fixed", 380, 700, [wrapper, ["button", "Don't show today", "static", 80, 30]]]
    # the fake click records the clicked element's own text, which only the button has
    assert _clicked(_page(box)) == ["Close"]
