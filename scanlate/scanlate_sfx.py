"""scanlate/scanlate_sfx.py -- the small English gloss set beside a sound effect that stays on the art."""

# A gloss is a note beside the lettering, not a replacement for it: the effect is
# part of the picture, so it is never painted out.
_MIN_PX = 14
_MAX_PX = 30
_LARGE_REGION_PX = 200
_LARGE_MAX_PX = 48
_GAP_PX = 6
_MAX_WIDTH_SHARE = 0.4        # of the page's width, so a long answer wraps instead of crossing the page


def is_glossed(region: dict) -> bool:
    """True for a left-as-it-is sound effect that has a translation to set beside it."""
    return (region.get("kind") == "sfx" and not region.get("include_sfx") and not region.get("skip")
            and bool((region.get("translated_text") or "").strip()))


def _wrap(draw, text: str, font, max_width: int) -> list:
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and draw.textlength(trial, font=font) > max_width:
            lines.append(current)
            current = word
        else:
            current = trial
    return lines + [current] if current else lines


_DARK = 90  # a pixel of a black drawing
_DARK_SHARE_MAX = 0.3  # of the gloss's spot; hatching and speed lines take less


def _overlap(a: tuple, b: dict) -> int:
    """Area where rectangle `a` (left, top, width, height) overlaps box `b`."""
    ox = min(a[0] + a[2], b["x"] + b["w"]) - max(a[0], b["x"])
    oy = min(a[1] + a[3], b["y"] + b["h"]) - max(a[1], b["y"])
    return ox * oy if ox > 0 and oy > 0 else 0


