"""Quick read: reads a window across the seam between two pictures and puts what it lettered over that seam back into both."""

import io

SEAM_WINDOW_ROWS = 600
# Kept off the balloon's box so its outline and the glow round the lettering come across with it.
PATCH_PAD_PX = 12
WIDTH_TOLERANCE = 3
SCALE_TOLERANCE = 0.01


def seam_window(upper: bytes, lower: bytes, rows: int = SEAM_WINDOW_ROWS):
    """(PNG of the last `rows` of `upper` stacked over the first `rows` of `lower`, the seam row in
    it, rows taken from each), or None when the pictures cannot be read or differ in width."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(upper)) as top, Image.open(io.BytesIO(lower)) as bottom:
            if abs(top.width - bottom.width) > WIDTH_TOLERANCE:
                return None
            take_top, take_bottom = min(rows, top.height), min(rows, bottom.height)
            canvas = Image.new("RGB", (top.width, take_top + take_bottom), (255, 255, 255))
            canvas.paste(top.convert("RGB").crop((0, top.height - take_top, top.width, top.height)), (0, 0))
            canvas.paste(bottom.convert("RGB").resize((top.width, bottom.height)).crop((0, 0, top.width, take_bottom))
                         if bottom.width != top.width else bottom.convert("RGB").crop((0, 0, top.width, take_bottom)),
                         (0, take_top))
            out = io.BytesIO()
            canvas.save(out, "PNG", compress_level=1)
    except Exception:
        return None
    return out.getvalue(), take_top, take_top, take_bottom


def crossing_regions(regions: list, seam_row: int) -> list:
    """The regions of the window's read whose box runs across the seam row."""
    return [r for r in regions if r["y"] < seam_row < r["y"] + r["h"]]


def patch_box(region: dict, window_width: int, window_height: int) -> tuple:
    """(x0, y0, x1, y1) of `region` plus the padding, inside the window."""
    return (max(0, region["x"] - PATCH_PAD_PX), max(0, region["y"] - PATCH_PAD_PX),
            min(window_width, region["x"] + region["w"] + PATCH_PAD_PX),
            min(window_height, region["y"] + region["h"] + PATCH_PAD_PX))


def patch_pages(upper_page, lower_page, window_done, window_size: tuple, seam_row: int, box: tuple):
    """(upper, lower) PIL pictures with the rows of `box` taken from the finished window, or None when
    the pictures are not at one scale. `upper_page` and `lower_page` are the pages' finished
    pictures, `window_done` the finished window, `window_size` the window sent, `seam_row` the seam in
    it, `box` the part to copy. Only the box changes, so what the pages already show stays."""
    width, height = window_size
    scale = upper_page.width / width
    if (abs(window_done.width / width - scale) > SCALE_TOLERANCE or abs(lower_page.width / width - scale) > SCALE_TOLERANCE
            or abs(window_done.height - round(height * scale)) > 1):
        return None
    x0, y0, x1, y1 = box
    sx0, sx1 = round(x0 * scale), round(x1 * scale)
    seam = round(seam_row * scale)
    upper, lower = upper_page.copy(), lower_page.copy()
    top_rows, bottom_rows = round(y0 * scale), round(y1 * scale)
    if top_rows < seam:
        piece = window_done.crop((sx0, top_rows, sx1, seam))
        upper.paste(piece, (sx0, upper.height - (seam - top_rows)))
    if bottom_rows > seam:
        piece = window_done.crop((sx0, seam, sx1, bottom_rows))
        lower.paste(piece, (sx0, 0))
    return upper, lower
