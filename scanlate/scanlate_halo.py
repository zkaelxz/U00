"""Halo for lettering set over artwork: picks light or dark lettering from the art around it and paints a soft contrasting glow under it, so the smear a cleaned patch leaves is not seen."""
import numpy as np
from PIL import Image, ImageChops, ImageFilter

from scanlate import scanlate_tuning


def over_art(page, box: dict) -> bool:
    """True when `box` holds floating lettering on artwork: the cleaned area is textured (the erase
    left a smear the lettering would show), and it is not a balloon. A balloon the outline finder
    missed (a spiked burst) shows as a box whose corners are paper or other art and whose centre is
    its fill; such lettering sits in its own fill and needs no halo."""
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(page.width, int(box["x"] + box["w"])), min(page.height, int(box["y"] + box["h"]))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return False
    gray = np.asarray(page.crop((x0, y0, x1, y1)).convert("L")).astype(float)
    if float(gray.std()) < scanlate_tuning.HALO_MIN_TEXTURE:
        return False
    if _ring_is_smooth(page, x0, y0, x1, y1):
        return False
    h, w = gray.shape
    ch, cw = max(2, int(h * 0.12)), max(2, int(w * 0.12))
    corners = [gray[:ch, :cw], gray[:ch, -cw:], gray[-ch:, :cw], gray[-ch:, -cw:]]
    middle = gray[int(h * 0.3):int(h * 0.7), int(w * 0.3):int(w * 0.7)]
    if float(middle.std()) >= scanlate_tuning.HALO_FILL_MAX_TEXTURE:
        return True
    apart = sum(abs(float(np.median(c) - np.median(middle))) >= scanlate_tuning.HALO_BALLOON_CONTRAST for c in corners)
    return apart < 2


def _ring_is_smooth(page, x0: int, y0: int, x1: int, y1: int) -> bool:
    """True when the strip just outside the box is smooth too: lettering inside a balloon's own fill
    (a spiked burst the outline finder missed) has smooth fill all round it, and the erase's smear
    inside the box is not art. Art round the box has texture there. A box with no room round it says nothing."""
    reach = scanlate_tuning.HALO_RING_PX
    ox0, oy0 = max(0, x0 - reach), max(0, y0 - reach)
    ox1, oy1 = min(page.width, x1 + reach), min(page.height, y1 + reach)
    gray = np.asarray(page.crop((ox0, oy0, ox1, oy1)).convert("L")).astype(float)
    ring = np.ones(gray.shape, bool)
    ring[y0 - oy0:y1 - oy0, x0 - ox0:x1 - ox0] = False
    if ring.sum() < 4 * reach:
        return False
    return float(gray[ring].std()) < scanlate_tuning.HALO_MIN_TEXTURE


def colours(page, box: dict) -> tuple:
    """(lettering colour, outline and halo colour): light lettering on dark art and the reverse,
    judged from the cleaned area the lettering sits on, not the margin round it, which can be paper
    while the lettering sits on a dark disc."""
    # int(): see _text_fill; Pillow 13.1 refuses numpy integers in crop.
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(page.width, int(box["x"] + box["w"])), min(page.height, int(box["y"] + box["h"]))
    gray = np.asarray(page.crop((x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))).convert("L"))
    if float(np.median(gray)) < scanlate_tuning.HALO_LIGHT_TEXT_BELOW:
        return (236, 236, 236), (14, 14, 20)
    return (18, 18, 24), (250, 250, 250)


