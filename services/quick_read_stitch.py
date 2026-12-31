"""Quick read: joins consecutive webtoon slices into taller chunks so a bubble on a seam is read whole."""

import io

# A site's slices are short (a few hundred to ~1,200 px); anything taller is a real page.
MAX_SLICE_HEIGHT = 1200
# A whole comic page is about 1.4 times taller than wide and is never joined to the next one; a strip's
# slice is squarer. Joining real pages would put two pages in one picture.
MAX_SLICE_ASPECT = 1.2
# Below this a picture is a landscape frame or spread, not a strip slice.
MIN_SLICE_ASPECT = 0.6
TARGET_CHUNK_HEIGHT = 2000
# Under the reader's 3 MP per-region cap even for a wide chunk.
MAX_CHUNK_PIXELS = 2_500_000
# A chunk ends at a slice edge where nothing drawn crosses: in these many rows each side of it, at
# most QUIET_EDGE_SPECK_PX pixels a row (a speck) stray further than this from the row's own grey,
# so not even a balloon's two thin outline strokes cross it.
QUIET_EDGE_ROWS = 6
QUIET_EDGE_SPREAD = 12
QUIET_EDGE_SPECK_PX = 2
# Some sites cut a continuous strip into page-shaped pictures, and a balloon then runs from one into
# the next: read apart, each half came back line by line, every line translated alone. Two such
# pictures are joined when the drawing runs on across the seam: the rows either side of it differ
# by at most this much grey on average (a cut inside one picture measured 1-14, the seam between
# two real pages 50 or more), and by no more than this many times the difference between
# neighbouring rows inside each picture.
SEAM_MATCH_GREY = 35
SEAM_MATCH_RATIO = 2.0
# Only two pages at a time. The model's 3 MP cap is per inpainted region (a balloon), not per picture;
# 3.6 MP lets two 760x2200 pages join as one picture, which is read like the 2.5 MP chunks already are.
# Pairs past it fall back to the cut-at-a-gutter reading in quick_read_pairs.
PAGE_PAIR_MAX_PIXELS = 3_600_000
PAGE_PAIR_WIDTH_TOLERANCE = 3
# Two pictures that meet in the same dark flat colour (a caption's glow on black, at the very edge or a
# few rows in) with drawing this close on both sides are one picture: the edge test calls a plain or
# glowing black seam a clean cut, but a cut between a caption's lines is not. Re-cut uses the same test.
DARK_SEAM_MAX_GREY = 80
DARK_SEAM_DRAWING_WITHIN_PX = 80
SEAM_SPECK_DEVIATION = 12
# A row is a gutter when it is nearly one flat grey; the strip slicer uses the same test.
GUTTER_ROW_STD = 6
CALM_ROW_STD = 20
# A vertical step this big between the rows either side of a row is an edge running along it.
ALONG_EDGE_STEP = 40
# A pair of tall pages that does not fit in one picture is cut again this far either side of its
# old seam at most, and neither part may end up shorter than the minimum.
RECUT_REACH_PX = 500
RECUT_MIN_PART_PX = 400
# Only a real gutter counts: a thinner flat band can be the space between two lines inside a balloon.
RECUT_GUTTER_MIN_PX = 24


def _size(content: bytes):
    from PIL import Image
    try:
        with Image.open(io.BytesIO(content)) as image:
            return image.size
    except Exception:
        return None


def _plain_rows(content: bytes, top: bool) -> bool:
    """Whether the picture's first (`top`) or last QUIET_EDGE_ROWS rows are plain background."""
    import numpy as np
    from PIL import Image
    try:
        with Image.open(io.BytesIO(content)) as image:
            height = image.size[1]
            band = (0, min(QUIET_EDGE_ROWS, height)) if top else (max(0, height - QUIET_EDGE_ROWS), height)
            rows = np.asarray(image.convert("L").crop((0, band[0], image.size[0], band[1])), dtype=np.int16)
    except Exception:
        return False
    if not rows.size:
        return False
    stray = np.abs(rows - np.median(rows, axis=1, keepdims=True)) > QUIET_EDGE_SPREAD
    return bool((stray.sum(axis=1) <= QUIET_EDGE_SPECK_PX).all())


def _edge_rows(content: bytes, top: bool):
    """The picture's first (`top`) or last two rows in gray, or None when it can't be read."""
    import numpy as np
    from PIL import Image
    try:
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            band = (0, 0, width, min(2, height)) if top else (0, max(0, height - 2), width, height)
            return np.asarray(image.crop(band).convert("L"), dtype=np.int16)
    except Exception:
        return None


