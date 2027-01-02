"""
scanlate_render.py -- the page render pass for the comic typeset.

Erases the original lettering of every region with translated text, then letters
it again: balloons through scanlate_text_layout, captions through scanlate_art_text,
sound effects and art signs as glosses beside them. Faces live in scanlate_fonts and
colours in scanlate_ink.
"""

import math
import os
import time
from functools import partial
from typing import Any, NamedTuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from lib.atomic_write import replace_file

from scanlate import scanlate_art_text
from scanlate import scanlate_censor
from scanlate import scanlate_checks
from scanlate import scanlate_halo
from scanlate import scanlate_hand_erase
from scanlate import scanlate_mopup
from scanlate import scanlate_outlined
from scanlate import scanlate_regions
from scanlate import scanlate_room
from scanlate import scanlate_sfx
from scanlate import scanlate_text_mask
from scanlate import scanlate_effects
from scanlate import scanlate_flat_tone
from scanlate import scanlate_tilt
from scanlate import scanlate_tuning
from scanlate.scanlate_balloons import balloon_outside_mask, bubble_erase_mask, bubble_shape_mask, dark_balloon_inside, one_tone, paper_balloon_in, with_kind_rule
from scanlate.scanlate_page_decode import decode_page, page_gray
from scanlate.scanlate_fonts import _CJK_PUNCTUATION, _PLAIN, TypesetStyle, _find_font, _note_missing_cjk_font
from scanlate.scanlate_ink import _fade_lettering, _sampled_inks, _text_fill, chosen_color, sampled_edge_colour
from scanlate.scanlate_inpaint import (
    InpaintModelUnavailable, inpaint_region, widen_to_dark_strip, is_art_mistaken_for_sign, sign_text_line,
    _lettering_mask,
)
from scanlate.scanlate_lama import lama_ml_weights_cached
from scanlate.scanlate_regions import (
    _FOUND_BALLOON_RULES, SHAPE_FITTED_KINDS, kana_effect_letters, region_excluded_from_auto,
)
from scanlate.scanlate_text_layout import (
    _dark_under, _layout_in_mask, _symmetrised,
    render_text_in_box,
)
from scanlate.scanlate_watermark import erase_stamp, is_site_mark_region


# Shown when a page is cleaned without the LaMa-manga weights. "auto" then
# picks OpenCV without raising, so nothing else would tell the person why
# faint ghosts of the original lettering show under the English.
LAMA_MISSING_NOTE = ("The LaMa-manga cleanup model is not installed, so the original text was "
                     "erased with plain OpenCV and may show through. To install it, open Diagnostics, then "
                     "Models, and press Download next to LaMa-manga (at the PC; about 200 MB), "
                     "then redo the page.")


def size_steps(width: int) -> tuple:
    """(big, normal, small, last): the sizes English is lettered at on a page this wide. A text
    takes the step its source lettering is nearest to and falls to the next step down only when
    it does not fit, so neighbouring bubbles read in one of a few sizes, not in every size."""
    t = scanlate_tuning
    normal = max(t.TYPESET_COMFORT_PX, round(t.TYPESET_STEP_PER_PAGE_WIDTH * width))
    small = round(normal * t.TYPESET_STEP_SMALL)
    return (round(normal * t.TYPESET_STEP_BIG), normal, small,
            max(t.TYPESET_MIN_READABLE_PX, round(small * t.TYPESET_STEP_LAST)))