def rim_colour(page, inside, x0: int, y0: int):
    """The colour of a dark balloon's rim, or None. `inside` is the balloon's dark inside as
    dark_balloon_inside() traces it, in the area starting at (x0, y0) of `page`. A rim counts only when
    it is clearly coloured (a pink or blue border, not grey, white or black) and the same colour all
    round, so art behind a balloon with no rim of its own is never taken for one."""
    import cv2
    t = scanlate_tuning
    mask = inside.astype(np.uint8)
    wide = cv2.dilate(mask, np.ones((2 * t.RIM_BAND_PX + 1,) * 2, np.uint8))
    band = (wide > 0) & (cv2.dilate(mask, np.ones((3, 3), np.uint8)) == 0)
    height, width = inside.shape
    crop = np.asarray(page.crop((x0, y0, x0 + width, y0 + height)).convert("RGB"))
    if crop.shape[:2] != inside.shape or band.sum() < t.RIM_MIN_PX:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_RGB2HSV)
    bright = band & (hsv[..., 2] >= t.RIM_MIN_VALUE)
    if bright.sum() < t.RIM_BRIGHT_SHARE * band.sum():
        return None
    pixels = crop[bright].astype(float)
    colour = np.median(pixels, axis=0)
    if pixels.std(axis=0).max() > t.RIM_MAX_SPREAD or (colour.max() - colour.min()) < t.RIM_MIN_CHROMA:
        return None
    return tuple(int(c) for c in colour)


