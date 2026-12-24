"""Owns what a series character's reference picture is: how one is cut from a comic page, and which stored bytes count as one."""

import hashlib
import io

# Gemini bills a picture as one 258-token tile only while both sides fit 384 pixels, and Claude
# counts about 196 tokens at this size. It is sent again with every page, and a face or a
# half-figure is still clear.
MAX_SIDE = 384
# Smaller than this there is nothing to recognise someone by.
MIN_SIDE = 32
MAX_BYTES = 512 * 1024
MIME = "image/jpeg"


def cut(path: str, x: int, y: int, w: int, h: int) -> bytes:
    """The box (in the page's own pixels) of the picture at `path`, as the JPEG that is stored and
    sent. Written out fresh, so nothing else in the page's file (its metadata) comes along.
    ValueError with a plain reason when the box is unusable or the file can't be read."""
    from PIL import Image
    if w < MIN_SIDE or h < MIN_SIDE:
        raise ValueError(f"The box is too small; make it at least {MIN_SIDE} pixels a side.")
    try:
        with Image.open(path) as page:
            inside = x >= 0 and y >= 0 and x + w <= page.width and y + h <= page.height
            picture = _on_paper(page.crop((x, y, x + w, y + h))) if inside else None
    except Exception:
        raise ValueError("This page's picture could not be read.") from None
    if picture is None:
        raise ValueError("The box reaches outside the page.")
    picture.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return out.getvalue()


def _on_paper(im):
    """`im` as RGB, a see-through area showing as paper rather than the black that dropping the
    alpha channel can leave."""
    from PIL import Image
    if "A" not in im.getbands() and "transparency" not in im.info:
        return im.convert("RGB")
    im = im.convert("RGBA")
    paper = Image.new("RGB", im.size, "white")
    paper.paste(im, mask=im.getchannel("A"))
    return paper


def version_of(image: bytes) -> str:
    return hashlib.sha256(image).hexdigest()[:16]


def is_usable(image) -> bool:
    """Whether stored bytes are a picture `cut` could have made. A library or a title can come
    from a backup file, which is not trusted: these bytes are served to browsers and sent to
    engines, so anything else is treated as no picture."""
    from PIL import Image
    if not isinstance(image, bytes) or len(image) > MAX_BYTES:
        return False
    try:
        # The header only; nothing is decoded.
        with Image.open(io.BytesIO(image), formats=("JPEG",)) as im:
            return 0 < im.width <= MAX_SIDE and 0 < im.height <= MAX_SIDE
    except Exception:
        return False