def start_steps(steps: tuple, starts: list) -> list:
    """The step each start size (from the source lettering) takes, judged against the page's median start."""
    big, normal, small, _ = steps
    t = scanlate_tuning
    ordered = sorted(starts)
    reference = ordered[len(ordered) // 2] if len(ordered) >= 3 else normal
    # A start at the normal step already reads at it: a page of big balloons must not pull such a caption down.
    return [small if s < t.TYPESET_STEP_SMALL_BELOW * reference and s < normal
            else big if s > t.TYPESET_STEP_BIG_ABOVE * reference else normal for s in starts]


def _near(a: dict, b: dict) -> bool:
    dx = max(0, max(a["x"], b["x"]) - min(a["x"] + a["w"], b["x"] + b["w"]))
    dy = max(0, max(a["y"], b["y"]) - min(a["y"] + a["h"], b["y"] + b["h"]))
    short = min(min(a["w"], a["h"]), min(b["w"], b["h"]))
    return math.hypot(dx, dy) <= scanlate_tuning.TYPESET_STEP_JOINED_GAP * short


def settle_sizes(steps: tuple, wanted: list, fitted: list, boxes: list) -> tuple:
    """(sizes, free): each text at its step if it fitted there, else at the next step down, and
    below the last step at the size that fitted (counted in `free`). A text that touches a smaller
    one comes down a step towards it, so a pair does not read as two voices."""
    ladder = sorted(steps, reverse=True)
    sizes, free = [], 0
    for want, fit in zip(wanted, fitted):
        if fit >= want:
            sizes.append(want)
            continue
        below = [s for s in ladder if s <= fit and s <= want]
        if below:
            sizes.append(below[0])
        else:
            sizes.append(fit)
            free += 1
    return _shared_with_neighbours(ladder, sizes, boxes), free


def _shared_with_neighbours(ladder: list, sizes: list, boxes: list) -> list:
    """A text beside a smaller one comes down one step towards it, never below the last step and
    judged on the sizes before any sharing: otherwise one cramped balloon (a short sound word)
    drags a whole run of roomy balloons down to its size."""
    shared = list(sizes)
    for i, a in enumerate(boxes):
        for j in range(i + 1, len(boxes)):
            if sizes[i] == sizes[j] or not _near(a, boxes[j]):
                continue
            big, small = (i, j) if sizes[i] > sizes[j] else (j, i)
            lower = [s for s in ladder if s < sizes[big]]
            if lower and lower[0] >= ladder[-1]:
                shared[big] = min(shared[big], max(lower[0], sizes[small]))
    return shared


def _stepped_sizes(steps: tuple, stepped: list, regions: list, starts: list, fitted: list, notes) -> list:
    """The size each region is lettered at: the fitted size for the ones outside the steps (sound effects and
    sizes typed by hand)."""
    sizes = list(fitted)
    settled, free = settle_sizes(steps, [starts[i] for i in stepped], [fitted[i] for i in stepped],
                                 [regions[i] for i in stepped])
    for i, size in zip(stepped, settled):
        sizes[i] = size
    if notes is not None and free:
        notes.append(("info", f"{free} text(s) are smaller than the smallest size step because they did not fit."))
    _note_tiny_text(notes, regions, sizes)
    return sizes


def _tilts_and_lines(page, regions: list):
    """Per region its text angle, and for a sign whose lettering is one line on a pale band the
    (strip, angle, size) of that line, which also gives the angle: the skew detector is thrown off by
    the busy art round such a band."""
    # A box's own tilt, even 0, wins over every estimate: it is the hand correction of a wrong one.
    lines = [sign_text_line(page, b) if b.get("kind") == "sign" and b.get("tilt") is None else None for b in regions]
    # A few columns of vertical lettering can score best at a slant; the English that replaces
    # them reads across, so it is set level.
    angles = [float(b["tilt"]) if b.get("tilt") is not None else line[1] if line
              else 0.0 if b.get("orientation") == "vertical"
              else scanlate_tilt.estimate_text_angle(page, b)
              for line, b in zip(lines, regions)]
    return angles, lines


def sign_fitted_size(page, box: dict, text: str, custom_fonts: dict | None = None) -> int | None:
    """The font size `text` would be set at along the one-line band behind a sign, or None when
    the sign has no such band (one below the smallest size when it fits at none). It lays the text out the way _letter_balloons does, so a text
    too long for its band is seen before it is typeset."""
    line = sign_text_line(page, box)
    if line is None:
        return None
    corridor, angle, glyph = line
    # A sentence read as a sign is set in capitals and the balloon face, which are wider than what is stored.
    box = _in_balloon_capitals([{**box, "translated_text": text}])[0]
    text = box["translated_text"]
    level = Image.fromarray(corridor.astype(np.uint8) * 255).rotate(angle, resample=Image.Resampling.NEAREST, expand=True)
    width, height = level.size
    font = _find_font(None, category=box.get("font_category") or "regular", custom_fonts=custom_fonts)
    laid_out = _layout_in_mask(ImageDraw.Draw(Image.new("RGB", (width, height))), text.translate(_CJK_PUNCTUATION),
                               np.asarray(level) > 127, glyph,
                               lambda size: ImageFont.truetype(font, size) if font else ImageFont.load_default(size),
                               balance=False)
    # No layout in the band at any size: the typesetter then falls back to the whole box, so the
    # text is as good as unreadable there.
    return laid_out[0].size if laid_out else scanlate_tuning.TYPESET_SMALLEST_PX - 1


# A page is measured only when a balloon's box is this small per character: roomier ones hold their text, and
# lettering the page in memory costs more than the check is worth for them.
_CRAMPED_PX_PER_CHAR = 260


# Korean and Chinese webtoons letter balloons in capitals; manga-style Japanese keeps mixed case.
_CAPS_LANGUAGES = ("ko", "zh")
_CAPS_KINDS = (*SHAPE_FITTED_KINDS, "narration")


def balloon_text(b: dict, all_caps: bool = False) -> str:
    """The English a balloon is set (and measured) in: capitals for Korean and Chinese sources, and for every
    source when the chosen face is an all-capitals comic face."""
    text = b.get("translated_text") or ""
    return text.upper() if all_caps or b.get("language") in _CAPS_LANGUAGES else text


def sets_in_capitals(b: dict) -> bool:
    """True when `_in_balloon_capitals` would set this balloon's English in capitals."""
    return b.get("language") in _CAPS_LANGUAGES and (b.get("kind") or "bubble") in _CAPS_KINDS


def _in_balloon_capitals(regions: list, all_caps: bool = False) -> list:
    """Copies, so the stored text keeps the case the person sees in Review."""
    # A sentence read as a sign (wordy_sfx) is speech or narration the detector took for lettering on the art.
    return [{**b, "translated_text": balloon_text(b, all_caps), **_speech_face(b)}
            if (b.get("kind") or "bubble") in _CAPS_KINDS or b.get("kind_rule") == "wordy_sfx" else b
            for b in regions]


def _speech_face(b: dict) -> dict:
    """The letter style of a sentence read as a sign: the handwriting face the detector guessed would
    put one page's speech in a second font beside the balloons."""
    return {"font_category": "bold"} if b.get("kind_rule") == "wordy_sfx" and b.get("font_category") == "handwritten" else {}


def balloons_that_overflow(image_path: str, bubbles: list, custom_fonts: dict | None = None,
                           rect_layout: bool = False) -> set:
    """The places in `bubbles` of the speech whose English would run out of its balloon, or fit it only under the
    smallest size, set in full. It is lettered in memory the way process_page does it, so a line that narrower
    letters or the blank paper round it make room for is not named."""
    if not any((b.get("kind") or "bubble") in SHAPE_FITTED_KINDS
               and b["w"] * b["h"] < _CRAMPED_PX_PER_CHAR * len(b.get("translated_text") or "") for b in bubbles):
        return set()
    page = decode_page(image_path)
    found = _read_lettering(image_path, page, [{**b, "id": i} for i, b in enumerate(bubbles)], False, None)
    # The erase is the slow part, so a flat box stands in for it: paper with the original's letters still on it is
    # no blank paper to letter on. What it can't show is a drawing inside a balloon, which the English keeps off.
    page = page.copy()
    for b in found.balloons:
        if (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS:
            box = page[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]]
            if box.size:
                box[:] = np.median(box.reshape(-1, 3), axis=0)
    lettered: list = []
    drawn = Image.fromarray(np.ascontiguousarray(page[:, :, ::-1]))
    _letter_page(drawn, image_path, found, None, custom_fonts, rect_layout, _PLAIN, plan_only=True, lettered=lettered)
    level, spilled, _ = _lettering_problems(lettered, page, drawn)
    # Text without a balloon of its own has no outline to cross, and the flat box makes its shape a guess.
    over = [level[i] for i in spilled if level[i]["region"].get("kind_rule") in _FOUND_BALLOON_RULES]
    over += [item for item in lettered if _overflows(item["box"], item["report"])]
    return {item["region"]["id"] for item in over if (item["region"].get("kind") or "bubble") in SHAPE_FITTED_KINDS}


def _overflows(box: dict, report: dict) -> bool:
    if report.get("size", scanlate_tuning.TYPESET_SMALLEST_PX) < scanlate_tuning.TYPESET_SMALLEST_PX:
        return True
    # Turned lettering is reported level, so its lines are not where they are drawn.
    return abs(float(report.get("angle") or 0.0)) < 0.5 and _runs_out(box, report.get("lines") or [])


def _runs_out(box: dict, lines) -> bool:
    return any(max(box["x"] - n["x"], n["x"] + n["w"] - box["x"] - box["w"], box["y"] - n["y"],
                   n["y"] + n["h"] - box["y"] - box["h"]) > scanlate_tuning.TYPESET_OVERFLOW_PX for n in lines)


def _caption_styles(page, captions: list) -> list:
    """Each caption's sampled style, with its hand-set colour over the sampled fill; without
    one, the fill is set after the erase from the cleaned ground."""
    styles = [_with_source_glow(scanlate_art_text.caption_style(page, b), scanlate_halo.sample_glow(page, b))
              for b in captions]
    return [dict(s, fill=chosen_color(b)) if chosen_color(b) else s for b, s in zip(captions, styles)]


def _with_source_glow(style: dict, glow) -> dict:
    """White lettering with a coloured glow round it (a sound word on a light sky) keeps both: the glow is
    what made it readable there, and black English with no glow is not the same word."""
    return dict(style, fill=(255, 255, 255), glow=glow, kept=True) if glow else style


def _readable_caption_style(pil_img, caption: dict, style: dict, room: dict) -> dict:
    """`style` with a white or black fill picked from the cleaned ground, unless the caption has
    a hand-set colour. The sampled colour of title lettering is often the art's own (pink kana on
    a red curtain), and English drawn in it read as a faint ghost."""
    if chosen_color(caption) or style.get("kept"):
        return style
    return dict(style, fill=scanlate_halo.colours(pil_img, room)[0], glow=None)


def _letter_rooms(page, regions: list) -> list:
    """Each region's box cut between its rules; a balloon's own shape bounds its text, and the
    coloured rings of a glow bubble would read as rules and cut it to a strip."""
    return [scanlate_art_text.between_rules(page, b)
            if (b.get("kind") or "bubble") not in SHAPE_FITTED_KINDS else b for b in regions]


def _in_rooms(regions: list, rooms: list) -> list:
    """`regions` with each one's box replaced by its room. The rooms are read before the erase:
    a credit line sits between two red rules and its English belongs there, not across a rule."""
    return [{**b, **room} for b, room in zip(regions, rooms)]


def _strips_in_rooms(lines: list, regions: list, rooms: list) -> list:
    """`lines` (see _tilts_and_lines) with each strip cut to its region's room. A strip has the size of
    the box it was read in, less any part of that box off the page, and the English is laid out in the
    room: a strip of another size stopped the whole page from rendering. None when the room holds none
    of the strip."""
    out = []
    for line, box, room in zip(lines, regions, rooms):
        if line is not None:
            strip, angle, size = line
            x, y = max(0, box["x"]), max(0, box["y"])
            fitted = np.zeros((room["h"], room["w"]), bool)
            x0, y0 = max(x, room["x"]), max(y, room["y"])
            x1 = min(x + strip.shape[1], room["x"] + room["w"])
            y1 = min(y + strip.shape[0], room["y"] + room["h"])
            if x1 > x0 and y1 > y0:
                fitted[y0 - room["y"]:y1 - room["y"], x0 - room["x"]:x1 - room["x"]] = strip[y0 - y:y1 - y, x0 - x:x1 - x]
            line = (fitted, angle, size) if fitted.any() else None
        out.append(line)
    return out


class _Lettering(NamedTuple):
    """One page read for typesetting, before anything on it is erased."""
    gray: Any
    censored: scanlate_censor.Protected
    captions: list
    caption_styles: list
    caption_rooms: list
    balloons: list
    rooms: list
    art_signs: list
    inks: list
    fades: list
    glows: list
    angles: list
    lines: list
    text_mask: Any
    standing: list  # the regions beside the balloons: captions, and what stays as drawn


def _placed_text(bubbles: list) -> tuple:
    """(the regions with a translation to letter, the ones left blank)."""
    in_auto_pass = [b for b in bubbles if not b.get("skip") and not region_excluded_from_auto(b)]
    return ([b for b in in_auto_pass if (b.get("translated_text") or "").strip()],
            [b for b in in_auto_pass if not (b.get("translated_text") or "").strip()])


_LINE_MARKS = "ー—―-~〜…・."  # what the reader makes of a drawn line


def _is_a_line_of_the_drawing(b: dict, text_mask) -> bool:
    """Whether `b` is only a guessed balloon where the reader found a dash and `text_mask` no lettering: a finger
    or a sleeve, which a white block with "..." on it covered."""
    text = (b.get("source_text") or "").strip()
    return scanlate_room.is_guessed_outline(b) and not b.get("locked") and text != "" and not text.strip(_LINE_MARKS) \
        and not scanlate_text_mask.holds_lettering(text_mask, b)


def _sized_from_the_mask(b: dict, gray, text_mask) -> dict:
    """`b` with the English start size taken from the text mask when the page's dark ink measured its Korean
    lettering far smaller: coloured and pale lettering is mostly missed by that threshold."""
    if b.get("language") != "ko" or gray is None or b.get("size_by_hand") or (b.get("kind") or "bubble") not in SHAPE_FITTED_KINDS:
        return b
    ink = scanlate_regions.lettering_size(gray, b, b.get("orientation"))
    in_mask = scanlate_regions.lettering_size_in_mask(text_mask, b, b.get("orientation"))
    if not in_mask or (ink and ink >= scanlate_tuning.INK_MEASURE_MIN_OF_MASK * in_mask):
        return b
    from scanlate.scanlate import suggest_font_size
    return dict(b, font_size=max(b.get("font_size", 0), suggest_font_size(gray, b, measured=in_mask)))


def _read_lettering(image_path: str, page, bubbles: list, match_color: bool, erase_marks: list | None,
                    text_mask=None, all_caps: bool = False) -> _Lettering:
    censored = scanlate_censor.Protected(page, bubbles, erase_marks)
    to_render = [with_kind_rule(b) for b in _placed_text(bubbles)[0] if not censored.covers(b)]
    if text_mask is not None:
        to_render = [b.get("kind") == "caption" and scanlate_art_text.headline_on_bar(page, b, text_mask) or b
                     for b in to_render if not _is_a_line_of_the_drawing(b, text_mask)]
    # Shape masks follow the original lettering, so they are taken before
    # any bubble is erased.
    gray = (page_gray(image_path, page) if any(
        (b.get("kind") or "bubble") in (*SHAPE_FITTED_KINDS, "sign") for b in to_render) else None)
    if text_mask is not None:
        to_render = [b if (b.get("kind") or "bubble") not in SHAPE_FITTED_KINDS else
                     scanlate_text_mask.at_its_letters(page, text_mask, b, bubble_erase_mask(image_path, b, image=gray))
                     for b in to_render]
    # Lettering on the artwork is painted out and re-lettered in its own
    # style (scanlate_art_text); bubbles keep the balloon path below.
    captions = [b for b in to_render if b.get("kind") == "caption"]
    balloons, art_signs = _split_art_signs(
        page, _in_balloon_capitals([b for b in to_render if b.get("kind") != "caption"], all_caps), text_mask)
    if text_mask is not None:
        # Read before the erase: a sign whose light lettering has a dark edge is erased by the mask and keeps an edge.
        balloons = [dict(b, dark_edge=True) if b.get("kind") == "sign" and scanlate_halo.dark_edge(page, b, text_mask) else b
                    for b in balloons]
        balloons = [dict(b, own_rim=True) if scanlate_outlined.may_have_rim(b)
                    and scanlate_outlined.outlined_letters(page, b, text_mask) is not None else b for b in balloons]
    if text_mask is not None:
        balloons = [_sized_from_the_mask(b, gray, text_mask) for b in balloons]
    # The ink is read before the erase removes it.
    inks, fades = _sampled_inks(page, balloons, match_color)
    balloons = _with_original_edges(page, balloons, match_color)
    angles, lines = _tilts_and_lines(page, balloons)
    lettered = [[b[k] for k in "xywh"] for b in balloons]
    return _Lettering(
        gray, censored, captions, _caption_styles(page, captions),
        [censored.clear_box(scanlate_art_text.clear_of_decoration(page, b)) for b in captions],
        balloons, _letter_rooms(page, balloons), art_signs, inks, fades,
        [scanlate_halo.sample_glow(page, b) for b in balloons], angles, lines, text_mask,
        [b for b in bubbles if [b[k] for k in "xywh"] not in lettered])


def _letter_page(pil_img, image_path: str, found: _Lettering, font_path, custom_fonts, rect_layout: bool,
                 look: TypesetStyle, notes: list | None = None, placed: list | None = None,
                 plan_only: bool = False, lettered: list | None = None) -> None:
    _render_captions(pil_img, found.captions, found.caption_styles, found.caption_rooms, font_path, placed,
                     [*found.balloons, *found.standing])
    _note_missing_cjk_font(notes, found.balloons)
    _letter_balloons(pil_img, image_path, _in_rooms(found.balloons, found.rooms), found.gray,
                     font_path, custom_fonts, found.inks, rect_layout, look, found.angles, found.fades, found.lines,
                     notes=notes, glows=found.glows, censored=found.censored, placed=placed, plan_only=plan_only,
                     text_mask=found.text_mask, line_boxes=found.balloons, lettered=lettered,
                     standing=found.standing)


def layout_preview(image_path: str, bubbles: list, custom_fonts: dict | None = None, match_color: bool = False,
                   rect_layout: bool = False, look: TypesetStyle = _PLAIN, erase_marks: list | None = None) -> dict:
    """Where process_page would set each region's text: {width, height, regions: [{id, size, angle, lines}]}, each
    line to be turned clockwise by `angle` degrees about its own middle. The page is lettered
    in memory over the original art: nothing is erased, which is the slow part, and nothing is written."""
    page = decode_page(image_path)
    # Without the Hi-SAM lettering mask: a preview runs in a request, which waits for no GPU slot, so loading the
    # model here could crowd out a running job. A few lines can therefore sit elsewhere on the finished page.
    found = _read_lettering(image_path, page, bubbles, match_color, erase_marks, all_caps=look.font == "wild_words")
    placed: list = []
    _letter_page(Image.fromarray(np.ascontiguousarray(page[:, :, ::-1])), image_path, found, look.font_file(),
                 custom_fonts, rect_layout, look, placed=placed, plan_only=True)
    return {"width": page.shape[1], "height": page.shape[0], "regions": placed}


def process_page(image_path: str, bubbles: list, out_path: str, font_path: str | None = None,
                  custom_fonts: dict | None = None, notes: list | None = None,
                  match_color: bool = False, rect_layout: bool = False,
                  look: TypesetStyle = _PLAIN, png_compress_level: int = 6, gloss_art: bool = True,
                  erase_marks: list | None = None):
    """
    Full render pass: inpaint every bubble that has real translated text,
    then draw that text into the cleaned box. `bubbles` is a list of dicts
    with x,y,w,h,translated_text,font_size,skip (matches the DB rows
    from db.load_bubbles()).

    A bubble with blank translated text is treated the same as a skipped
    one -- the original is left untouched. Erasing the source text and
    putting nothing back is strictly worse than leaving it alone: it used
    to happen because the "inpaint" and "draw text" passes checked
    different conditions (inpaint ran for every non-skipped bubble; only
    the draw pass checked for actual text), so a bubble that was detected
    but never got real OCR/translation -- e.g. a wrongly-sized box, or a
    failed auto-translate -- rendered as a blank white rectangle with the
    original text silently erased underneath it and nothing to show for it.

    Returns (out_path, skipped) -- skipped lists bubbles that had no
    translated text, so the caller can warn about them rather than the
    person only discovering a blank spot after the fact.

    A region classified as SFX is left alone unless its include_sfx
    override is set -- see region_excluded_from_auto().
    Speech/thought bubbles get their text fitted to the bubble's real
    shape (bubble_shape_mask()), not just its rectangle.

    The page is decoded once: every bubble is erased on that one array, the
    text drawn on it, and the PNG encoded once, to a unique temp file next to
    out_path (removed even on failure) that then replaces out_path
    atomically, so two renders of the same page can't collide. With a
    `notes` list, an ML inpaint that fell back to OpenCV is recorded there
    (once) and the render goes on with the OpenCV result instead of raising.
    `rect_layout` sets balloon text in the largest rectangle inside the balloon (see
    _roomiest_rectangle) instead of following its outline. `match_color` letters a balloon in the colour of its original lettering when that was
    a real colour (see sampled_ink_color); black and white lettering stays automatic.
    `look` (TypesetStyle) sets the lettering's alignment, minimum size and outline. `gloss_art=False`
    leaves art taken for a sign as drawn. `erase_marks`: strokes brushed over the page in the editor.
    """
    import tempfile

    font_path = font_path or look.font_file()

    skipped_blank = _placed_text(bubbles)[1]
    out_dir = os.path.dirname(os.path.abspath(out_path))
    fd, result_path = tempfile.mkstemp(prefix=".typeset_", suffix=".out.png", dir=out_dir)
    os.close(fd)
    try:
        page = decode_page(image_path)
        untouched = scanlate_hand_erase.copy_for_restore(page, erase_marks)
        masked = _timed_page_mask(page, notes)
        found = _read_lettering(image_path, page, bubbles, match_color, erase_marks, masked[0],
                                 all_caps=look.font == "wild_words")
        captions = found.captions
        _erase_site_stamps(page, bubbles)
        if notes is not None and found.balloons and not lama_ml_weights_cached():
            notes.append(("error", "inpaint_unavailable", LAMA_MISSING_NOTE))
        _erase_lettering_of(image_path, found.balloons, page, found.gray, notes, look.erase_grow, masked)

        _erase_captions(page, captions, masked[0], notes)
        _apply_brush_strokes(page, erase_marks, untouched, notes)
        found.censored.put_back(page)
        pil_img = Image.fromarray(np.ascontiguousarray(page[:, :, ::-1]))
        lettered: list = []
        _letter_page(pil_img, image_path, found, font_path, custom_fonts, rect_layout, look, notes, lettered=lettered)
        # Lettering set beyond its box is no spot for a gloss either.
        taken = (*(item["box"] for item in lettered), *found.censored.boxes)
        _draw_glosses(pil_img, page, bubbles, found.art_signs if gloss_art else [], font_path, taken)
        found.censored.put_back_image(pil_img)
        _note_lettering_problems(notes, lettered, bubbles, page, pil_img)
        pil_img.save(result_path, "PNG", compress_level=png_compress_level)
        replace_file(result_path, out_path)
    finally:
        if os.path.exists(result_path):
            os.remove(result_path)
    return out_path, skipped_blank


def _apply_brush_strokes(page, erase_marks, untouched, notes) -> None:
    if erase_marks and not scanlate_hand_erase.apply_strokes(page, erase_marks, untouched):
        _note_inpaint_fallback(notes, "The brushed areas were painted out with plain OpenCV, which leaves faint ghosts.")


def _note_inpaint_fallback(notes, message: str) -> None:
    """One warning per render that some cleanup was painted with OpenCV instead of the model."""
    if notes is not None and not any(n[1] == "inpaint_fallback" for n in notes if len(n) > 1):
        notes.append(("warning", "inpaint_fallback", message))


def _render_captions(pil_img, captions, caption_styles, caption_rooms, font_path, placed: list | None = None,
                     others: list | tuple = ()):
    gray, used = None, []
    for b, style, room in zip(captions, caption_styles, caption_rooms):
        style, report = _readable_caption_style(pil_img, b, style, room), _placing(placed, b)
        if gray is None:
            gray = np.asarray(pil_img.convert("L"))
        text = _without_stage_marks(b["translated_text"])
        room = _roomier_caption(pil_img, gray, room, text, style, font_path, [*others, *used])
        used.append(room)
        scanlate_art_text.draw_caption(pil_img, room, text, style, font_path=font_path, report=report)


def _without_stage_marks(text: str) -> str:
    """`text` without the asterisks the translator puts round a sound word ("*hesitates*"): drawn on the art
    they read as quotation marks."""
    inner = text.strip()
    if len(inner) > 2 and inner[0] == inner[-1] == "*" and "*" not in inner[1:-1]:
        return inner[1:-1].strip() or text
    return text


def _caption_size(pil_img, room: dict, text: str, style: dict, font_path) -> int:
    """The size `text` would be lettered at in `room`, tried on a copy of the room's surroundings only."""
    pad = scanlate_tuning.CAPTION_TRIAL_PAD_PX
    x0, y0 = max(0, room["x"] - pad), max(0, room["y"] - pad)
    scratch = pil_img.crop((x0, y0, room["x"] + room["w"] + pad, room["y"] + room["h"] + pad))
    report: dict = {}
    scanlate_art_text.draw_caption(scratch, {**room, "x": room["x"] - x0, "y": room["y"] - y0}, text, style,
                                   font_path=font_path, report=report)
    return report.get("size", 0)


def _roomier_caption(pil_img, gray, room: dict, text: str, style: dict, font_path, others) -> dict:
    """`room`, or the blank ground round it when the caption would come out smaller than
    scanlate_tuning.CAPTION_READABLE_PX there and the wider room sets it clearly larger: a small sound word's
    box is tight round its letters. The growth stops short of drawings and of other texts' boxes."""
    wanted = scanlate_tuning.CAPTION_READABLE_PX
    size = _caption_size(pil_img, room, text, style, font_path)
    if size >= wanted:
        return room
    apart = [o for o in others if not _mostly_inside(o, room)]
    best = (size, room)
    for wider, _mask in scanlate_room.on_blank_paper(gray, room, np.ones((room["h"], room["w"]), bool), apart):
        got = _caption_size(pil_img, wider, text, style, font_path)
        if got >= scanlate_tuning.CAPTION_ROOM_MIN_GAIN * best[0] and got > best[0]:
            best = (got, wider)
    return best[1]


def _mostly_inside(box: dict, room: dict) -> bool:
    """Whether most of `box` lies in `room`: the caption's own box, which must not stop its room from growing."""
    w = min(box["x"] + box["w"], room["x"] + room["w"]) - max(box["x"], room["x"])
    h = min(box["y"] + box["h"], room["y"] + room["h"]) - max(box["y"], room["y"])
    return w > 0 and h > 0 and w * h >= 0.5 * box["w"] * box["h"]


def _placing(placed: list | None, b: dict) -> dict | None:
    """The report of region `b`, added to `placed`; None when nobody asked for one."""
    if placed is None:
        return None
    placed.append({"id": b.get("id"), "angle": 0.0})
    return placed[-1]


def region_name(b: dict) -> str:
    """The name the page view gives a box: "Region N", N counted from 1 in reading order."""
    order = b.get("reading_order")
    return f"Region {order + 1}" if isinstance(order, int) and not isinstance(order, bool) else "A region"


def _lettering_problems(lettered: list, erased, pil_img) -> tuple:
    """(level, spilled, collided): the balloons that can be checked, and what scanlate_checks.lettering_problems
    finds among them. `erased`: the page (BGR) after the erase, before any lettering. Turned lettering is left
    out: its lines are reported level, so their rectangles are not where it is."""
    import cv2

    level: list[dict] = [dict(item, lines=item["report"].get("lines") or []) for item in lettered
                         if abs(float(item["report"].get("angle") or 0.0)) < 0.5]
    return level, *scanlate_checks.lettering_problems(
        cv2.cvtColor(np.ascontiguousarray(erased), cv2.COLOR_BGR2GRAY), np.asarray(pil_img.convert("L")), level)


def _note_lettering_problems(notes: list | None, lettered: list, bubbles: list, erased, pil_img) -> None:
    """Notes each balloon whose English runs out of the balloon or into another balloon's English, by the
    number the page view draws on its box. `erased` as in _lettering_problems."""
    if notes is None or not lettered:
        return
    level, spilled, collided = _lettering_problems(lettered, erased, pil_img)
    numbers = {b.get("id"): i + 1 for i, b in enumerate(bubbles) if b.get("id") is not None}

    def number(i: int):
        b: dict = level[i]["region"]
        order = b.get("reading_order")
        return numbers.get(b.get("id"), order + 1 if isinstance(order, int) and not isinstance(order, bool) else None)

    # One note each, however many boxes: a crowded page would otherwise fill the page's notes with pairs and
    # push out the other warnings (only the newest MAX_NOTES are kept).
    def regions(ns: set) -> str:
        known = sorted(n for n in ns if n)
        if not known:
            return "Some regions"
        if len(known) == 1:
            return f"Region {known[0]}"
        return f"Regions {', '.join(map(str, known[:-1]))} and {known[-1]}"

    if spilled:
        ns = {number(i) for i in spilled}
        verb = "runs" if len(spilled) == 1 else "run"
        notes.append(("warning", f"{regions(ns) if any(ns) else 'A region'}: the English {verb} outside "
                                 f"{'its balloon. Check it' if len(spilled) == 1 else 'their balloons. Check them'} in the editor."))
    if collided:
        ns = {number(k) for pair in collided for k in pair}
        named = regions(ns) if len({n for n in ns if n}) >= 2 else "Two regions"
        notes.append(("warning", f"{named}: their English runs into each other. Check them in the editor."))


def _note_tiny_text(notes: list | None, regions: list, sizes: list) -> None:
    """One note for all of them: a page keeps a limited number of notes, and one per box pushed out the rest."""
    tiny = [(region_name(b), size) for b, size in zip(regions, sizes)
            if size <= scanlate_tuning.TYPESET_MIN_READABLE_PX]
    if notes is None or not tiny:
        return
    smallest, largest = min(size for _, size in tiny), max(size for _, size in tiny)
    at = f"{smallest}px" if smallest == largest else f"{smallest} to {largest}px"
    notes.append(("warning", f"{', '.join(dict.fromkeys(name for name, _ in tiny))} text fits only "
                             f"at {at} — may be illegible. Review manually."))


def _off_the_tilted_layer(report: dict, b: dict, layer_box: dict, angle: float) -> None:
    """Moves the reported lines from the layer that tilted text is set level on to the page, where the layer
    is turned by `angle` about the middle of the box."""
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    for line in report.get("lines", []):
        dx = line["x"] + line["w"] / 2 - layer_box["x"] - layer_box["w"] / 2
        dy = line["y"] + line["h"] / 2 - layer_box["y"] - layer_box["h"] / 2
        line.update(x=b["x"] + b["w"] / 2 + dx * c - dy * s - line["w"] / 2,
                    y=b["y"] + b["h"] / 2 + dx * s + dy * c - line["h"] / 2)
    report["angle"] = angle


# A balloon's tone or hatching bites a dent out of the light interior; filling a dent that small
# keeps each line centred on the balloon instead of on the part the hatching left. A bigger
# notch (the waist of a two-lobe balloon) is real shape and stays.
_MAX_DENT_FILL = 1.2
# A dent is tone on the balloon's paper when at least this share of it is no darker than
# CV_GREY_PAPER_FLOOR, and at most _DENT_MAX_OUTSIDE of it is the page's paper beyond the outline.
# The spikes and speed lines that a jagged burst balloon meets are 55-90% light between their
# strokes, and lines set into them ran onto the art.
_DENT_MIN_PAPER = 0.9
_DENT_MAX_OUTSIDE = 0.25


def _without_small_dents(mask, page=None, outside=None, page_edge=None):
    """`mask` with the dents in it filled in, when its convex hull adds at most _MAX_DENT_FILL of
    its area. With `page` (the box's gray crop) only the parts of the hull that are
    tone on the balloon's paper are filled: the notch where a lobe or the balloon's tail meets it
    holds the dark art round the balloon, or the page's paper beyond its outline (`outside`, the
    light paper reaching the box edge), and text set across it ran out of the balloon. A dent
    touching `page_edge` (see _page_edge()) is filled whatever its tone."""
    if mask is None or not mask.any():
        return mask
    import cv2
    hull = np.zeros(mask.shape, np.uint8)
    cv2.fillPoly(hull, [cv2.convexHull(cv2.findNonZero(mask.astype(np.uint8)))], 1)
    if hull.sum() > _MAX_DENT_FILL * mask.sum():
        return mask
    if page is None:
        return hull.astype(bool)
    paper = page >= scanlate_tuning.CV_GREY_PAPER_FLOOR
    outside = np.zeros(mask.shape, bool) if outside is None else outside
    count, parts = cv2.connectedComponents(((hull > 0) & ~mask).astype(np.uint8), connectivity=8)
    filled = mask.copy()
    for i in range(1, count):
        part = parts == i
        # A balloon cut off by the page's edge runs on past it, so a dent reaching that edge is
        # its own lettering cut in half, not art beside it, however dark its strokes.
        cut_by_page = page_edge is not None and page_edge[part].any()
        if ((cut_by_page or paper[part].mean() >= _DENT_MIN_PAPER)
                and outside[part].mean() <= _DENT_MAX_OUTSIDE):
            filled |= part
    return filled


def _page_edge(page_shape, box: dict, shape):
    """Boolean `shape` array of `box`: True on the page's outermost rows and columns and off the page."""
    edge = np.zeros(shape, bool)
    ph, pw = page_shape[:2]
    if box["y"] <= 0: edge[: 1 - box["y"], :] = True
    if box["x"] <= 0: edge[:, : 1 - box["x"]] = True
    if box["y"] + shape[0] >= ph: edge[ph - 1 - box["y"]:, :] = True
    if box["x"] + shape[1] >= pw: edge[:, pw - 1 - box["x"]:] = True
    return edge


def _box_gray(gray, box: dict, shape):
    """The page's gray values under `box`, as an array of `shape` (the box's); 0 off the page."""
    crop = np.zeros(shape, np.uint8)
    x0, y0 = max(box["x"], 0), max(box["y"], 0)
    x1, y1 = min(box["x"] + shape[1], gray.shape[1]), min(box["y"] + shape[0], gray.shape[0])
    if x1 > x0 and y1 > y0:
        crop[y0 - box["y"]:y1 - box["y"], x0 - box["x"]:x1 - box["x"]] = gray[y0:y1, x0:x1]
    return crop


def _cut_at_bottom(b: dict, shape_mask, gray) -> bool:
    """Whether the page's bottom edge cuts this balloon: its box ends there and its interior runs
    along that edge for a good share of the width."""
    if shape_mask is None or gray is None or b["y"] + b["h"] < gray.shape[0] - 2:
        return False
    return bool(shape_mask[-1].mean() > scanlate_tuning.CUT_BALLOON_EDGE_SHARE)


_NO_OUTLINE_SHARE = 0.95  # of a balloon's box; an interior that fills more of it was stopped by no outline


def _eroded(inside, margin: int):
    import cv2

    return cv2.erode(inside.astype(np.uint8), np.ones((2 * margin + 1,) * 2, np.uint8)) > 0


def _layout_mask(image_path: str, b: dict, gray, text_mask=None):
    """The shape a balloon's text is set in: its interior with hatching dents filled in. `text_mask`:
    the page's Hi-SAM lettering mask. Letters joined to a drawing or a change of tone are a dent in
    the interior too, but they are erased before the text is set, so their room is given back."""
    if b.get("kind_rule") == "detector" and (room := _dark_balloon_layout_mask(gray, b)) is not None:
        return room
    margin = scanlate_tuning.TYPESET_OUTLINE_MARGIN_PX
    mask = bubble_shape_mask(image_path, b, image=gray, margin=margin)
    if mask is None:
        return _dark_balloon_layout_mask(gray, b)
    if b.get("kind_rule") == "detector" and mask.mean() >= _NO_OUTLINE_SHARE:
        inside = scanlate_flat_tone.flat_paper_inside(gray, b)
        if inside is not None:
            return _eroded(inside, margin)
    mask = _without_small_dents(mask, _box_gray(gray, b, mask.shape),
                                balloon_outside_mask(image_path, b, image=gray),
                                _page_edge(gray.shape, b, mask.shape))
    if mask is None or text_mask is None:
        return mask
    inside = bubble_erase_mask(image_path, b, image=gray)
    if inside is None:
        return mask
    import cv2
    side = 2 * scanlate_tuning.TYPESET_OUTLINE_MARGIN_PX + 1
    room = cv2.erode(np.asarray(inside, np.uint8), np.ones((side, side), np.uint8)) > 0
    letters = scanlate_text_mask.whole_letters(text_mask, b)
    return mask | (letters & room) if letters.shape == mask.shape == room.shape else mask


def _dark_balloon_layout_mask(gray, b: dict):
    """The room a near-black balloon gives its text, in the box's frame, or None: the rectangle
    around the balloon's inside, kept off the outline. The shape tracer only knows paper-coloured
    balloons, so without this the text is set across the whole box and runs into the rim. The
    rectangle loses the corners that lie outside the balloon, traced without its tail and bumps,
    which squeezed the text small and low."""
    import cv2

    # The strict check, which also tells a balloon from dark art, misses one whose box takes in the light rim.
    found = _traced_dark_balloon(gray, b) if b.get("kind_rule") == "detector" else \
        dark_balloon_inside(gray, max(0, b["x"]), max(0, b["y"]), b["w"], b["h"])
    if found is None:
        return None
    inside, x0, y0 = found
    rows, cols = np.nonzero(inside)
    margin = scanlate_tuning.DARK_BALLOON_TEXT_MARGIN_PX
    left, right = x0 + int(cols.min()) + margin - b["x"], x0 + int(cols.max()) + 1 - margin - b["x"]
    top, bottom = y0 + int(rows.min()) + margin - b["y"], y0 + int(rows.max()) + 1 - margin - b["y"]
    left, top = max(0, left), max(0, top)
    right, bottom = min(b["w"], right), min(b["h"], bottom)
    if right <= left or bottom <= top:
        return None
    size = max(3, int(scanlate_tuning.DARK_BALLOON_TAIL_SHARE * min(np.ptp(rows), np.ptp(cols))))
    # Padded: a balloon cut off by the page's edge goes on there.
    body = cv2.morphologyEx(cv2.copyMakeBorder(inside, size, size, size, size, cv2.BORDER_REPLICATE), cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
    edge = 2 * scanlate_tuning.TYPESET_OUTLINE_MARGIN_PX + 1
    body = cv2.erode(body, np.ones((edge, edge), np.uint8))
    y, x = b["y"] + top - y0 + size, b["x"] + left - x0 + size
    mask = np.zeros((b["h"], b["w"]), bool)
    mask[top:bottom, left:right] = body[y:y + bottom - top, x:x + right - left] > 0
    return mask if mask.any() else None


def _clear_of_neighbouring_balloons(regions: list, masks: list) -> tuple:
    """(regions, masks) with each balloon's room kept off its neighbour's, where two boxes overlap or
    touch and neither lies mostly inside the other (that one is a piece of the balloon, left alone).
    Two balloons drawn into each other have no outline between them, and one's lines ran into the
    other's: they are parted along the line where they meet. Otherwise the bigger one
    gives way: its mask loses the shared area, or its box is cut on the side that loses the smaller
    share of its width or height."""
    out_regions, out_masks = list(regions), list(masks)
    for i, big in enumerate(regions):
        for j, small in enumerate(regions):
            if (small["w"] * small["h"], j) >= (big["w"] * big["h"], i):
                continue
            x0, y0 = max(big["x"], small["x"]), max(big["y"], small["y"])
            x1, y1 = min(big["x"] + big["w"], small["x"] + small["w"]), min(big["y"] + big["h"], small["y"] + small["h"])
            shared = max(0, x1 - x0) * max(0, y1 - y0)
            if shared >= scanlate_tuning.TYPESET_NEIGHBOUR_INSIDE * small["w"] * small["h"]:
                continue
            gap = 0
            if masks[i] is not None and masks[j] is not None and _rooms_meet(big, masks[i], small, masks[j]):
                gap = round(scanlate_tuning.TYPESET_NEIGHBOUR_GAP * min(small["w"], small["h"]))
                # Boxes that share a corner, or only touch: neither lies within the other's width or height.
                if not shared or (x1 - x0 < min(big["w"], small["w"]) and y1 - y0 < min(big["h"], small["h"])):
                    out_masks[i] = out_masks[i] & _this_side(big, small, (x0, y0, x1, y1), gap)
                    out_masks[j] = out_masks[j] & _this_side(small, big, (x0, y0, x1, y1), 0)
                    continue
            if not shared:
                continue
            if masks[i] is not None:
                out_masks[i] = out_masks[i].copy()
                out_masks[i][max(0, y0 - gap - big["y"]):y1 + gap - big["y"],
                             max(0, x0 - gap - big["x"]):x1 + gap - big["x"]] = False
                continue
            cur = out_regions[i]
            cx0, cy0, cx1, cy1 = cur["x"], cur["y"], cur["x"] + cur["w"], cur["y"] + cur["h"]
            if x1 <= cx0 or y1 <= cy0 or x0 >= cx1 or y0 >= cy1:
                continue
            # The shorter cut is taken, the vertical one when they tie: tucked balloons are mostly stacked,
            # and a cut that left the bigger balloon a narrow strip set its English far smaller.
            lost_x, lost_y = (x1 - x0) / cur["w"], (y1 - y0) / cur["h"]
            if min(lost_x, lost_y) > scanlate_tuning.TYPESET_NEIGHBOUR_MAX_CUT:
                continue
            if lost_y <= lost_x + scanlate_tuning.TYPESET_NEIGHBOUR_PREFER_VERTICAL:
                cy0, cy1 = (y1, cy1) if small["y"] + small["h"] / 2 < cur["y"] + cur["h"] / 2 else (cy0, y0)
            else:
                cx0, cx1 = (x1, cx1) if small["x"] + small["w"] / 2 < cur["x"] + cur["w"] / 2 else (cx0, x0)
            if cx1 > cx0 and cy1 > cy0:
                out_regions[i] = dict(cur, x=cx0, y=cy0, w=cx1 - cx0, h=cy1 - cy0)
    return out_regions, out_masks


def _rooms_meet(a: dict, room_a, b: dict, room_b) -> bool:
    """True when two balloons' rooms run into each other: no outline lies between them."""
    import cv2
    x0, y0 = max(a["x"], b["x"]) - 1, max(a["y"], b["y"]) - 1
    x1, y1 = min(a["x"] + a["w"], b["x"] + b["w"]) + 1, min(a["y"] + a["h"], b["y"] + b["h"]) + 1
    if x1 <= x0 or y1 <= y0:
        return False
    shared = []
    for box, room in ((a, room_a), (b, room_b)):
        window = np.zeros((y1 - y0, x1 - x0), np.uint8)
        ox, oy = max(box["x"], x0), max(box["y"], y0)
        part = room[oy - box["y"]:y1 - box["y"], ox - box["x"]:x1 - box["x"]]
        window[oy - y0:oy - y0 + part.shape[0], ox - x0:ox - x0 + part.shape[1]] = part
        shared.append(window)
    # Boxes cut apart at the waist only touch, so a pixel beside the other's room counts too.
    ours, theirs = shared
    return bool((cv2.dilate(ours, np.ones((3, 3), np.uint8)) & theirs).any())


def _this_side(box: dict, other: dict, shared: tuple, gap: int):
    """Mask of `box` True on its own side of the line between it and `other`, `gap` off it. Two
    round balloons cross at two corners of the area their boxes share (`shared`), so the line runs
    from one to the other; boxes that only touch are parted along the side they touch on."""
    x0, y0, x1, y1 = shared
    toward_x = np.sign(other["x"] + other["w"] / 2 - box["x"] - box["w"] / 2) or 1
    toward_y = np.sign(other["y"] + other["h"] / 2 - box["y"] - box["h"] / 2) or 1
    normal = np.array([toward_x * max(0, y1 - y0), toward_y * max(0, x1 - x0)], float)
    if not normal.any():
        normal = np.array([toward_x, toward_y], float)
    normal /= np.hypot(*normal)
    rows, cols = np.ogrid[:box["h"], :box["w"]]
    return ((cols + box["x"] - (x0 + x1) / 2) * normal[0] + (rows + box["y"] - (y0 + y1) / 2) * normal[1]) <= -gap


def _letter_balloons(pil_img, image_path: str, to_render: list, gray,
                     font_path: str | None, custom_fonts: dict | None, inks: list,
                     rect_layout: bool = False, style: TypesetStyle = _PLAIN,
                     angles: list | None = None,
                     fades: "list[tuple | None] | None" = None,
                     lines: "list[tuple | None] | None" = None,
                     notes: list | None = None,
                     glows: "list[tuple | None] | None" = None,
                     censored: "scanlate_censor.Protected | None" = None,
                     placed: list | None = None, plan_only: bool = False, text_mask=None, standing: list | None = None,
                     line_boxes: list | None = None, lettered: list | None = None) -> None:
    """Draws each balloon's text: a scratch pass finds the size each one fits at,
    then the real pass draws with sibling balloons held to a shared ratio. A balloon
    whose original lettering was tilted (`angles`, degrees) is set at that angle. `placed` receives
    per region where the real pass set its lines: {id, size, angle, lines}. `plan_only`: only those are
    wanted, so the glows, which move no line, are left out. `lettered` receives per balloon the box, the shape
    its text was fitted to and the drawn lines, for _note_lettering_problems."""
    masks = [_layout_mask(image_path, b, gray, text_mask) if (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS
             else None for b in to_render]

    to_render, masks = _clear_of_neighbouring_balloons(to_render, masks)
    if lines and line_boxes:
        lines = _strips_in_rooms(lines, line_boxes, to_render)
    if censored is not None:
        masks = [censored.room(b, m) for b, m in zip(to_render, masks)]
    fonts: dict = {}
    grounds: dict = {}

    def draw(target, b, shape_mask, size, ink, report=None, balance=True, forced=None, outlined=False):
        # Only a mask that centring would rebuild needs the dark pixels, so other balloons are
        # drawn exactly as before.
        extra: dict[str, Any] = ({"dark": _dark_under(gray, b, shape_mask.shape)}
                                 if shape_mask is not None and gray is not None and _symmetrised(shape_mask) is not None
                                 else {})
        box_style = _outline_style(style, b, grounds, pil_img)
        render_text_in_box(target, _lettering_box(gray, b) if shape_mask is None else b, b["translated_text"],
                           font_size=size, font_path=font_path,
                           font_category=b.get("font_category") or "regular",
                           custom_fonts=custom_fonts, mask=shape_mask, rect_layout=rect_layout,
                           style=box_style.outlined() if outlined else box_style,
                           fill=forced or _text_fill(target, b, ink), report=report, balance=balance,
                           fonts=fonts, cut_bottom=_cut_at_bottom(b, shape_mask, gray),
                           squeeze=box_style.squeeze and (b.get("kind") or "bubble") == "bubble", **extra)

    starts, steps, stepped = _starts_on_steps(to_render, pil_img.size[0])
    scratch = pil_img.copy()
    page = np.asarray(pil_img.convert("L"))
    if not plan_only:       # the original's letters are still on a planned page, and would pass for drawings
        masks = [m if m is None else scanlate_room.clear_of_drawings(page, b, m) for b, m in zip(to_render, masks)]
    fitted = []
    for i, (b, m, start, ink) in enumerate(zip(to_render, masks, starts, inks)):
        rep = {}        # only the size is kept from this pass, and balancing never changes it
        draw(scratch, b, m, start, ink, rep, balance=False)
        size = rep.get("size", start)
        if _may_grow(b, m) and not (angles and angles[i]) and not (lines and lines[i]):
            others = _standing_beside(b, m, to_render, censored, standing)
            to_render[i], masks[i], size = _roomier(page, (b, m, size), others, start, rep.get("lines", ()), style,
                                                    partial(draw, scratch, ink=ink))
        fitted.append(size)
    sizes = _stepped_sizes(steps, stepped, to_render, starts, fitted, notes)
    if style.bubble_fill:
        for b, m in zip(to_render, masks):
            if m is not None:
                _fill_balloon(pil_img, b, m, style.bubble_fill / 100)
    for b, m, size, ink, angle, fade, line, glow in zip(to_render, masks, sizes, inks,
                                                  angles or [0.0] * len(to_render),
                                                  fades or [None] * len(to_render),
                                                  lines or [None] * len(to_render),
                                                  glows or [None] * len(to_render)):
        report = _placing(placed, b)
        if lettered is not None:
            report = {} if report is None else report
            lettered.append({"region": b, "box": b, "room": m, "report": report})
        region = (max(0, b["x"]), max(0, b["y"]), b["x"] + b["w"], b["y"] + b["h"])
        before = pil_img.crop(region) if fade else None
        tilted = _letter_turned_or_effected(pil_img, gray, b, m, size, ink, angle, line, report, notes,
                                            style, font_path, custom_fonts, rect_layout)
        # A tilted balloon keeps the plain look: the halo is cut from the unrotated lettering.
        if not tilted:
            if report is not None:
                report["angle"] = 0.0

            def draw_here(*args, **kwargs):
                draw(*args, report=report, **kwargs)
            # Judged on the area the lettering sits in: a ribbon's rim and the paper round it are not its ground.
            if style.halo and _floats(b, m, pil_img) and scanlate_halo.over_art(
                    pil_img, _lettering_box(gray, b) if b.get("kind") == "sfx" else b):
                if plan_only:
                    draw_here(pil_img, b, m, size, ink, outlined=True)
                else:
                    _draw_with_halo(pil_img, b, m, size, draw_here, glow)
            elif style.halo and not plan_only and (rim := _rim_glow_colour(pil_img, gray, b)) is not None \
                    and sum(_text_fill(pil_img, b, ink)[:3]) / 3 > 127:
                _draw_with_rim_glow(pil_img, b, m, size, draw_here, ink, rim)
            else:
                draw_here(pil_img, b, m, size, ink, outlined=_keeps_its_edge(b, _text_fill(pil_img, b, ink)))
        if fade:
            faded = pil_img.crop(region)
            _fade_lettering(before, faded, *fade)
            pil_img.paste(faded, region[:2])


def _outline_style(style, b: dict, grounds: dict, page):
    """`style` for box `b`, with its outline following the ground behind it and the original's own edge colour."""
    return style.for_box(b).on_ground(_ground_once(grounds, page, b) if style.stroke else None, b.get("edge_colour"))


def _ground_once(seen: dict, page, b: dict) -> float | None:
    """_flat_ground_luma read once per box, before a halo or rim glow is painted on the page: the glow would make
    art look flat."""
    key = tuple(b[k] for k in "xywh")
    if key not in seen:
        seen[key] = _flat_ground_luma(page, b)
    return seen[key]


def _with_original_edges(page, balloons: list, match_color: bool) -> list:
    """`balloons` with the outline colour the original lettering had (`edge_colour`), where it had one; only when
    the lettering is matched to the original, as its colour is."""
    if not match_color:
        return balloons
    edges = [sampled_edge_colour(page, b) if (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS else None
             for b in balloons]
    return [dict(b, edge_colour=e) if e else b for b, e in zip(balloons, edges)]


def _flat_ground_luma(page, b: dict) -> float | None:
    """The grey level of the paper under `b`'s lettering, or None when the box holds art: most of it lies
    within FLAT_GROUND_SPREAD of its median (the lettering and the balloon's rim are the rest)."""
    x0, y0 = max(0, int(b["x"])), max(0, int(b["y"]))
    x1, y1 = min(page.width, int(b["x"] + b["w"])), min(page.height, int(b["y"] + b["h"]))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    ground = np.asarray(page.crop((x0, y0, x1, y1)).convert("L"), float)
    median = float(np.median(ground))
    near = float((abs(ground - median) <= scanlate_tuning.FLAT_GROUND_SPREAD).mean())
    return median if near >= scanlate_tuning.FLAT_GROUND_SHARE else None


def _keeps_its_edge(b: dict, fill) -> bool:
    """Whether the English on `b` is outlined because the original lettering was: in either shade where it had a
    rim, which stood on dark and pale art alike."""
    return (bool(b.get("own_rim")) and b.get("outline") != "off") or _keeps_dark_edge(b, fill)


def _keeps_dark_edge(b: dict, fill) -> bool:
    """Whether light English on `b` is outlined because the original lettering was (`dark_edge`, set at the read):
    without one it vanishes on pale art."""
    return bool(b.get("dark_edge")) and b.get("outline") != "off" and sum(fill[:3]) / 3 > 127


def _starts_on_steps(boxes: list, page_width: int) -> tuple:
    """(the size each box's text starts at, the page's size steps, which boxes keep to them). A sound effect
    keeps its own size, drawn as large as the original, and so does a text whose size was typed by hand."""
    starts = [_sfx_start(b) if b.get("kind") == "sfx" else b.get("font_size", 18) for b in boxes]
    steps, stepped = size_steps(page_width), [i for i, b in enumerate(boxes)
                                                 if b.get("kind") != "sfx" and not b.get("size_by_hand")]
    for i, step in zip(stepped, start_steps(steps, [starts[i] for i in stepped])):
        # Lettering drawn on the art that is already larger than the big step keeps it, whatever size the
        # balloons around it have: against their median a 41 px caption would drop to half its size.
        floating = boxes[i].get("kind") in ("sign", "caption")
        starts[i] = steps[0] if floating and starts[i] > steps[0] else step
    return starts, steps, stepped


def _may_grow(b: dict, mask) -> bool:
    """Whether text that comes out small may use more of the page than its box: floating text and a long column
    drawn on the picture, not a balloon's."""
    if mask is None:
        return (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS or scanlate_room.is_column_over_art(b)
    return b.get("kind_rule") == "light" or scanlate_room.is_guessed_outline(b)


def _standing_beside(b: dict, mask, regions: list, censored, standing: list | None) -> list:
    """The boxes that the text of `b` keeps off when it grows. One that may go over the picture, without a `mask`
    or in a guessed outline, sees the texts left on it (`standing`) by their boxes alone."""
    over_art = mask is None or scanlate_room.is_guessed_outline(b)
    return [*(o for o in regions if o is not b), *(censored.boxes if censored is not None else ()),
            *(standing or () if over_art else ())]


def _roomier(page, fit: tuple, others: list, start: int, lines, style: TypesetStyle, draw) -> tuple:
    """`fit`, the (box, mask, size) at which floating text fits in those `lines`, or the same for the blank paper
    round it or, when it is tiny or has chopped words, for its whole box, where that sets it better.
    `draw`: the scratch pass."""
    b, mask, size = fit
    wanted = min(start, style.scaled(scanlate_tuning.FLOATING_ROOM_BELOW_PX))
    column = mask is None and scanlate_room.is_column_over_art(b)
    # Speech with no balloon traced round it: across its box, a word wider than a column of letters ran over the
    # drawing or the frame beside it, and only text with a room is set narrower or smaller to keep inside.
    untraced = mask is None and not column
    if untraced and _runs_out(b, lines) and _over_a_drawing(page, b, lines):
        size = 0
    # Two words cut by a hyphen or more read badly at a size that is otherwise large enough.
    chopped = (column or untraced) and _splits(lines) > 1
    if size >= wanted and not chopped:
        return fit
    whole_box = np.ones((b["h"], b["w"]), bool)
    rooms = [] if column else scanlate_room.on_blank_paper(page, b, whole_box if untraced else mask, others)
    wider = None
    if not size:
        more = scanlate_tuning.TYPESET_OVERFLOW_PX
        x0, x1 = max(0, b["x"] - more), min(page.shape[1], b["x"] + b["w"] + more)
        wider = {**b, "x": x0, "w": x1 - x0}
        rooms += [(b, whole_box), (wider, np.ones((b["h"], x1 - x0), bool))]
    if (chopped or not untraced and size < style.scaled(scanlate_tuning.TYPESET_COMFORT_PX)) and \
            (whole := scanlate_room.beside(b if mask is not None else scanlate_room.widened(b, page.shape[1]), others)):
        rooms.append((whole, None))  # over any art in the box, as the original's letters were
    best, cut = (size, -len(lines)), _splits(lines)
    for box, room in rooms:
        if (best[0] >= wanted and not chopped) or (box is wider and best[0]):
            break
        tried: dict = {}
        # An outlined caption stays near the size of the captions beside it, which have no room to win.
        draw(box, room, max(wanted, size) if b.get("own_rim") else start, report=tried, balance=False)
        # Text too long for the box even at the smallest size runs out of it by fewer lines.
        got = (0 if untraced and _runs_out(box, tried.get("lines", ())) else tried.get("size", start),
               -len(tried.get("lines", ())))
        still_cut = _splits(tried.get("lines", ()))
        over_art_pays = (got[0] >= scanlate_tuning.FLOATING_OVER_ART_MIN_GAIN * best[0] and still_cut <= cut) \
            or (chopped and still_cut < cut)
        # Larger letters are no gain where the room was wanted for whole words.
        if got[0] and got > best and not (chopped and still_cut > cut) and (room is not None or over_art_pays):
            # Its new room is no balloon's shape, so over art it keeps the glow of floating text.
            fit, best = ({**box, "no_balloon": True} if untraced else box, room, got[0]), got
            cut = still_cut if chopped else cut
    return fit


def _floats(b: dict, mask, page) -> bool:
    """True when no balloon was traced round `b`. A sign or a sound effect beside a censored patch has a mask too,
    and so has loose text on windows or a jacket, where the light patches of the art pass for a balloon."""
    if mask is None or (b.get("kind") or "bubble") not in SHAPE_FITTED_KINDS:
        return True
    if b.get("kind_rule") in _FOUND_BALLOON_RULES and not b.get("no_balloon"):
        return False
    x, y = max(0, b["x"]), max(0, b["y"])
    ground = np.asarray(page.crop((x, y, x + mask.shape[1], y + mask.shape[0])).convert("L"), float)[mask]
    return ground.size > 0 and float(ground.std()) >= scanlate_tuning.HALO_FILL_MAX_TEXTURE


def _over_a_drawing(page, b: dict, lines) -> bool:
    """Whether the ends of `lines` outside the box `b` lie on something darker than its ground: a frame, a line, a
    dark coat. On more of the same paper or tone they do no harm, and small letters would be harder to read."""
    x0, x1 = max(0, b["x"]), b["x"] + b["w"]
    inside = page[max(0, b["y"]):b["y"] + b["h"], x0:x1]
    if not inside.size:
        return False
    darkest = float(np.percentile(inside, 2)) - scanlate_tuning.BALLOON_DRAWING_CONTRAST
    ends = []
    for n in lines:
        rows = page[max(0, int(n["y"])):int(n["y"] + n["h"])]
        ends += [rows[:, max(0, int(n["x"])):x0].ravel(), rows[:, x1:max(x1, int(n["x"] + n["w"]))].ravel()]
    under = np.concatenate(ends) if ends else np.empty(0)
    return under.size > 0 and float((under < darkest).mean()) > scanlate_tuning.FLOATING_END_MAX_INK


def _splits(lines) -> int:
    return sum(line["text"].endswith("-") for line in lines)


def _letter_turned_or_effected(pil_img, gray, b, m, size, ink, angle, line, report, notes,
                               style, font_path, custom_fonts, rect_layout) -> bool:
    """Letters a box that is tilted or has hand-set effects; True when it did, so the halo and plain
    paths are skipped. False for any other box, which is lettered as it always was."""
    effects = scanlate_effects.parse(b.get("effects"))
    if not (angle or line or effects):
        return False
    tilted = False
    fill = _text_fill(pil_img, b, ink)
    # The outline the halo path would give lettering over art stays (plain black letters are lost on
    # dark art), unless the box turns its outline off: the shadow goes under it and the gradient
    # fills inside it. A sign set along its own band (`line`) has plain ground.
    box_style = style.for_box(b)
    outlined = (effects or not line or b.get("tilt") is not None) and b.get("outline") != "off" and not box_style.stroke
    if outlined and style.halo and _floats(b, m, pil_img) \
            and scanlate_halo.over_art(pil_img, _lettering_box(gray, b) if b.get("kind") == "sfx" else b):
        box_style = box_style.outlined()
    if _keeps_its_edge(b, fill) and not box_style.stroke:
        box_style = box_style.outlined()
    turned = bool(angle or line)

    def draw_level(target, shifted, sz, shifted_mask):
        render_text_in_box(
            target, shifted, b["translated_text"], font_size=sz, font_path=font_path,
            font_category=b.get("font_category") or "regular", custom_fonts=custom_fonts,
            mask=shifted_mask, rect_layout=rect_layout, style=box_style, fill=fill, report=report)
        if report is not None and turned:
            _off_the_tilted_layer(report, b, shifted, angle)
    fx_report: dict = {}
    effect_letter = (lambda target, shifted, sz, shifted_mask:
                     scanlate_effects.draw(target, shifted, sz, shifted_mask, effects, fill, draw_level, fx_report)
                     ) if effects else draw_level
    if turned:
        tilted = scanlate_tilt.draw_tilted(
            pil_img, b, line[0] if line else m, angle, min(size, line[2]) if line else size, effect_letter)
    if effects and not tilted:
        # Effects replace the halo: the shadow does the halo's job of lifting the text off the art.
        if report is not None:
            report["angle"] = 0.0
        effect_letter(pil_img, _lettering_box(gray, b) if m is None else b, size, m)
        tilted = True
    if effects and fx_report.get("limited") and notes is not None:
        notes.append(("info", f"{region_name(b)}: the letters were made smaller to fit the "
                              "stretch in the box; widen or heighten the box to keep their size."))
    return tilted


def _sfx_start(b: dict) -> int:
    """Where a sound effect's size search starts: the box's own height, since the lettering shrinks to
    fit but never grows past its start, and the size read off the source glyphs came out tiny in a
    tall box and too large in a short one."""
    return max(scanlate_tuning.TYPESET_SMALLEST_PX, min(b["h"], b["w"] * 2, scanlate_tuning.SFX_START_MAX_PX))


def _lettering_box(gray, b: dict) -> dict:
    """`b` narrowed to where the original lettering stood, for a sign whose box is the round or
    spiked balloon it sits in: English wrapped to the whole box ran past a rim narrower than the box.
    Marks that touch the box edge or are huge (the rim, art) are not lettering. `b` itself when the
    lettering is not clearly narrower, or when none is found."""
    # A sound effect's box is the label or ribbon it is printed on; narrowing it to the source glyphs
    # set a lettering the size of those glyphs inside a much larger ribbon.
    if b.get("kind") == "sfx":
        pad_x, pad_y = int(b["w"] * scanlate_tuning.SFX_BOX_INSET), int(b["h"] * scanlate_tuning.SFX_BOX_INSET)
        return dict(b, x=b["x"] + pad_x, y=b["y"] + pad_y, w=b["w"] - 2 * pad_x, h=b["h"] - 2 * pad_y)
    if gray is None or (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS:
        return b
    # A sentence read as a sign has no rim to keep off, and English in capitals is wider than the
    # Korean or Chinese it replaces, so narrowing the box to the source ink left it a few pixels tall.
    # Letters with a rim of their own stand on the picture, whose specks passed for them here.
    if b.get("kind_rule") in ("wordy_sfx", "blends") or b.get("own_rim"):
        return b
    import cv2
    x0, y0 = max(0, b["x"]), max(0, b["y"])
    roi = gray[y0:b["y"] + b["h"], x0:b["x"] + b["w"]]
    if roi.shape[0] < 20 or roi.shape[1] < 20:
        return b
    count, _, stats, _ = cv2.connectedComponentsWithStats((_lettering_mask(roi) > 0).astype(np.uint8), connectivity=8)
    rh, rw = roi.shape
    marks = [stats[i] for i in range(1, count)
             if stats[i][0] > 0 and stats[i][1] > 0 and stats[i][0] + stats[i][2] < rw and stats[i][1] + stats[i][3] < rh
             and stats[i][4] < scanlate_tuning.LETTERING_BOX_MAX_MARK_SHARE * rw * rh and stats[i][3] >= 8]
    if not marks:
        return b
    left, right = min(int(m[0]) for m in marks), max(int(m[0] + m[2]) for m in marks)
    top, bottom = min(int(m[1]) for m in marks), max(int(m[1] + m[3]) for m in marks)
    pad_x, pad_y = int((right - left) * scanlate_tuning.LETTERING_BOX_PAD), int((bottom - top) * scanlate_tuning.LETTERING_BOX_PAD_Y)
    new_left, new_right = max(0, left - pad_x), min(rw, right + pad_x)
    new_top, new_bottom = max(0, top - pad_y), min(rh, bottom + pad_y)
    narrow = new_right - new_left <= scanlate_tuning.LETTERING_BOX_MAX_SHARE * rw
    short = new_bottom - new_top <= scanlate_tuning.LETTERING_BOX_MAX_SHARE * rh
    if not (narrow or short):
        return b
    return dict(b, x=x0 + new_left if narrow else b["x"], w=new_right - new_left if narrow else b["w"],
                y=y0 + new_top if short else b["y"], h=new_bottom - new_top if short else b["h"])


def _draw_with_halo(pil_img, b: dict, shape_mask, size: int, draw, glow=None) -> None:
    """Lettering over art: a soft glow, then the text outlined, in light or dark chosen from the art
    around it. `draw` is the balloon lettering closure, called with a fixed colour and a black canvas to
    learn where the glyphs fall."""
    canvas = Image.new("RGB", pil_img.size, (0, 0, 0))
    draw(canvas, b, shape_mask, size, None, forced=(255, 255, 255))
    text, edge = scanlate_halo.colours(pil_img, b)
    scanlate_halo.paint(pil_img, canvas.convert("L").point([0] + [255] * 255), edge, size, b, glow)
    draw(pil_img, b, shape_mask, size, None, forced=text, outlined=True)


def _rim_glow_colour(pil_img, gray, b: dict):
    """The rim colour of the dark balloon holding `b` when it is a clearly coloured one, else None."""
    if gray is None or (b.get("kind") or "bubble") not in SHAPE_FITTED_KINDS:
        return None
    found = dark_balloon_inside(gray, max(0, b["x"]), max(0, b["y"]), b["w"], b["h"])
    return None if found is None else scanlate_halo.rim_colour(pil_img, *found)


def _draw_with_rim_glow(pil_img, b: dict, shape_mask, size: int, draw, ink, rim) -> None:
    """Light lettering in a dark balloon with a glow in the balloon's own rim colour around it."""
    canvas = Image.new("RGB", pil_img.size, (0, 0, 0))
    draw(canvas, b, shape_mask, size, None, forced=(255, 255, 255))
    scanlate_halo.paint(pil_img, canvas.convert("L").point([0] + [255] * 255), rim, size, b,
                        tint=scanlate_tuning.RIM_GLOW)
    draw(pil_img, b, shape_mask, size, ink)


_SURE_TEXT_LETTERS = 3  # one or two are what the reader makes of a shape in the art


def _reads_as_text(b: dict, text_mask) -> bool:
    letters = sum(c.isalnum() and c not in _LINE_MARKS for c in b.get("source_text") or "")
    return text_mask is not None and letters >= _SURE_TEXT_LETTERS \
        and scanlate_text_mask.found_an_effect(text_mask, b, letters)


def _fills_its_box(gray, b: dict, text_mask) -> bool:
    """Whether the sign `b` is a text drawn over the art in a box so tight that its pixels pass for art."""
    return gray is not None and is_art_mistaken_for_sign(gray, b) and _reads_as_text(b, text_mask)


def _split_art_signs(page, regions: list, text_mask=None):
    """(regions to erase and letter, regions that are art mistaken for signs). The art is
    not erased: its translation is set beside it, as a sound effect's is. A guessed sign that
    neither the text reader nor `text_mask` (the page's Hi-SAM lettering mask) finds a letter in is art
    too. One of them is not enough: both miss real lettering at times. Where both find a whole text, a box
    drawn tight round its thick letters is no art."""
    if not any(b.get("kind") == "sign" for b in regions):
        return regions, []
    import cv2
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    art = [b for b in regions if (is_art_mistaken_for_sign(gray, b) and not _reads_as_text(b, text_mask)) or (
        text_mask is not None and b.get("kind") == "sign"
        and 0.0 < float(b.get("kind_confidence") or 0.0) <= scanlate_tuning.ART_SIGN_MAX_CONFIDENCE
        and not any(c.isalnum() for c in b.get("source_text") or "")
        and not scanlate_text_mask.holds_lettering(text_mask, b))]
    return [b for b in regions if not any(b is a for a in art)], art


def _draw_glosses(pil_img, page, bubbles: list, art_signs: list, font_path, taken: tuple = ()) -> None:
    """Sets beside each left-as-is sound effect its translation, clear of every other region, whose lettering is
    still there, and the same for each art sign, inside its panel."""
    for b in bubbles:
        if scanlate_sfx.is_glossed(b):
            scanlate_sfx.draw_gloss(pil_img, b, font_path=font_path, page_bgr=page,
                                    avoid=(*(other for other in bubbles if other is not b), *taken))
    if not art_signs:
        return
    from scanlate.scanlate_panels import detect_panels
    from scanlate.scanlate_regions import _panel_for_box
    try:
        panels = detect_panels("", image=page)
    except ValueError:
        panels = []
    for a in art_signs:
        index = _panel_for_box(a, panels)
        scanlate_sfx.draw_gloss(pil_img, a, font_path=font_path,
                                avoid=(*(b for b in bubbles if b is not a), *taken),
                                bounds=panels[index] if index is not None else None,
                                page_bgr=page)


def _fill_balloon(pil_img, box: dict, mask, share: float) -> None:
    """Blends the balloon's inside toward its own paper colour, so faint ghosts of the
    erased lettering and screentone speckle fade; the outline stays because the mask is
    inset from it. `share` 1.0 is a flat fill."""
    x, y = box["x"], box["y"]
    h, w = mask.shape
    region = np.asarray(pil_img.crop((x, y, x + w, y + h))).astype(float)
    if region.shape[:2] != mask.shape or not mask.any():
        return
    paper = np.median(region[mask], axis=0)
    region[mask] = region[mask] * (1 - share) + paper * share
    pil_img.paste(Image.fromarray(region.astype(np.uint8)), (x, y))


def _erase_site_stamps(page, bubbles: list) -> None:
    """Paints out each skipped region that is a site's stamp, logo included."""
    # Any other balloon is erased and lettered anew, and the stamp should not stay on it.
    kept = [b for b in bubbles if not is_site_mark_region(b) and not (b.get("translated_text") or "").strip()]
    for b in bubbles:
        if is_site_mark_region(b):
            erase_stamp(page, b, kept)


def _erase_lettering_of(image_path: str, regions: list, page, gray, notes, grow: float = 1.0,
                        masked: tuple | None = None) -> None:
    """Erases each region's original lettering from `page`. A LaMa failure is
    recorded once in `notes` and the render goes on with the OpenCV result that
    is already in `page`; with no `notes` list it is raised. `masked`: _timed_page_mask() when the
    caller already has it."""
    page_mask, mask_seconds = masked or _timed_page_mask(page, notes)
    started = time.perf_counter()
    for b in regions:
        try:
            erase_lettering(image_path, b, page, gray, grow, page_mask)
        except InpaintModelUnavailable as exc:
            if notes is None:
                raise
            if not any(n[1] == "inpaint_fallback" for n in notes if len(n) > 1):
                notes.append(("warning", "inpaint_fallback", str(exc)))
    if notes is not None and scanlate_text_mask.enabled() and scanlate_text_mask.weights_cached():
        notes.append(("info", "erase_stats", scanlate_text_mask.stats_line(
            page_mask is not None, len(regions), mask_seconds, mask_seconds + time.perf_counter() - started)))


def _erase_captions(page, captions: list, text_mask, notes) -> None:
    if captions and not scanlate_art_text.paint_out_captions(page, captions, backend="auto", text_mask=text_mask):
        _note_inpaint_fallback(notes, "The LaMa-manga model is not available, so the captions on the art "
                                      "were painted out with plain OpenCV, which leaves faint ghosts.")


def _timed_page_mask(page, notes) -> tuple:
    """(_hisam_page_mask(), the seconds it took)."""
    started = time.perf_counter()
    return _hisam_page_mask(page, notes), time.perf_counter() - started


def _hisam_page_mask(page, notes):
    """The page's Hi-SAM lettering mask when that opt-in erase is on and usable, else None
    (the current erase then runs unchanged). A failure is noted once and never stops the page."""
    if not scanlate_text_mask.enabled():
        return None
    if not scanlate_text_mask.weights_cached():
        if notes is not None and not any(n[1] == "text_mask_missing" for n in notes if len(n) > 1):
            notes.append(("info", "text_mask_missing", scanlate_text_mask.MISSING_NOTE))
        return None
    try:
        return scanlate_text_mask.text_mask(page)
    except scanlate_text_mask.TextMaskUnavailable as exc:
        if notes is not None and not any(n[1] == "text_mask_fallback" for n in notes if len(n) > 1):
            notes.append(("warning", "text_mask_fallback", str(exc)))
        return None


def _inset_mask(b: dict):
    """True inside `b` except for a margin of SFX_BOX_INSET on each side."""
    mask = np.zeros((b["h"], b["w"]), bool)
    pad_x, pad_y = int(b["w"] * scanlate_tuning.SFX_BOX_INSET), int(b["h"] * scanlate_tuning.SFX_BOX_INSET)
    mask[pad_y:b["h"] - pad_y, pad_x:b["w"] - pad_x] = True
    return mask


def _traced_dark_balloon(gray, b: dict):
    """`dark_balloon_inside` for the box `b`, retried for a near-black balloon it rejects: a box drawn round the
    whole balloon takes in the light rim, and thick light lettering cuts the inside into pieces, so the strict
    check fails on both although the ground is plainly black. The retry paints the light marks wholly inside the
    box (the lettering; the rim and outline touch its edge) to the box's own tone on a copy, and traces that.
    Classification keeps the strict check, and so does the layout of a box that the detector did not name a balloon,
    since it also tells a balloon from dark art."""
    import cv2

    x, y, w, h = max(0, b["x"]), max(0, b["y"]), b["w"], b["h"]
    found = dark_balloon_inside(gray, x, y, w, h, tinted=b.get("kind_rule") == "detector")
    if found is not None:
        return found
    t = scanlate_tuning
    box = gray[y:y + h, x:x + w]
    if box.size == 0 or paper_balloon_in(box):
        return None
    dark = box[box <= t.CLASSIFY_LIGHT_LEVEL]
    if dark.size < 0.5 * box.size or float(np.median(dark)) > t.CLASSIFY_OUTLINE_MAX_TONE:
        return None
    ix, iy = int(w * t.DARK_BALLOON_RETRY_INSET), int(h * t.DARK_BALLOON_RETRY_INSET)
    inner = gray[y + iy:y + h - iy, x + ix:x + w - ix]
    if inner.size == 0:
        return None
    n, labels, stats, _ = cv2.connectedComponentsWithStats((inner > t.CLASSIFY_LIGHT_LEVEL).astype(np.uint8),
                                                            connectivity=8)
    painted = gray.copy()
    view = painted[y + iy:y + h - iy, x + ix:x + w - ix]
    for i in range(1, n):
        lx, ly, lw, lh = stats[i, :4]
        if lx > 0 and ly > 0 and lx + lw < inner.shape[1] and ly + lh < inner.shape[0]:
            view[labels == i] = np.uint8(np.median(dark))
    for bx, by, bw, bh in ((x, y, w, h), (x + ix, y + iy, w - 2 * ix, h - 2 * iy)):
        found = dark_balloon_inside(painted, bx, by, bw, bh)
        if found is not None:
            return found
    return None


def _flat_erase_dark_balloon(page, gray, b: dict) -> bool:
    """Erases a near-black outlined balloon's lettering with the balloon's own tone (one per row, so a fade stays), only inside
    the balloon's inside shrunk by scanlate_tuning.DARK_BALLOON_ERASE_INSET, so the outline, rim and
    tail are never touched. Inpainting here smeared the paper-less dark ground into a grey patch.
    Also finds a balloon whose box includes its rim or whose lettering cuts it into pieces (_traced_dark_balloon); the
    tone and the lettering are still read from the untouched `gray`.
    True when it erased; False when the box is in no such balloon."""
    import cv2

    found = _traced_dark_balloon(gray, b)
    if found is None:
        return False
    inside, x0, y0 = found
    t = scanlate_tuning
    rows, cols = np.nonzero(inside)
    inset = max(2, int(t.DARK_BALLOON_ERASE_INSET * min(np.ptp(rows) + 1, np.ptp(cols) + 1)))
    kept = cv2.erode(inside, np.ones((2 * inset + 1, 2 * inset + 1), np.uint8)) > 0
    if not kept.any():
        return False
    area = gray[y0:y0 + inside.shape[0], x0:x0 + inside.shape[1]]
    dark = kept & (area <= t.CLASSIFY_LIGHT_LEVEL)
    if not dark.any():
        return False
    tone = float(np.median(area[dark]))
    if tone > t.CLASSIFY_OUTLINE_MAX_TONE and b.get("kind_rule") == "detector" and one_tone(area[dark]):
        return _erase_from_tinted(page[y0:y0 + inside.shape[0], x0:x0 + inside.shape[1]], area, kept, tone)
    # A near-black balloon keeps the one-tone test that has always cleaned it; the row-wise test and the halo sweep
    # below are for a balloon that is lighter than that, which may fade from dark to pale.
    see_through = tone > t.CLASSIFY_OUTLINE_MAX_TONE
    lettering = (area > (_row_ground(area, kept) if see_through else tone) + t.DARK_BALLOON_LETTERING_ABOVE) & kept
    glow = cv2.dilate(lettering.astype(np.uint8), np.ones((2 * t.DARK_BALLOON_GLOW_PX + 1,) * 2, np.uint8)) > 0
    erase = glow & kept
    ground = page[y0:y0 + inside.shape[0], x0:x0 + inside.shape[1]]
    # One tone per row, so a balloon that fades keeps its fade where the lettering was.
    clean = kept & ~erase
    if not clean.any():
        # Haloed lettering on a narrow patch is thick enough that its glow margin covers the whole
        # inside; the ground between the strokes is still the tone to paint back.
        clean = kept & ~lettering
    if not clean.any():
        return False
    clean_rows = np.flatnonzero(clean.any(axis=1))
    row_tone = np.array([np.median(ground[r][clean[r]], axis=0) for r in clean_rows])
    tones = row_tone[np.abs(np.arange(ground.shape[0])[:, None] - clean_rows[None]).argmin(axis=1)]
    if see_through:
        # A coloured halo round the lettering fades out over more pixels than the glow margin, and a fade that the
        # row tone follows leaves nothing but the halo off it.
        reach = cv2.dilate(lettering.astype(np.uint8), np.ones((2 * t.TINTED_BALLOON_GLOW_PX + 1,) * 2, np.uint8)) > 0
        deviation = np.abs(ground.astype(np.int16) - tones[:, None, :]).max(axis=2)
        # A balloon with art or texture behind it varies this much off its row tone anyway; only a halo stands out.
        typical = float(np.median(deviation[clean]))
        erase |= reach & kept & (deviation > max(t.DARK_BALLOON_HALO_OFF_TONE, t.DARK_BALLOON_HALO_NOISE_TIMES * typical))
    for r in np.flatnonzero(erase.any(axis=1)):
        ground[r][erase[r]] = tones[r].astype(page.dtype)
    return True


def _row_ground(area, kept):
    """Per row of `area`, the tone of the balloon's own ground there: the lower quartile of its `kept` pixels, so the
    lettering (light, and at most about half a row) doesn't lift it. One tone for the whole balloon took the light
    end of a fade, a see-through balloon that is dark at the top and pale at the bottom, for lettering and painted
    it over."""
    ground = np.zeros(area.shape, np.float32)
    for r in range(area.shape[0]):
        if kept[r].any():
            ground[r] = np.percentile(area[r][kept[r]], 25)
    rows = np.flatnonzero(kept.any(axis=1))
    for r in np.flatnonzero(~kept.any(axis=1)):
        ground[r] = ground[rows[np.abs(rows - r).argmin()]]
    return ground[:, :1]


def _erase_from_tinted(ground, area, kept, tone: float) -> bool:
    """Paints the lettering out of `ground` (BGR, in place), the area of a see-through balloon, with the tone beside
    it. `area`: the same in gray, `kept`: the balloon's inside off its rim. Dark letters have a light halo there and
    light ones a dark one, which both fade out over many pixels. False when there was no lettering to paint out."""
    import cv2

    t = scanlate_tuning
    off = np.abs(area.astype(np.int16) - tone)
    marks = ((off > t.TINTED_BALLOON_MARK_CONTRAST) & kept).astype(np.uint8)
    near = cv2.dilate(marks, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * t.TINTED_BALLOON_GLOW_PX + 1,) * 2)) > 0
    soiled = (near & kept & (off > t.TINTED_BALLOON_GLOW_CONTRAST)).astype(np.uint8)
    erase = (cv2.dilate(soiled, np.ones((5, 5), np.uint8)) > 0) & kept
    if not erase.any() or not (kept & ~erase).any():
        return False
    ground[erase] = scanlate_text_mask.ground_without(ground, erase | ~kept)[erase]
    return True


def _misses_the_kana(page, b: dict, text_mask) -> bool:
    """Whether `b` is a sound word on light ground that `text_mask` has only specks of: brush strokes the model
    does not know as letters. Erased by the mask, the English was printed over most of the word."""
    return b.get("kind_rule") == "light" and not b.get("no_balloon") \
        and kana_effect_letters(dict(b, kind="sfx")) > 0 and scanlate_text_mask.only_specks(page, text_mask, b)


def erase_lettering(image_path: str, b: dict, page, gray, grow: float = 1.0, text_mask=None) -> None:
    """Erases region `b`'s original lettering from `page` (BGR, in place). A
    speech or thought balloon is erased only inside its outline, so the
    outline and the art around it survive; other kinds, and a balloon whose
    shape can't be found, are erased across their box. `gray`: the page in
    grayscale before any erasing, or None when no region is shape-fitted.
    InpaintModelUnavailable as inpaint_region() raises it. `text_mask`: the page's Hi-SAM
    lettering mask; a box with lettering in it is erased by that mask alone, unless it is a sign's or
    sound effect's box that the lettering fills."""
    inside = None
    before = scanlate_mopup.box_pixels(page, b)
    if text_mask is not None and scanlate_outlined.erase(page, b, text_mask):
        return
    if gray is not None and (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS:
        if _flat_erase_dark_balloon(page, gray, b):
            return
        inside = None if b.get("no_balloon") else bubble_erase_mask(image_path, b, image=gray)
    if text_mask is not None and b.get("kind") not in ("sign", "sfx") and not _misses_the_kana(page, b, text_mask) and \
            scanlate_text_mask.erase_region(page, b, text_mask, inside):
        scanlate_mopup.clean(page, b, before, inside)
        return
    if text_mask is not None and b.get("kind") in ("sign", "sfx") and \
            scanlate_text_mask.clear_on_flat_ground(page, text_mask, b):
        return
    # A sign's or sound effect's box is painted whole below, which fits lettering that fills it, but not thick
    # letters in a box so tight that no ground is left to tell them by. In a
    # loose box (a cover title with a figure beside it) that would paint out the art too, and kana drawn on the
    # picture (a sound effect over someone's hair) has art between its letters.
    if text_mask is not None and b.get("kind") in ("sign", "sfx") and \
            (scanlate_text_mask.lettering_beside_a_drawing(page, text_mask, b) or _fills_its_box(gray, b, text_mask)
             or (kana := kana_effect_letters(b)) and scanlate_text_mask.found_an_effect(text_mask, b, kana)) and \
            scanlate_text_mask.erase_region(page, b, text_mask):
        return
    # A sign whose lettering has a coloured glow or a dark edge goes through the mask erase too: the whole-box
    # fill below leaves that edge's ghost behind the English. Not where the picture cuts the sign off: the mask
    # misses the cut line of letters there, which only the whole-box fill takes.
    cut_off = b["y"] + b["h"] >= page.shape[0] - 2 or b["x"] + b["w"] >= page.shape[1] - 2
    if text_mask is not None and b.get("kind") == "sign" and (
            (b.get("dark_edge") and not cut_off) or scanlate_halo.sample_glow(page, b) is not None) and \
            scanlate_text_mask.erase_region(page, b, text_mask):
        return
    shape_fitted = gray is not None and (b.get("kind") or "bubble") in SHAPE_FITTED_KINDS
    if b.get("kind") == "sfx":
        # A sound effect's box is often a whole ribbon or label; its rim and notches sit in the box margin
        # the lettering is drawn clear of, so only the middle is erased and the shape survives.
        inside = _inset_mask(b)
    if b.get("kind") == "sign":
        b = widen_to_dark_strip(page, b)
    inpaint_region(image_path, b, image=page, inside=inside, spare_art=shape_fitted,
                   on_art=b.get("kind") == "sign", grow=grow)
    if b.get("kind") not in ("sign", "sfx"):
        scanlate_mopup.clean(page, b, before, inside)
