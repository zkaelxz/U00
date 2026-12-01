"""series_page.js presses a series page's "Load more" button while the site says it has more chapters
(android/app/src/main/assets/series_page.js): the script runs in Node on a fake page."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SERIES_JS = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "assets" / "series_page.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

FAKE_PAGE = r"""
const cfg = JSON.parse(process.argv[1]);
let presses = 0;
const root = { parentElement: null, querySelectorAll: () => [] };
const links = Array.from({ length: cfg.listed }, (_, i) => {
  const row = { parentElement: root, querySelectorAll: () => [], _texts: ["Chapter " + (cfg.listed - i), "1 day ago"] };
  return { href: "https://reader.example/series/owl/reader/ch-" + i, hash: "", parentElement: row,
           textContent: "Chapter " + (cfg.listed - i), _texts: ["Chapter " + (cfg.listed - i)] };
});
const button = {
  textContent: cfg.label, disabled: cfg.disabled || false, getAttribute: () => null,
  click() { presses++; },
};
links.forEach((l) => { l.compareDocumentPosition = () => (cfg.before ? 2 : 4); });
root.querySelectorAll = (sel) => (/button/.test(sel) ? [button] : links);
links.forEach((l) => { l.parentElement.parentElement = root; });
globalThis.window = globalThis;
globalThis.NodeFilter = { SHOW_TEXT: 4 };
globalThis.document = {
  body: { innerText: cfg.total + " chapters" },
  querySelector: (sel) => (sel === "h1" ? { textContent: "Night Owl", parentElement: null } : null),
  querySelectorAll: (sel) => (/reader/.test(sel) ? links : []),
  createTreeWalker: (el) => { let i = 0; const t = el._texts || []; return { nextNode: () => (i < t.length ? { nodeValue: t[i++] } : null) }; },
};
"""


def _look(**cfg):
    script = FAKE_PAGE + "console.log(JSON.stringify([" + SERIES_JS.read_text(encoding="utf-8").rstrip().rstrip(";") + ", presses]));"
    done = subprocess.run([NODE, "-e", script, json.dumps(cfg)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    answer, presses = json.loads(done.stdout.strip().splitlines()[-1])
    return json.loads(answer), presses


def test_a_short_list_presses_load_more_and_says_it_is_loading():
    answer, presses = _look(listed=20, total=49, label="Load more")
    assert presses == 1
    assert answer["loading"] is True
    assert len(answer["chapters"]) == 20


def test_a_complete_list_presses_nothing():
    answer, presses = _look(listed=49, total=49, label="Load more")
    assert presses == 0
    assert answer["loading"] is False


def test_other_buttons_and_disabled_buttons_are_left_alone():
    assert _look(listed=20, total=49, label="Sign in")[1] == 0
    assert _look(listed=20, total=49, label="Load more", disabled=True)[1] == 0


def test_a_button_before_the_chapters_or_about_comments_is_left_alone():
    assert _look(listed=20, total=49, label="Load more", before=True)[1] == 0
    assert _look(listed=20, total=49, label="Load more comments")[1] == 0
    assert _look(listed=20, total=49, label="Show more summary")[1] == 0


def test_a_count_that_stops_growing_stops_pressing():
    script = FAKE_PAGE + "const read = () => (" + SERIES_JS.read_text(encoding="utf-8").rstrip().rstrip(";") + ");\n"
    script += "const loading = []; for (let i = 0; i < 8; i++) loading.push(JSON.parse(read()).loading);\n"
    script += "console.log(JSON.stringify([loading, presses]));"
    done = subprocess.run([NODE, "-e", script, json.dumps({"listed": 20, "total": 49, "label": "Load more"})],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    loading, presses = json.loads(done.stdout.strip().splitlines()[-1])
    assert presses == 6 and loading[:6] == [True] * 6 and not any(loading[6:])
