"""Owns what a series character's reference picture is: how one is cut from a comic page, and which stored bytes count as one."""

import hashlib
import io

from comic import page_import_limits

# It is sent again with every page, and most models charge by size: about 200 tokens at Claude and
# 260 at OpenAI for this one, on which a face or a half-figure is still clear.
MAX_SIDE = 384
# Smaller than this there is nothing to recognise someone by.
MIN_SIDE = 32
MAX_BYTES = 512 * 1024
MIME = "image/jpeg"


def cut(path: str, x: int, y: int, w: int, h: int) -> bytes:
    """The box (in the page's own pixels) of the picture at `path`, as the JPEG that is stored and
    sent. Written out fresh, so nothing else in the page's file (its metadata) comes along.
    ValueError with a plain reason when the box is unusable or the file can't be read. Decodes the
    whole page, so the caller limits how many run at once."""
    from PIL import Image
    if w < MIN_SIDE or h < MIN_SIDE:
        raise ValueError(f"The box is too small; make it at least {MIN_SIDE} pixels a side.")
    try:
        picture, problem = _crop(path, (x, y, x + w, y + h))
        if picture is not None:
            # Shrunk before anything else copies it: a box can be as big as the page.
            if picture.mode in ("1", "P"):  # Pillow can't blend these colours while shrinking
                picture = picture.convert("RGBA")
            picture.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
            picture = _on_paper(picture)
    except Exception:
        raise ValueError("This page's picture could not be read.") from None
    if picture is None:
        raise ValueError(problem)
    picture.info = {}  # Pillow would write a JPEG page's comment into the new file from here.
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return out.getvalue()


def _crop(path: str, box: tuple) -> tuple:
    """(the box of the page, "") or (None, why not). On its own so the decoded page is freed when
    it returns."""
    from PIL import Image
    with Image.open(path) as page:
        # Read from the header. A page that came with a restored library was never held to this.
        if page.width * page.height > page_import_limits.MAX_IMAGE_PIXELS:
            return None, "This page's picture is too large to cut from."
        if box[0] < 0 or box[1] < 0 or box[2] > page.width or box[3] > page.height:
            return None, "The box reaches outside the page."
        return page.crop(box), ""


def _on_paper(im):
    """`im` as RGB, a see-through area showing as paper rather than the black that dropping the
    alpha channel can leave."""
    from PIL import Image
    if im.mode.startswith("I;16"):
        # Pillow's own conversion clips every 16-bit grey above 255 to white.
        im = im.convert("I").point(lambda shade: shade / 256).convert("L")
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