def drawing_runs_on(upper: bytes, lower: bytes) -> bool:
    """Whether the drawing at the bottom of `upper` continues at the top of `lower` (same width):
    both seam rows carry drawing, and they match about as well as neighbouring rows do."""
    import numpy as np
    above, below = _edge_rows(upper, top=False), _edge_rows(lower, top=True)
    if above is None or below is None or above.shape[0] < 2 or below.shape[0] < 2:
        return False
    # Tolerate ±3 px width difference by cropping to the narrower.
    min_w = min(above.shape[1], below.shape[1])
    if abs(above.shape[1] - below.shape[1]) > PAGE_PAIR_WIDTH_TOLERANCE:
        return False
    above, below = above[:, :min_w], below[:, :min_w]
    if above.shape != below.shape:
        return False
    for row in (above[-1], below[0]):
        # A plain edge row (white margin, flat bleed) matches any other plain one.
        if int((np.abs(row - np.median(row)) > QUIET_EDGE_SPREAD).sum()) <= QUIET_EDGE_SPECK_PX:
            return False
    seam = float(np.abs(above[-1] - below[0]).mean())
    inside = (float(np.abs(above[-1] - above[-2]).mean()) + float(np.abs(below[1] - below[0]).mean())) / 2
    return seam <= SEAM_MATCH_GREY and seam <= SEAM_MATCH_RATIO * max(inside, 1.0)


def dark_seam_runs_on(upper: bytes, lower: bytes) -> bool:
    """Whether two pages meet in the same dark flat colour with drawing close on both sides. False for
    a picture that cannot be read: pictures come from sites, and a raise would fail the whole request."""
    import numpy as np
    from PIL import Image

    def band(content, top):
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            box = (0, 0, width, min(DARK_SEAM_DRAWING_WITHIN_PX, height)) if top else (
                0, max(0, height - DARK_SEAM_DRAWING_WITHIN_PX), width, height)
            return np.asarray(image.crop(box).convert("L"), dtype=np.int16)
    try:
        above, below = band(upper, False), band(lower, True)
    except Exception:
        return False
    if abs(above.shape[1] - below.shape[1]) > PAGE_PAIR_WIDTH_TOLERANCE:
        return False

    def specks(rows):
        return (np.abs(rows - np.median(rows, axis=1, keepdims=True)) > SEAM_SPECK_DEVIATION).sum(axis=1)
    edge_up, edge_down = above[-1], below[0]
    grey_up, grey_down = float(np.median(edge_up)), float(np.median(edge_down))
    return bool(
        max(grey_up, grey_down) < DARK_SEAM_MAX_GREY
        and abs(grey_up - grey_down) <= SEAM_SPECK_DEVIATION
        and (specks(above) > QUIET_EDGE_SPECK_PX).any()
        and (specks(below) > QUIET_EDGE_SPECK_PX).any())


def row_stats(content: bytes):
    """(empty, ink, calm) per row: empty when nearly one flat grey, ink the share of pixels off the row's grey plus the share on an edge running along it, calm when only loosely flat."""
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(content)) as image:
        gray = np.asarray(image.convert("L"), dtype=np.float32)
    off = np.abs(gray - np.median(gray, axis=1, keepdims=True)) > SEAM_SPECK_DEVIATION
    spread = gray.std(axis=1)
    # A forced cut that runs along a balloon's arc or a panel line shows as a seam, so such rows cost as much as ink.
    along = np.zeros(len(gray), dtype=np.float32)
    if len(gray) > 2:
        along[1:-1] = (np.abs(gray[2:] - gray[:-2]) > ALONG_EDGE_STEP).mean(axis=1)
    return spread < GUTTER_ROW_STD, off.mean(axis=1) + along, spread < CALM_ROW_STD


