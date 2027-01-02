"""Quick read: joins a balloon cut between two pictures by reading a window across their seam and pasting it into both redraws."""

import base64
import io
import os
import re
import threading
import time

from applog import get_logger
from comic import page_capture_checks
from services import quick_read_runs

# Rows of each picture in the window: enough for a tall balloon, small enough to cost a fraction of a picture.
WINDOW_ROWS = 600
# A picture with text on its cut edge is held back this long for its neighbour; then it goes out as read.
HOLD_SECONDS = 45.0
# The phone sends the next request as soon as a slot frees, so a run with nothing left in flight after this long has
# no neighbour coming: the last picture of a chapter must not wait out the whole hold.
IDLE_CHECK_SECONDS = 4.0
# A finished picture's entry stays only to tell a late neighbour there is nothing to join; its bytes go when it is sent.
REMEMBER_SECONDS = 600.0
PASTE_MARGIN_PX = 6
MIN_SHARED_WIDTH = 0.3
WIDTH_TOLERANCE_PX = 3
# A joined region covering this share of another balloon would merge two balloons: the seam is left as read.
SWALLOWED_SHARE = 0.5
_KEY = re.compile(r"p(\d+)$")

_lock = threading.Lock()
_cond = threading.Condition(_lock)
# (run id, first position) -> entry, for pictures held or finished; a run's entries go when it is forgotten.
_entries: dict = {}
_ready: list = []
# run id -> (first seen, chapter positions of every picture the run has sent so far), so a picture never waits
# for an upper neighbour that the run has not sent: requests go out in page order, so one not seen by now never comes.
_expected: dict = {}


def positions(image: dict):
    """(first, last) chapter positions of a picture from its keys ("p4", and the keys of joined slices), else from
    the `position` its sender gave it (the browser extension's keys are address hashes), else None."""
    numbers = []
    for key in [image.get("key"), *(image.get("merged_keys") or [])]:
        match = _KEY.match(key) if isinstance(key, str) else None
        if match is None:
            given = image.get("position")
            return (given, given) if isinstance(given, int) else None
        numbers.append(int(match.group(1)))
    return (min(numbers), max(numbers)) if numbers else None


def _text_on_edge(result: dict, top: bool) -> list:
    height = result.get("height") or 0
    reach = page_capture_checks.CUT_EDGE_REACH_PX
    return [r for r in result.get("regions") or []
            if (r.get("source_text") or "").strip() and not r.get("skip")
            and (r["y"] <= reach if top else r["y"] + r["h"] >= height - reach)]


def _boxes_on_edge(result: dict, top: bool) -> list:
    """Every box touching the edge, read or not: a half whose text the reader missed (or a box left alone) is still
    the other half of a balloon whose neighbour read it, and the window reads it across the cut."""
    height = result.get("height") or 0
    reach = page_capture_checks.CUT_EDGE_REACH_PX
    return [r for r in result.get("regions") or []
            if (r["y"] <= reach if top else r["y"] + r["h"] >= height - reach)]


def _cut_pair(up: dict, low: dict):
    """(boxes of `up` on the cut, boxes of `low` on it): the edge boxes that share width with one on the other side,
    when at least one of them has text the reader read; else None."""
    ups, lows = _boxes_on_edge(up, top=False), _boxes_on_edge(low, top=True)
    cut_up = [a for a in ups if any(_shared(a, b) for b in lows)]
    cut_low = [b for b in lows if any(_shared(a, b) for a in ups)]
    read = _text_on_edge(up, top=False) + _text_on_edge(low, top=True)
    if not cut_up or not cut_low or not any(r in cut_up or r in cut_low for r in read):
        return None
    return cut_up, cut_low


def _shared(a: dict, b: dict) -> bool:
    overlap = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    return overlap >= MIN_SHARED_WIDTH * min(a["w"], b["w"])


def _decode(result: dict):
    from PIL import Image
    url = result.get("typeset_image") or ""
    if not url.startswith("data:image/"):
        return None
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")