def _candidates(region: dict, width: int, height: int):
    """Top-left corners round the effect, nearest sides first: right, below, left, above,
    each lined up with the effect's start, middle and end so a crowded side still has a slot."""
    x, y, w, h = region["x"], region["y"], region["w"], region["h"]
    for dy in (0, (h - height) // 2, h - height):
        yield x + w + _GAP_PX, y + dy
    for dx in (0, (w - width) // 2, w - width):
        yield x + dx, y + h + _GAP_PX
    for dy in (0, (h - height) // 2, h - height):
        yield x - _GAP_PX - width, y + dy
    for dx in (0, (w - width) // 2, w - width):
        yield x + dx, y - _GAP_PX - height


def _origin(region: dict, width: int, height: int, page_w: int, page_h: int,
            avoid: tuple = (), bounds: dict | None = None, gray=None):
    """Top-left of the gloss: the first spot beside the effect inside `bounds` (default the
    page) that covers none of the boxes in `avoid`, else the spot covering the least of them;
    with nothing to avoid, the right side pushed back inside the page when no side fits.
    `gray`: the page, so that a spot over a black drawing is taken only when all are."""
    area = bounds or {"x": 0, "y": 0, "w": page_w, "h": page_h}
    best = on_drawing = None
    spots = list(_candidates(region, width, height))
    # When avoid boxes are present, also try placing just past each one's far edges aligned
    # with the region's centre. The fixed offsets from _candidates can miss a zero-cost slot
    # when avoid-box edges fall between them (e.g. a neighbour whose bottom clips the below row).
    if avoid:
        # _GAP_PX keeps the extra candidates clear of the bounds edge, so stroke bleed stays in bounds.
        cx = max(region["x"] + (region["w"] - width) // 2, area["x"] + _GAP_PX)
        cy = max(region["y"] + (region["h"] - height) // 2, area["y"] + _GAP_PX)
        # Candidates just past each avoid box's far edge, also constrained past the region itself so
        # the gloss is never placed over the art it annotates when bounds == region.
        reach = {"x": region["x"] - 2 * width, "y": region["y"] - 2 * height,
                 "w": region["w"] + 4 * width, "h": region["h"] + 4 * height}
        for other in avoid:
            if not _overlap((other["x"], other["y"], other["w"], other["h"]), reach):
                continue        # past a box elsewhere on the page the gloss would say nothing of this effect
            spots += [
                (cx, max(region["y"] + region["h"] + _GAP_PX, other["y"] + other["h"] + _GAP_PX)),
                (cx, min(region["y"] - height - _GAP_PX, other["y"] - height - _GAP_PX)),
                (max(region["x"] + region["w"] + _GAP_PX, other["x"] + other["w"] + _GAP_PX), cy),
                (min(region["x"] - width - _GAP_PX, other["x"] - width - _GAP_PX), cy),
            ]
    # With nothing to avoid, only the first spot on each side is tried, as it always was.
    for left, top in (spots if (avoid or bounds) else spots[::3]):
        if not (0 <= left and left + width <= page_w and 0 <= top and top + height <= page_h):
            continue
        outside = width * height - _overlap((left, top, width, height), area)
        cost = outside + sum(_overlap((left, top, width, height), other) for other in avoid)
        if cost == 0:
            dark = 0.0 if gray is None else (gray[int(top):int(top + height), int(left):int(left + width)] < _DARK).mean()
            if dark <= _DARK_SHARE_MAX:
                return left, top
            if on_drawing is None or dark < on_drawing[0]:
                on_drawing = (dark, left, top)
        elif best is None or cost < best[0]:
            best = (cost, left, top)
    if on_drawing is not None:
        return on_drawing[1], on_drawing[2]
    if best is not None and (avoid or bounds):
        return best[1], best[2]
    x, y, w = region["x"], region["y"], region["w"]
    return (min(max(0, x + w + _GAP_PX), max(0, page_w - width)),
            min(max(0, y), max(0, page_h - height)))


def _gloss_colours(region: dict, page_bgr=None) -> tuple:
    """Pick the fill and stroke colours for the gloss.  When the original
    SFX has a distinct ink colour, the English gloss uses it with a white
    outline; plain black/white lettering keeps white-on-black."""
    if page_bgr is not None:
        from scanlate.scanlate_ink import sampled_ink_color
        ink = sampled_ink_color(page_bgr, region)
        if ink is not None:
            light = sum(ink[:3]) / 3 > 180
            outline = (0, 0, 0) if light else (255, 255, 255)
            return ink, outline
    return (255, 255, 255), (0, 0, 0)


def draw_gloss(pil_img, region: dict, font_path: str | None = None, avoid: tuple = (),
               bounds: dict | None = None, page_bgr=None) -> None:
    """Sets `region`'s translation beside it. `avoid`: boxes the gloss must not cover (other
    lettering); `bounds`: the box it must stay in (the panel). A narrower wrap is tried
    when the first one has no free spot.
    `page_bgr`: the page as BGR, for sampling the SFX ink colour (a glossed sound effect is never erased, so it is still its original ink)."""
    from PIL import ImageDraw, ImageFont
    from scanlate.scanlate_text_layout import face_and_text
    text, path = face_and_text(region["translated_text"].strip(), font_path, "regular")
    if not text.strip():
        return
    short_side = min(region["w"], region["h"])
    cap = _LARGE_MAX_PX if short_side >= _LARGE_REGION_PX else _MAX_PX
    size = int(min(max(short_side * 0.4, _MIN_PX), cap))
    draw = ImageDraw.Draw(pil_img)
    page_w, page_h = pil_img.size
    fill, stroke_fill = _gloss_colours(region, page_bgr)
    gray = None if page_bgr is None else page_bgr.min(axis=2)
    best = None
    for try_size in range(size, max(_MIN_PX - 1, size - 7), -2):
        font = ImageFont.truetype(path, try_size) if path else ImageFont.load_default()
        line_h = int(try_size * 1.2)
        for share in ((_MAX_WIDTH_SHARE, _MAX_WIDTH_SHARE / 2, _MAX_WIDTH_SHARE / 4) if (avoid or bounds)
                      else (_MAX_WIDTH_SHARE,)):
            lines = _wrap(draw, text, font, int(page_w * share))
            width = int(max(draw.textlength(line, font=font) for line in lines))
            left, top = _origin(region, width, line_h * len(lines), page_w, page_h, avoid, bounds, gray)
            rect = (left, top, width, line_h * len(lines))
            area = bounds or {"x": 0, "y": 0, "w": page_w, "h": page_h}
            cost = width * line_h * len(lines) - _overlap(rect, area) + sum(_overlap(rect, o) for o in avoid)
            if best is None or cost < best[0]:
                best = (cost, lines, left, top, try_size)
            if cost == 0:
                break
        if best is not None and best[0] == 0:
            break
    assert best is not None
    _, lines, left, top, final_size = best
    line_h = int(final_size * 1.2)
    stroke = max(2, final_size // 8)
    for i, line in enumerate(lines):
        draw.text((left, top + i * line_h), line, font=font, fill=fill,
                  stroke_width=stroke, stroke_fill=stroke_fill)
