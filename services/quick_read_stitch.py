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


def stitch(decoded: list, max_bytes: int, target_height: int = TARGET_CHUNK_HEIGHT) -> list:
    """`decoded` with each run of consecutive same-width slices replaced by one chunk. A chunk keeps
    the first slice's key and url and lists the other slices' keys in `merged_keys`, so the phone
    shows it where the first slice stood. Cuts fall only on slice edges, at the last quiet one when
    the chunk is full; a chunk cut at an edge with drawing across it says so in `cut_edges`
    ("top", "bottom"), so what the cut halves is left as drawn rather than half erased. A picture
    with no bytes, a tall one or one shaped like a whole page, a different width, or a run that
    cannot be joined stays as it was."""
    out, run = [], []
    cut_above = [False]
    plain = {}

    def plain_rows(image, top):
        # Each edge of a slice is looked at once, however many times a full chunk is re-cut.
        if (id(image), top) not in plain:
            plain[id(image), top] = _plain_rows(image["content"], top)
        return plain[id(image), top]

    def unjoined(group, cut_edges):
        """The slices of `group` as they are, the first and last carrying the chunk's cut edges."""
        slices = [image for image, _s in group]
        if "top" in cut_edges:
            slices[0] = dict(slices[0], cut_edges=tuple(slices[0].get("cut_edges", ())) + ("top",))
        if "bottom" in cut_edges:
            slices[-1] = dict(slices[-1], cut_edges=tuple(slices[-1].get("cut_edges", ())) + ("bottom",))
        out.extend(slices)

    def flush(count=None, cut_below=False):
        group = run[:count]
        del run[:count]
        cut_edges = (("top",) if cut_above[0] else ()) + (("bottom",) if cut_below else ())
        cut_above[0] = cut_below
        if len(group) < 2:
            unjoined(group, cut_edges)
            return
        try:
            content = _join([(image["content"], size) for image, size in group])
        except Exception:
            unjoined(group, cut_edges)
            return
        if len(content) > max_bytes:
            unjoined(group, cut_edges)
            return
        first = group[0][0]
        out.append({"key": first["key"], "url": first["url"], "content_type": "image/png",
                    "content": content, "merged_keys": [image["key"] for image, _s in group[1:]],
                    "run_claim": [d for image, _s in group for d in image.get("run_claim") or ()],
                    **({"cut_edges": cut_edges} if cut_edges else {})})

    def end_chunk(next_image):
        """Ends the chunk before `next_image`, at the last quiet slice edge within it if any."""
        for count in range(len(run), 0, -1):
            lower = run[count][0] if count < len(run) else next_image
            if plain_rows(run[count - 1][0], top=False) and plain_rows(lower, top=True):
                flush(count)
                return
        flush(cut_below=True)

    for image in decoded:
        size = _size(image["content"]) if image.get("content") is not None else None
        if size is None or size[1] > MAX_SLICE_HEIGHT or not MIN_SLICE_ASPECT <= size[1] / size[0] <= MAX_SLICE_ASPECT:
            flush()
            out.append(image)
            continue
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