def _window(upper: bytes, lower: bytes, rows: int):
    """PNG bytes of the last `rows` rows of `upper` above the first `rows` of `lower`."""
    from PIL import Image
    with Image.open(io.BytesIO(upper)) as a, Image.open(io.BytesIO(lower)) as b:
        a, b = a.convert("RGB"), b.convert("RGB")
        if b.width != a.width:
            b = b.resize((a.width, max(1, round(b.height * a.width / b.width))))
        canvas = Image.new("RGB", (a.width, 2 * rows), (255, 255, 255))
        canvas.paste(a.crop((0, a.height - rows, a.width, a.height)), (0, 0))
        canvas.paste(b.crop((0, 0, b.width, rows)), (0, rows))
        out = io.BytesIO()
        canvas.save(out, "PNG", compress_level=1)
        return out.getvalue()


def _in_window(region: dict, shift: int, rows: int) -> dict:
    """`region` of a picture in the window's coordinates, clipped to the window, `shift` being where the picture's row 0 lies."""
    top, bottom = max(0, region["y"] - shift), min(2 * rows, region["y"] + region["h"] - shift)
    return {**region, "y": top, "h": max(0, bottom - top)}


def _swallows(joined: dict, other: dict) -> bool:
    """Whether the window's joined region covers most of another region."""
    width = min(joined["x"] + joined["w"], other["x"] + other["w"]) - max(joined["x"], other["x"])
    height = min(joined["y"] + joined["h"], other["y"] + other["h"]) - max(joined["y"], other["y"])
    area = other["w"] * other["h"]
    return area > 0 and width > 0 and height > 0 and width * height >= SWALLOWED_SHARE * area


def _patch(window, scale_from: float, box: tuple, target, scale_to: float, at: tuple) -> None:
    """Copies `box` (window pixels) of `window` into `target` at `at` (its own pixels), between their scales."""
    from PIL import Image
    x0, y0, x1, y1 = box
    if y1 <= y0:
        return
    piece = window.crop((round(x0 * scale_from), round(y0 * scale_from), round(x1 * scale_from), round(y1 * scale_from)))
    size = (max(1, round((x1 - x0) * scale_to)), max(1, round((y1 - y0) * scale_to)))
    if piece.size != size:
        piece = piece.resize(size, Image.Resampling.LANCZOS)
    target.paste(piece, (round(at[0] * scale_to), round(at[1] * scale_to)))