def paint(page, text_mask: Image.Image, edge: tuple, size: int, box: dict, glow: tuple | None = None,
          tint: float | None = None) -> None:
    """Pastes a soft glow in the surrounding background colour, leaning slightly to `edge`, behind the lettering whose coverage is `text_mask` ("L"),
    limited to `box` with a feathered edge so it does not tint the art beside a disc the box fits.
    Only the box and the glow's reach are blurred: a long page has many such regions."""
    reach = max(2, size // 5)
    margin = 3 * reach
    x0, y0 = max(0, int(box["x"] - margin)), max(0, int(box["y"] - margin))
    x1, y1 = min(page.width, int(box["x"] + box["w"] + margin)), min(page.height, int(box["y"] + box["h"] + margin))
    if x1 <= x0 or y1 <= y0:
        return
    window = (x0, y0, x1, y1)
    halo = text_mask.crop(window).filter(ImageFilter.MaxFilter(2 * (reach // 2) + 1)).filter(ImageFilter.GaussianBlur(reach))
    halo = ImageChops.add(halo, halo).point(lambda v: int(v * scanlate_tuning.HALO_STRENGTH))
    inside = Image.new("L", halo.size, 0)
    inside.paste(255, (int(box["x"] - x0), int(box["y"] - y0), int(box["x"] + box["w"] - x0), int(box["y"] + box["h"] - y0)))
    inside = inside.filter(ImageFilter.GaussianBlur(reach / 2))
    # The glow takes the colour of the art round it, blurred so the smear the erase left is not carried
    # into it, with only a slight lean toward the contrasting colour: a dark or white glow read as a
    # patch laid over the page.
    background = page.crop(window).filter(ImageFilter.GaussianBlur(max(reach * 3, size // 2)))
    # A glow sampled from the source replaces the fixed colour as the lean, and leans harder: it is
    # the lettering's own look, not a contrast aid. An explicit `tint` (a dark balloon's rim) wins.
    lean, share = (glow, scanlate_tuning.HALO_GLOW_TINT) if glow else (edge, scanlate_tuning.HALO_TINT)
    tinted = Image.blend(background, Image.new("RGB", halo.size, lean), share if tint is None else tint)
    page.paste(tinted, (x0, y0), ImageChops.multiply(halo, inside))
    if sum(edge) < 3 * 128:
        # Light lettering gets a tight dark shadow beneath the soft glow, the way official releases
        # lift it off busy art; dark lettering has the light glow only.
        shift = max(1, size // 14)
        shadow = Image.new("L", text_mask.size, 0)
        shadow.paste(text_mask, (shift, shift))
        shadow = shadow.crop(window).filter(ImageFilter.GaussianBlur(max(1.0, reach / 2)))
        shadow = shadow.point(lambda v: int(v * scanlate_tuning.HALO_SHADOW))
        page.paste(Image.new("RGB", shadow.size, edge), (x0, y0), ImageChops.multiply(shadow, inside))


def sample_glow_of_lettering(page_bgr, box: dict, letters) -> tuple | None:
    """`sample_glow` limited to the lettering `letters` names, and without that limit when it finds
    nothing: a text mask that marks the strokes thinly must not lose a glow the brightness test found."""
    return sample_glow(page_bgr, box, letters) or sample_glow(page_bgr, box)


def dark_edge(page_bgr, box: dict, letters) -> bool:
    """Whether the light lettering that the page mask `letters` marks in `box` has a dark edge of its own: the ring
    just outside its strokes is much darker than the ground beyond. Read from the page before the lettering is
    erased. Lettering with a dark edge reads on dark and pale ground alike, which its English must keep."""
    import cv2
    h, w = page_bgr.shape[:2]
    if np.shape(letters)[:2] != (h, w):
        return False
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    crop = page_bgr[y0:min(h, box["y"] + box["h"]), x0:min(w, box["x"] + box["w"])]
    if crop.shape[0] < 8 or crop.shape[1] < 8:
        return False
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    bright = (crop.min(axis=2) >= scanlate_tuning.HALO_GLOW_INK_MIN) & (hsv[:, :, 1] < scanlate_tuning.HALO_GLOW_INK_MAX_SAT)
    bright &= np.asarray(letters, bool)[y0:y0 + crop.shape[0], x0:x0 + crop.shape[1]]
    ink = bright.astype(np.uint8)
    if int(ink.sum()) < scanlate_tuning.HALO_GLOW_MIN_INK_PX:
        return False
    reach = scanlate_tuning.HALO_GLOW_REACH_PX
    ring = (cv2.dilate(ink, np.ones((2 * reach + 1,) * 2, np.uint8)) > 0) & (ink == 0)
    ground = cv2.dilate(ink, np.ones((6 * reach + 1,) * 2, np.uint8)) == 0
    if min(int(ring.sum()), int(ground.sum())) < scanlate_tuning.HALO_GLOW_MIN_RING_PX:
        return False
    value = hsv[:, :, 2]
    return float(np.median(value[ground])) - float(np.median(value[ring])) >= scanlate_tuning.HALO_EDGE_GAP


def sample_glow(page_bgr, box: dict, letters=None) -> tuple | None:
    """RGB of the coloured glow round the source's light lettering in `box`, or None. Read from the
    page before the lettering is erased: the pixels just outside the light strokes that are clearly
    more saturated than the wider ground, so coloured art with no glow hugging the strokes is not one.
    `letters`, a mask of the page the size of `page_bgr`, limits the light strokes to the lettering it
    marks: on a pale speckled ground every bright pixel is a stroke to the brightness test alone, which
    leaves the glow a small share of the ring it samples."""
    import cv2
    h, w = page_bgr.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    crop = page_bgr[y0:min(h, box["y"] + box["h"]), x0:min(w, box["x"] + box["w"])]
    if crop.shape[0] < 8 or crop.shape[1] < 8:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    bright = (crop.min(axis=2) >= scanlate_tuning.HALO_GLOW_INK_MIN) & (hsv[:, :, 1] < scanlate_tuning.HALO_GLOW_INK_MAX_SAT)
    if letters is not None:
        bright &= np.asarray(letters, bool)[y0:y0 + crop.shape[0], x0:x0 + crop.shape[1]]
    ink = bright.astype(np.uint8)
    if int(ink.sum()) < scanlate_tuning.HALO_GLOW_MIN_INK_PX:
        return None
    reach = scanlate_tuning.HALO_GLOW_REACH_PX
    near = cv2.dilate(ink, np.ones((2 * reach + 1, 2 * reach + 1), np.uint8))
    far = cv2.dilate(ink, np.ones((6 * reach + 1, 6 * reach + 1), np.uint8))
    ring = (near > 0) & (ink == 0)
    ground = far == 0
    sat = hsv[:, :, 1]
    coloured = ring & (sat >= scanlate_tuning.HALO_GLOW_MIN_SAT)
    if int(coloured.sum()) < scanlate_tuning.HALO_GLOW_MIN_RING_PX or int(coloured.sum()) < 0.3 * int(ring.sum()):
        return None
    if int(ground.sum()) >= scanlate_tuning.HALO_GLOW_MIN_RING_PX:
        if float(np.median(sat[ground])) > float(np.median(sat[coloured])) - scanlate_tuning.HALO_GLOW_SAT_GAP:
            return None
    b, g, r = (float(np.median(crop[:, :, c][coloured])) for c in range(3))
    return (int(r), int(g), int(b))