def _quiet_cut(rows, lo: int, hi: int, ideal: int, minimum: int):
    """The middle of the run of at least `minimum` True rows inside [lo, hi) nearest `ideal`, or None."""
    import numpy as np
    padded = np.concatenate(([False], np.asarray(rows, dtype=bool)[lo:hi], [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    found = [lo + (a + b) // 2 for a, b in zip(edges[::2].tolist(), edges[1::2].tolist()) if b - a >= minimum]
    return min(found, key=lambda y: abs(y - ideal)) if found else None


def seam_cut(upper: bytes, lower: bytes):
    """The row of the two pictures stacked (upper on top) at which they can be cut again without
    cutting lettering: a gutter near the seam they met at. None when no gutter lies near, or a
    picture cannot be read. Never raises: pictures come from sites."""
    import numpy as np
    upper_size, lower_size = _size(upper), _size(lower)
    if upper_size is None or lower_size is None or abs(upper_size[0] - lower_size[0]) > PAGE_PAIR_WIDTH_TOLERANCE:
        return None
    try:
        # Row by row for each picture, so the pair is never held as one tall picture.
        empty = np.concatenate([row_stats(upper)[0], row_stats(lower)[0]])
    except Exception:
        return None
    total, seam = len(empty), upper_size[1]
    lo, hi = max(RECUT_MIN_PART_PX, seam - RECUT_REACH_PX), min(total - RECUT_MIN_PART_PX, seam + RECUT_REACH_PX)
    return _quiet_cut(empty, lo, hi, seam, RECUT_GUTTER_MIN_PX)


def _seam_runs_on(upper: bytes, lower: bytes, dark_seams: bool) -> bool:
    return drawing_runs_on(upper, lower) or (dark_seams and dark_seam_runs_on(upper, lower))


def _moved_seam(upper: dict, lower: dict):
    """A pair too tall to read as one picture, with a drawing running across its seam. With a gutter
    near the seam, the two are marked as one pair to be read as two parts cut there (the bridge puts
    the redraws back at the seam, so each page keeps its own size). With none, the two edges are
    named as cut, and an empty box on them is left alone, and text is read in each half like on an unjoined page."""
    cut = seam_cut(upper["content"], lower["content"])
    if cut is None:
        return (dict(upper, cut_edges=tuple(upper.get("cut_edges", ())) + ("bottom",)),
                dict(lower, cut_edges=tuple(lower.get("cut_edges", ())) + ("top",)))
    return dict(upper, pair_cut=cut, pair_role="upper"), dict(lower, pair_cut=cut, pair_role="lower")


def _join(parts: list) -> bytes:
    """One PNG: lossless, so joining never costs the reader any detail."""
    from PIL import Image
    width = parts[0][1][0]
    canvas = Image.new("RGB", (width, sum(size[1] for _c, size in parts)), (255, 255, 255))
    top = 0
    for content, size in parts:
        with Image.open(io.BytesIO(content)) as image:
            # Transparent areas become white paper, not the black an alpha-less convert would give.
            rgba = image.convert("RGBA")
            canvas.paste(rgba, (0, top), rgba)
        top += size[1]
    out = io.BytesIO()
    # Never sent or stored for good (the picture sent is packed on its own), so
    # the fast level: level 6 cost 0.15-0.27 s a chunk for a 0-8% smaller file.
    canvas.save(out, "PNG", compress_level=1)
    return out.getvalue()


def _carried_edges(group: list, cut_edges: tuple) -> tuple:
    """`cut_edges` plus the edge marks the group's first and last pictures already carry: a page cut
    through lettering at its top stays cut there when joined to the page below it."""
    if not group:
        return cut_edges
    marks = [("top", group[0][0]), ("bottom", group[-1][0])]
    return cut_edges + tuple(edge for edge, image in marks
                             if edge in image.get("cut_edges", ()) and edge not in cut_edges)


def _with_cut_edges(group: list, cut_edges: tuple) -> list:
    """The slices of `group` as they are, the first and last carrying the chunk's cut edges."""
    slices = [image for image, _s in group]
    if "top" in cut_edges:
        slices[0] = dict(slices[0], cut_edges=tuple(slices[0].get("cut_edges", ())) + ("top",))
    if "bottom" in cut_edges:
        slices[-1] = dict(slices[-1], cut_edges=tuple(slices[-1].get("cut_edges", ())) + ("bottom",))
    return slices


def _cut_from_previous_page(previous, image: dict, out: list, dark_seams: bool) -> dict:
    """`image`, with the edge it shares with the page before it (`previous`, that page's bytes) named as
    cut when drawing runs across that seam but the two were not joined, because the page before is
    already in a pair: an empty box on the cut is left alone, text is read in each half. The page before
    is marked in `out`."""
    if previous is None or not out or not _seam_runs_on(previous, image["content"], dark_seams):
        return image
    out[-1] = dict(out[-1], cut_edges=tuple(out[-1].get("cut_edges", ())) + ("bottom",))
    return dict(image, cut_edges=tuple(image.get("cut_edges", ())) + ("top",))


def stitch(decoded: list, max_bytes: int, target_height: int = TARGET_CHUNK_HEIGHT, dark_seams: bool = False) -> list:
    """`decoded` with each run of consecutive same-width slices replaced by one chunk. A chunk keeps
    the first slice's key and url and lists the other slices' keys in `merged_keys`, so the phone
    shows it where the first slice stood. Cuts fall only on slice edges, at the last quiet one when
    the chunk is full; a chunk cut at an edge with drawing across it says so in `cut_edges`
    ("top", "bottom"), so a box that reads as nothing there is left alone. A picture
    with no bytes, a tall one or one shaped like a whole page, a different width, or a run that
    cannot be joined stays as it was. With `dark_seams`, two page-shaped pictures that meet in the same
    flat black with drawing close on both sides are joined too (webtoon strips; not for manga pages)."""
    out, run = [], []
    cut_above = [False]
    plain = {}

    def plain_rows(image, top):
        # Each edge of a slice is looked at once, however many times a full chunk is re-cut.
        if (id(image), top) not in plain:
            plain[id(image), top] = _plain_rows(image["content"], top)
        return plain[id(image), top]

    def flush(count=None, cut_below=False):
        group = run[:count]
        del run[:count]
        cut_edges = _carried_edges(group, (("top",) if cut_above[0] else ()) + (("bottom",) if cut_below else ()))
        cut_above[0] = cut_below
        if len(group) < 2:
            out.extend(_with_cut_edges(group, cut_edges))
            return
        try:
            content = _join([(image["content"], size) for image, size in group])
        except Exception:
            out.extend(_with_cut_edges(group, cut_edges))
            return
        if len(content) > max_bytes:
            out.extend(_with_cut_edges(group, cut_edges))
            return
        first = group[0][0]
        out.append({"key": first["key"], "url": first["url"], "content_type": "image/png",
                    "content": content, "merged_keys": [image["key"] for image, _s in group[1:]],
                    "run_claim": [d for image, _s in group for d in image.get("run_claim") or ()],
                    **({"cut_edges": cut_edges} if cut_edges else {})})

    lone_page: list = [None]

    def join_page_pair(image, size) -> bool:
        """Puts `image` in `out` joined to the page picture just before it when a drawing runs across their seam, and returns True; never joined to a third."""
        before, lone_page[0] = lone_page[0], None
        if (before is None or size is None or not out or out[-1] is not before[0]
                or abs(size[0] - before[1][0]) > PAGE_PAIR_WIDTH_TOLERANCE
                or not _seam_runs_on(before[0]["content"], image["content"], dark_seams)):
            return False
        if size[0] * (size[1] + before[1][1]) > PAGE_PAIR_MAX_PIXELS:
            out[-1:] = pair = _moved_seam(before[0], image)
            lone_page[0] = None if "pair_role" in pair[1] else (pair[1], size)   # no gutter: may still pair with the next
            return True
        # flush() leaves both as they were when the pair can't be joined or is too large to send;
        # the second may then still pair with the next.
        run[:] = [before, (image, size)]
        out.pop()
        flush()
        if out[-1] is image:
            lone_page[0] = (image, size)
        return True

    def end_chunk(next_image):
        """Ends the chunk before `next_image`, at the last quiet slice edge within it if any."""
        for count in range(len(run), 0, -1):
            lower = run[count][0] if count < len(run) else next_image
            if plain_rows(run[count - 1][0], top=False) and plain_rows(lower, top=True):
                flush(count)
                return
        flush(cut_below=True)

    previous_page: list = [None]

    for image in decoded:
        size = _size(image["content"]) if image.get("content") is not None else None
        if size is None or size[1] > MAX_SLICE_HEIGHT or not MIN_SLICE_ASPECT <= size[1] / size[0] <= MAX_SLICE_ASPECT:
            flush()
            was_paired = lone_page[0] is None
            if not join_page_pair(image, size):
                if was_paired and size is not None:
                    image = _cut_from_previous_page(previous_page[0], image, out, dark_seams)
                out.append(image)
                lone_page[0] = (image, size) if size is not None else None
            previous_page[0] = image["content"] if size is not None else None
            continue
        previous_page[0] = None
        if run and size[0] != run[0][1][0]:
            flush()
        while run:
            width = run[0][1][0]
            height = sum(s[1] for _i, s in run) + size[1]
            if height <= target_height and height * width <= MAX_CHUNK_PIXELS:
                break
            end_chunk(image)
        run.append((image, size))
    flush()
    return out