def _encode(picture) -> str:
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=page_capture_checks.PREVIEW_JPEG_QUALITY)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def merge(upper: dict, lower: dict, read_window) -> bool:
    """Reads the window across the seam of `upper` and `lower` ({"content": bytes, "result": page answer}) with
    `read_window(png bytes)` and, for each balloon lying across the seam there, puts the window's lettering in
    both pictures' redraws inside that balloon's box. Their regions change to match. False, nothing changed,
    when no balloon of the window lies across a cut text region of both."""
    up, low = upper["result"], lower["result"]
    width, u_height, l_height = up.get("width") or 0, up.get("height") or 0, low.get("height") or 0
    if not width or abs((low.get("width") or 0) - width) > WIDTH_TOLERANCE_PX:
        get_logger().info("seam: not joined, the pictures differ in width (%s and %s)", width, low.get("width"))
        return False
    rows = min(WINDOW_ROWS, u_height, l_height)
    cut = _cut_pair(up, low)
    if rows < 40 or cut is None:
        get_logger().info("seam: not joined, no cut text pair (rows %s)", rows)
        return False
    cut_up, cut_low = cut
    window_png = _window(upper["content"], lower["content"], rows)
    answer = read_window(window_png)
    picture, top_pic, low_pic = (_decode(answer or {}), _decode(up), _decode(low))
    if picture is None or top_pic is None or low_pic is None:
        get_logger().info("seam: not joined, a picture to draw on was missing (the window read drew a picture: %s; upper %s, lower %s)",
                          picture is not None, top_pic is not None, low_pic is not None)
        return False
    _dump_window(upper, lower, rows, window_png, picture, answer, cut_up, cut_low)
    others = [_in_window(r, u_height - rows, rows) for r in up["regions"] if r not in cut_up] + \
             [_in_window(r, -rows, rows) for r in low["regions"] if r not in cut_low]
    # Punctuation alone ("." from a mis-read window) is no English: pasting it would blank both halves of the balloon.
    crossing = [r for r in answer["regions"] if r["y"] < rows < r["y"] + r["h"]
                and any(c.isalnum() for c in r.get("translated_text") or "")
                and any(_shared(r, c) for c in cut_up) and any(_shared(r, c) for c in cut_low)]
    if not crossing:
        _log_no_crossing(answer, rows, cut_up, cut_low)
        return False
    # A joined box that covers another balloon (of either page or of the window) would letter two balloons as one,
    # and the paste would replace that balloon's own lettering.
    covered = [o for r in crossing for o in [*others, *(a for a in answer["regions"] if a is not r)] if _swallows(r, o)]
    if covered:
        get_logger().info("seam: the joined read covers another balloon, both pictures left as read")
        return False
    s_window = picture.width / answer["width"]
    up_regions, low_regions = list(up["regions"]), list(low["regions"])
    s_up, s_low = top_pic.width / width, low_pic.width / width
    for r in crossing:
        x0, x1 = max(0, r["x"] - PASTE_MARGIN_PX), min(width, r["x"] + r["w"] + PASTE_MARGIN_PX)
        y0, y1 = max(0, r["y"] - PASTE_MARGIN_PX), min(2 * rows, r["y"] + r["h"] + PASTE_MARGIN_PX)
        _patch(picture, s_window, (x0, y0, x1, min(y1, rows)), top_pic, s_up, (x0, u_height - rows + y0))
        _patch(picture, s_window, (x0, max(y0, rows), x1, y1), low_pic, s_low, (x0, max(y0, rows) - rows))
        up_regions = _replace_regions(up_regions, cut_up, r, u_height - rows, 0, u_height)
        low_regions = _replace_regions(low_regions, cut_low, r, -rows, 0, l_height)
    # Assigned only once everything is drawn: a failure half way leaves both pictures exactly as read.
    up["typeset_image"], low["typeset_image"] = _encode(top_pic), _encode(low_pic)
    up["regions"], low["regions"] = up_regions, low_regions
    _recount_untranslated(up)
    _recount_untranslated(low)
    return True


def _box(r: dict) -> tuple:
    return (r["x"], r["y"], r["w"], r["h"])


def _log_no_crossing(answer: dict, rows: int, cut_up: list, cut_low: list) -> None:
    """Why a window read joined nothing, as geometry only: which of the tests each window box failed."""
    regions = answer.get("regions") or []
    across = [r for r in regions if r["y"] < rows < r["y"] + r["h"]]
    get_logger().info(
        "seam: not joined, window cut row %s: %d boxes, %d across the cut, %d of those with English; "
        "across boxes %s; upper cut boxes %s; lower cut boxes %s",
        rows, len(regions), len(across), sum(1 for r in across if (r.get("translated_text") or "").strip()),
        [_box(r) for r in across], [_box(r) for r in cut_up], [_box(r) for r in cut_low])


def _dump_window(upper: dict, lower: dict, rows: int, window_png: bytes, picture, answer: dict,
                 cut_up: list, cut_low: list) -> None:
    """Writes what a window read saw and answered into the folder named by BAIHE_SEAM_DUMP, for a test run
    on the test copy; unset, it does nothing."""
    folder = os.environ.get("BAIHE_SEAM_DUMP")
    if not folder:
        return
    import json
    os.makedirs(folder, exist_ok=True)
    stamp = f"{upper['result'].get('key') or 'x'}-{lower['result'].get('key') or 'x'}-{int(time.time() * 1000)}"
    with open(os.path.join(folder, f"window-{stamp}-input.png"), "wb") as f:
        f.write(window_png)
    picture.save(os.path.join(folder, f"window-{stamp}-answer.png"))
    keep = ("x", "y", "w", "h", "kind", "source_text", "translated_text", "skip", "untranslated")
    with open(os.path.join(folder, f"window-{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "answer_regions": [{k: r.get(k) for k in keep} for r in answer.get("regions") or []],
                   "upper_regions": [{k: r.get(k) for k in keep} for r in upper["result"].get("regions") or []],
                   "lower_regions": [{k: r.get(k) for k in keep} for r in lower["result"].get("regions") or []],
                   "upper_cut": [_box(r) for r in cut_up], "lower_cut": [_box(r) for r in cut_low]}, f, ensure_ascii=False)


_UNTRANSLATED_NOTE = re.compile(r"\d+ lines? still had no translation")


def _recount_untranslated(result: dict) -> None:
    """The count and warning of lines left without English, after a join gave a cut half its English. The count
    of the phone's warning must follow the regions, or a finished page still says a line is missing."""
    left = sum(1 for r in result["regions"] if r.get("untranslated"))
    notes = [n for n in result.get("notes") or [] if not (n and _UNTRANSLATED_NOTE.match(str(n[1])))]
    if left:
        notes.append(["warning", f"{left} line{'s' if left != 1 else ''} still had no translation after a retry"])
    result["notes"], result["untranslated_lines"] = notes, left


def _replace_regions(regions: list, cut: list, joined: dict, shift: int, top: int, bottom: int) -> list:
    """`regions` with the cut halves of `joined` given way to `joined` clipped to the picture."""
    first, last = max(joined["y"] + shift, top), min(joined["y"] + joined["h"] + shift, bottom)
    if last <= first:
        return regions
    mine = [c for c in cut if _shared(joined, c)]
    kept = [r for r in regions if not any(r is c for c in mine)]
    kept.append({**joined, "y": first, "h": last - first, "seam_joined": True})
    return kept


_merge_lock = threading.Lock()


class _Held:
    def __init__(self, run_id, image, result, emit, token):
        self.run_id, self.image, self.result, self.emit, self.token = run_id, image, result, emit, token
        self.born = time.monotonic()
        span = positions(image)
        if span is None:
            raise ValueError("a held picture needs chapter positions")
        self.first, self.last = span
        self.top = bool(_boxes_on_edge(result, top=True))
        self.bottom = bool(_boxes_on_edge(result, top=False))
        self.waiting = {side for side, open_ in (("top", self.top), ("bottom", self.bottom)) if open_}
        self.done = False
        self.emitted = False
        self.merging = False
        self.idle_seen = False
        self.timer = None


def submit(run_id: str, image: dict, result: dict, emit, token, read_window) -> None:
    """Sends `result` on through `emit(result)`: at once when neither of its edges has text on it, else once the
    picture on that edge has been read and the two have been joined, or after HOLD_SECONDS. `token` names the
    request, for `wait`; `read_window(png bytes)` reads a window across a seam like a picture."""
    if not run_id or positions(image) is None:
        emit(result)
        return
    held = _Held(run_id, image, result, emit, token)
    pairs = []
    with _cond:
        _drop_old()
        _entries[(run_id, held.first)] = held
        below, above = _entry_at(run_id, held.last + 1, "first"), _entry_at(run_id, held.first - 1, "last")
        if below is not None:
            if held.bottom and below.top and "top" in below.waiting and _cut_pair(held.result, below.result):
                pairs.append((held, below))
            else:
                held.waiting.discard("bottom")
                if held.bottom or below.top:
                    get_logger().info("seam p%s|p%s: nothing to join, a side has no text on the cut", held.last, below.first)
                if below.top:
                    below.waiting.discard("top")    # this picture has nothing on the seam to join
        if above is None and held.first - 1 not in _expected.get(run_id, (0, set()))[1]:
            held.waiting.discard("top")     # the run sent nothing above this picture: nothing is coming
        if above is not None:
            if held.top and above.bottom and "bottom" in above.waiting and _cut_pair(above.result, held.result):
                pairs.append((above, held))
            else:
                held.waiting.discard("top")
                if held.top or above.bottom:
                    get_logger().info("seam p%s|p%s: nothing to join, a side has no text on the cut", above.last, held.first)
                if above.bottom:
                    above.waiting.discard("bottom")
        for upper, lower in pairs:
            upper.merging = lower.merging = True
        for other in (below, above):
            if other is not None:
                _release_free(other)
        _release_free(held)
        if not held.done:
            _arm(held)
    _flush()
    for upper, lower in pairs:
        try:
            # One at a time: a picture between two seams is in two pairs, and the second join must see the first.
            with _merge_lock:
                joined = merge({"content": upper.image["content"], "result": upper.result},
                               {"content": lower.image["content"], "result": lower.result}, read_window)
            get_logger().info("seam p%s|p%s: %s after %.1f s", upper.last, lower.first,
                      "joined" if joined else "window read, nothing to join", time.monotonic() - upper.born)
        except Exception:
            get_logger().warning("seam p%s|p%s: window failed, both left as read", upper.last, lower.first)
        with _cond:
            upper.waiting.discard("bottom")
            lower.waiting.discard("top")
            _release_free(upper)
            _release_free(lower)
        _flush()


def expect(run_id: str, images: list) -> None:
    """Records the positions of a request's pictures as soon as it arrives, before any of them is read."""
    if not run_id:
        return
    with _cond:
        born, seen = _expected.setdefault(run_id, (time.monotonic(), set()))
        for image in images:
            span = positions(image)
            if span is not None:
                seen.update(range(span[0], span[1] + 1))


def _drop_old() -> None:
    cutoff = time.monotonic() - REMEMBER_SECONDS
    for run in [r for r, (born, _) in _expected.items() if born < cutoff]:
        del _expected[run]
    for key in [k for k, e in _entries.items() if e.born < cutoff and e.emitted]:
        del _entries[key]


def _entry_at(run_id, position, end):
    """The entry of `run_id` whose first (or last) position is `position`."""
    for (rid, _first), entry in _entries.items():
        if rid == run_id and (entry.first if end == "first" else entry.last) == position:
            return entry
    return None


def _release_free(held) -> None:
    """Queues `held` to go out once no seam of it is left waiting. Called with the lock held; `_flush` sends."""
    if held.done or held.waiting:
        return
    held.done = True
    _ready.append(held)


def _flush() -> None:
    """Sends what `_release_free` queued, outside the lock: a stalled phone connection must not hold it."""
    while True:
        with _cond:
            if not _ready:
                return
            held = _ready.pop()
        try:
            held.emit(held.result)
        finally:
            if held.timer is not None:
                held.timer.cancel()
            with _cond:
                held.emitted = True
                held.image = held.result = None
                _cond.notify_all()


def _arm(held) -> None:
    left = HOLD_SECONDS - (time.monotonic() - held.born)
    held.timer = threading.Timer(max(0.0, min(IDLE_CHECK_SECONDS, left)), _expire, args=(held,))
    held.timer.daemon = True
    held.timer.start()


def _expire(held) -> None:
    with _cond:
        if held.merging or held.done:
            return      # the joining sends it
        waited = time.monotonic() - held.born
        if waited < HOLD_SECONDS:
            # Idle on two checks in a row: the gap between two of the phone's requests is short, and the
            # neighbour of this picture may be the page that request is about to bring.
            seen_idle = quick_read_runs.idle(held.run_id) is True
            again = seen_idle and not held.idle_seen
            held.idle_seen = seen_idle
            if not seen_idle or again:
                _arm(held)
                return
        get_logger().info("seam at p%s-p%s: %s after %.1f s, sent as read", held.first, held.last,
                          "timed out" if waited >= HOLD_SECONDS else "no more pages coming", waited)
        held.waiting.clear()
        _release_free(held)
    _flush()


def wait(token, timeout: float = HOLD_SECONDS + 5) -> None:
    """Returns once every picture `submit` took for this request has gone out, or after `timeout`."""
    with _cond:
        _cond.wait_for(lambda: all(e.emitted for e in _entries.values() if e.token is token), timeout)


def forget(run_id: str) -> None:
    with _cond:
        _expected.pop(run_id, None)
        for key in [k for k in _entries if k[0] == run_id]:
            del _entries[key]
