"""Lettering faces for the comic typeset: font lookup, the look settings, CJK glyph cover and style sampling."""

import functools
import glob
import logging
import math
import os
import re
import shutil
import unicodedata
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from scanlate.scanlate_page_decode import page_gray


# One of these three, matching sample_text_style()'s "suggested_style"
# output exactly -- a bubble's auto-detected (or manually overridden)
# font_category is one of these, letting the renderer pick a face that
# roughly matches the original lettering's weight/character instead of
# using the same font for every bubble on a page.
FONT_CATEGORIES = ["regular", "bold", "handwritten"]

# The face each kind of balloon takes. They ignore the style guess: furigana and mixed glyph sizes read
# as handwriting to it, so a page's balloons swapped between two faces at random. Signs, effects and
# lettering on the art are not here, because they keep the face their own lettering suggests.
BALLOON_FONTS = {"bubble": "bold", "narration": "bold", "thought": "regular"}

# Common system font fallbacks per category, tried in order. "handwritten"
# has NO reliable brush/handwriting-style font on a stock install of any
# OS -- unlike regular/bold, there's no universal system font that looks
# handwritten, so it degrades to a regular font unless a custom one is
# supplied via `custom_fonts`. That's a real, honest limitation, not a
# bug: matching decorative/brush lettering needs either a real font file
# (upload one -- see the Scanlate tab) or a trained font-classifier model
# like BalloonsTranslator's YuzuMarker.FontDetection, neither of which
# this ships with by default.
# Windows can live on any drive; WINDIR names the real folder.
_WINDOWS_FONTS = os.path.join(os.environ.get("WINDIR") or "C:\\Windows", "Fonts")
# Anime Ace and CC Wild Words are not licensed for redistribution, so the repo does not ship them: they are
# read from the data folder's fonts/ (put there by hand, or adopted once from an older install's own
# assets/fonts/ by _adopt_older_fonts). Bangers (OFL, assets/fonts/) is the only bundled face.
_BUNDLED_FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")
# Channel spread (max minus min) from which a fill counts as a colour, not grey.
_COLOURED_SPREAD = 30
# Below this font size white letters in a thin coloured outline read as bold coloured ones, so they stay plain.
_WHITE_FILL_MIN_SIZE = 24
# Letters and outline closer in brightness than this merge into a blob, so the line keeps its plain outline.
_MIN_EDGE_LUMA_GAP = 90
# Near-black colours (navy, dark brown) stay plain: white letters in a dark outline only look heavy.
_MIN_WHITE_FILL_LUMA = 80
_UNBUNDLED_FACES = ("AnimeAce-Regular.ttf", "AnimeAce-Bold.ttf", "CCWildWords-Regular.ttf", "CCWildWords-Bold.ttf")


def _adopt_older_fonts(target: str) -> list[str]:
    """Copies the unbundled faces an older version shipped in its own assets/fonts/ into `target`, never
    replacing one already there, and returns the file names now missing from `target`.
    An app update swaps the whole app folder (installer/app_swap.py keeps only the previous one, and
    prunes it at the next update), so files left there would be lost; the data folder survives."""
    from portable import APP_DIR
    sources = [os.path.join(APP_DIR, "assets", "fonts")]
    sources += sorted(glob.glob(os.path.join(os.path.dirname(APP_DIR), "app-*", "assets", "fonts")), reverse=True)
    for name in _UNBUNDLED_FACES:
        dest = os.path.join(target, name)
        if os.path.exists(dest):
            continue
        for folder in sources:
            src = os.path.join(folder, name)
            if os.path.isfile(src):
                try:
                    os.makedirs(target, exist_ok=True)
                    # Renamed into place so a kill mid-copy never leaves a truncated face that the
                    # exists() check above would then accept for good.
                    shutil.copyfile(src, dest + ".part")
                    os.replace(dest + ".part", dest)
                except OSError:
                    pass
                break
    return [n for n in _UNBUNDLED_FACES if not os.path.exists(os.path.join(target, n))]


def user_fonts_dir() -> str | None:
    """The data folder's fonts/, or None when this copy has no known data folder."""
    import portable
    try:
        return os.path.join(portable.data_dir(), "fonts")
    except portable.UnknownDataDirError:
        return None


def adopt_older_fonts_at_startup() -> None:
    """Run at server start, not on first use: a second update before the first comic page would
    prune the only older copy."""
    target = user_fonts_dir()
    if not target:
        return
    missing = _adopt_older_fonts(target)
    if missing:
        logging.getLogger(__name__).info(
            "Comic lettering faces not found (%s); a system face is used until they are put in %s",
            ", ".join(missing), target)


def _unbundled_face(name: str) -> str | None:
    folder = user_fonts_dir()
    path = os.path.join(folder, name) if folder else ""
    return path if path and os.path.exists(path) else None


_SYSTEM_FONT_CANDIDATES = {
    "bold": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        os.path.join(_WINDOWS_FONTS, "arialbd.ttf"),
    ],
    "regular": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        os.path.join(_WINDOWS_FONTS, "arial.ttf"),
    ],
    "handwritten": [
        os.path.join(_WINDOWS_FONTS, "comic.ttf"),  # Comic Sans MS -- present on most Windows installs
        "/System/Library/Fonts/Supplemental/Bradley Hand Bold.ttf",
    ],
}
# Tried before the system faces: the comic-lettering face, when this copy has it.
_PREFERRED_FACES = {"bold": ["AnimeAce-Bold.ttf"], "regular": ["AnimeAce-Regular.ttf"]}


def _finite(value: Any, default: float) -> float:
    """`value` as a finite number, else `default`: these arrive from a request, and "nan" or
    "inf" would otherwise raise or slip past the clamps."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


MIN_LINE_SPACING, MAX_LINE_SPACING = 0.7, 1.6


class TypesetStyle:
    """Look settings a person picks for the on-page typeset (extension popup); the
    defaults reproduce the plain render, so nothing changes until one is set."""
    ALIGNS = ("auto", "left", "center", "right")
    # Fonts a person can pick for the lettering; a face this copy does not have falls back to "default",
    # which keeps the per-bubble face choice.
    FONTS = {
        "bangers": "Bangers-Regular.ttf",
        "anime_ace": "AnimeAce-Regular.ttf",
        "wild_words": "CCWildWords-Regular.ttf",
    }
    # What every size is multiplied by (as_tall_as). Not a choice of the person's, so it stays out of an
    # instance's own values, which the extension's page cache is keyed on.
    scale = 1.0

    def __init__(self, min_font: Any = 0, stroke: bool = False, align: str = "auto",
                 erase_grow: Any = 1.0, bubble_fill: Any = 0, font: str = "default", halo: bool = True,
                 line_spacing: Any = 1.0, squeeze: bool = True):
        self.font = font if font in self.FONTS else "default"
        self.min_font = int(max(0, min(_finite(min_font, 0), 40)))
        self.erase_grow = max(1.0, min(_finite(erase_grow, 1.0), 3.0))
        self.bubble_fill = int(max(0, min(_finite(bubble_fill, 0), 100)))
        self.stroke = bool(stroke)
        self.halo = bool(halo)
        self.squeeze = bool(squeeze)
        self.align = align if align in self.ALIGNS else "auto"
        self.line_spacing = max(MIN_LINE_SPACING, min(_finite(line_spacing, 1.0), MAX_LINE_SPACING))

    def for_box(self, box: dict) -> "TypesetStyle":
        """This style with the box's own alignment, outline and line spacing over it; a box
        that sets none of them keeps the style as it is (the same object)."""
        align, outline, spacing = box.get("align"), box.get("outline"), box.get("line_spacing")
        if not (align or outline or spacing):
            return self
        copy = TypesetStyle.__new__(TypesetStyle)
        copy.__dict__.update(self.__dict__)
        if align in self.ALIGNS:
            copy.align = align
        if outline in ("on", "off"):
            copy.stroke = outline == "on"
        if spacing:
            copy.line_spacing = max(MIN_LINE_SPACING, min(_finite(spacing, 1.0), MAX_LINE_SPACING))
        return copy

    def spaced(self, line_height: float) -> int:
        """A line's pitch with the chosen line spacing applied (1.0 leaves it as it is)."""
        return max(1, round(line_height * self.line_spacing))

    def outlined(self) -> "TypesetStyle":
        """This style with the outline on, for lettering the halo sits under."""
        copy = TypesetStyle.__new__(TypesetStyle)
        copy.__dict__.update(self.__dict__, stroke=True)
        return copy

    def as_tall_as(self, wanted_face: str | None, face: str | None) -> "TypesetStyle":
        """This style for lettering in `face` whose capitals come out as tall as those of `wanted_face`:
        one font size draws them at quite different heights in different faces."""
        copy = TypesetStyle.__new__(TypesetStyle)
        copy.__dict__.update(self.__dict__, scale=_capital_height(wanted_face) / _capital_height(face))
        return copy

    def scaled(self, size: int) -> int:
        return round(size * self.scale)

    def unscaled(self, size: int) -> int:
        return round(size / self.scale)

    def font_file(self) -> str | None:
        """The chosen bundled font's path, or None to keep the usual face choice."""
        name = self.FONTS.get(self.font)
        if not name:
            return None
        path = _unbundled_face(name) or os.path.join(_BUNDLED_FONTS, name)
        return path if os.path.exists(path) else None

    def floor(self, floor: int, font_size: int) -> int:
        """`floor` raised to the chosen minimum, never above the size the fit starts at,
        or the search below would have no sizes to try."""
        return min(self.scaled(max(floor, self.min_font)), font_size)

    # Grey level of the flat paper the lettering stands on, and the outline colour the original lettering had, when
    # the caller knows them; see on_ground.
    ground_luma: float | None = None
    edge_colour: tuple | None = None

    def on_ground(self, luma: float | None, edge_colour=None) -> "TypesetStyle":
        """This style for lettering on flat ground of grey level `luma`: the outline follows the ground, not the
        fill, so the same purple gets the same outline on white paper whichever side of the fill threshold
        it falls, and lettering that already reads well is not made heavier. `edge_colour`: the colour the
        original lettering was outlined in, which the outline then keeps. None for both leaves the style as it is."""
        if not self.stroke or (luma is None and edge_colour is None):
            return self
        copy = TypesetStyle.__new__(TypesetStyle)
        copy.__dict__.update(self.__dict__, ground_luma=luma, edge_colour=tuple(edge_colour) if edge_colour else None)
        return copy

    def draw_text(self, draw, xy, text, font, fill) -> None:
        if not self.stroke:
            draw.text(xy, text, font=font, fill=fill)
            return
        # Outline in the colour that contrasts with the fill, so it reads on any balloon.
        light = sum(fill[:3]) / 3 > 127 if isinstance(fill, tuple) else False
        edge = (0, 0, 0) if light else (255, 255, 255)
        if self.ground_luma is not None:
            # On flat ground the outline is near the ground's own shade: light paper keeps a white edge, a dark
            # balloon an edge only half as bright as itself, so it cleans the letters' edge without a heavy line.
            shade = 255 if self.ground_luma >= 127 else round(self.ground_luma * 0.5)
            edge = (shade, shade, shade)
        width = max(1, round(getattr(font, "size", 14) / 14))
        if self.edge_colour is not None and _contrasts(fill, self.edge_colour):
            edge = self.edge_colour
        elif (self.edge_colour is None and self._coloured_on_paper(fill)
              and getattr(font, "size", 14) >= _WHITE_FILL_MIN_SIZE and _contrasts((255, 255, 255), fill)):
            # Coloured lettering on light paper: white letters outlined in the original's colour, a thicker edge
            # than the plain one because the outline now carries the letter shapes.
            fill, edge, width = (255, 255, 255), tuple(fill[:3]), max(2, round(getattr(font, "size", 14) / 16))
        draw.text(xy, text, font=font, fill=fill, stroke_width=width, stroke_fill=edge)

    def _coloured_on_paper(self, fill) -> bool:
        """Whether `fill` is a colour (not black, white or grey) and the ground is flat light paper: black text on
        a white balloon and white text on dark ground keep their own outline."""
        return (self.ground_luma is not None and self.ground_luma >= 127 and isinstance(fill, tuple)
                and max(fill[:3]) - min(fill[:3]) >= _COLOURED_SPREAD and _MIN_WHITE_FILL_LUMA <= sum(fill[:3]) / 3 < 200)


def _luma(colour) -> float:
    r, g, b = colour[:3]
    return 0.299 * r + 0.587 * g + 0.114 * b


def _contrasts(fill, edge) -> bool:
    """Whether letters of `fill` stay readable inside an outline of `edge`: close shades merge into one blob, so
    the line is then left with its plain outline."""
    return isinstance(fill, tuple) and abs(_luma(fill) - _luma(edge)) >= _MIN_EDGE_LUMA_GAP


_PLAIN = TypesetStyle()


@functools.lru_cache(maxsize=32)
def _capital_height(font_path: str | None) -> int:
    """How tall a face draws a capital at font size 100 (1 for a face with none, so it can divide)."""
    font = ImageFont.truetype(font_path, 100) if font_path else ImageFont.load_default(100)
    _left, top, _right, bottom = font.getbbox("H")
    return max(1, round(bottom - top))


def _find_font(font_path: str | None = None, category: str = "regular", custom_fonts: dict | None = None):
    """
    Resolution order: an explicit font_path always wins (a per-bubble
    manual override); then a custom font file uploaded for this
    category (custom_fonts: {category: path}, see the Scanlate tab's
    font upload); then this category's own system-font fallbacks; then
    "regular"'s fallbacks if the category itself has none installed
    (relevant mainly for "handwritten" -- see FONT_CATEGORIES' own note);
    None (Pillow's own last-resort bitmap font) if nothing at all is found.
    """
    if font_path and os.path.exists(font_path):
        return font_path
    custom_fonts = custom_fonts or {}
    custom = custom_fonts.get(category)
    if custom and os.path.exists(custom):
        return custom
    for categ in ([category] if category == "regular" else [category, "regular"]):
        for name in _PREFERRED_FACES.get(categ, []):
            found = _unbundled_face(name)
            if found:
                return found
        for c in _SYSTEM_FONT_CANDIDATES.get(categ, []):
            if os.path.exists(c):
                return c
    return None


# The bundled Latin fonts have no glyphs for these, so they would typeset as
# empty boxes; engines often carry them over from the Japanese.
_CJK_PUNCTUATION = str.maketrans({
    "「": '"', "」": '"', "『": '"', "』": '"', "【": "[", "】": "]",
    "～": "~", "〜": "~", "、": ",", "。": ".", "！": "!", "？": "?",
    "：": ":", "；": ";", "（": "(", "）": ")", "　": " ", "・": " ",
    # The bundled faces draw every dash but the hyphen as an empty box.
    "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-", "\u2500": "-", "\uff0d": "-",
    # An emoji heart is the plain one, which more fonts have, and an invisible selector or joiner behind it.
    "\u2764": "\u2665", "\ufe0e": None, "\ufe0f": None, "\u200d": None,
})


# Letters NFKD does not split into a base letter plus a mark.
_LATIN_EXTRAS = {"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "ß": "ss", "đ": "d", "Đ": "D", "ł": "l", "Ł": "L"}

# Marks with a meaning that would be lost if they were left out.
_MARKS_IN_ASCII = {"×": "x", "÷": "/", "•": "-", "→": "-", "←": "-", "‐": "-", "‑": "-", "⋯": "...", "°": " deg"}
_SKIN_TONES = "".join(map(chr, range(0x1F3FB, 0x1F400)))


@functools.lru_cache(maxsize=4096)
def _font_draws(font_path: str, char: str) -> bool:
    """Whether the face has a glyph for `char`; a missing one is drawn as the same empty box as an
    unassigned code point, so the two images are compared (Pillow has no cmap lookup)."""
    def ink(c):
        canvas = Image.new("L", (64, 64), 0)
        ImageDraw.Draw(canvas).text((8, 8), c, font=ImageFont.truetype(font_path, 40), fill=255)
        return canvas.tobytes()
    try:
        return ink(char) != ink("\u0378")
    except OSError:
        return True


def draws_all(text: str, font_path: str | None) -> bool:
    return not font_path or all(c.isascii() or _font_draws(font_path, c) for c in text)


def draw_safe_text(text: str, font_path: str | None) -> str:
    """`text` with each accented Latin letter the face cannot draw (the bundled comic faces have none)
    replaced by its plain letter, so "fiancé" is set as "fiance" rather than with an empty box, and
    without each decoration it cannot draw: a note, a heart, a star, an invisible space.
    Mixing in another face for one glyph would break the width measuring used to wrap."""
    if not font_path or text.isascii():
        return text
    if not _font_draws(font_path, "\u00b0"):
        text = re.sub("\u00b0(?=[CF])", "", text)
    out = []
    for c in text:
        if not c.isascii() and unicodedata.category(c)[0] in "CPS" and not _font_draws(font_path, c):
            plain = _MARKS_IN_ASCII.get(c) or unicodedata.normalize("NFKC", c)
            decoration = unicodedata.category(c) in ("So", "Cf") or c in _SKIN_TONES
            out.append(plain if plain.isascii() else "" if decoration else c)
            continue
        if c.isascii() or not 0xC0 <= ord(c) <= 0x24F or _font_draws(font_path, c):
            out.append(c)
            continue
        plain = _LATIN_EXTRAS.get(c) or "".join(
            m for m in unicodedata.normalize("NFD", c) if not unicodedata.combining(m))
        out.append(plain if plain and all(_font_draws(font_path, m) for m in plain) else c)
    return "".join(out)


# Kanji, kana and hangul that survive in the English text; the Latin fonts
# above would draw each of them as an empty box.
_CJK_CHARS = re.compile("[\u1100-\u11ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")

CJK_FONT_MISSING_NOTE = ("Some kanji in the English text were left out because no font with "
                         "Japanese characters is installed on this PC.")

_CJK_FONT_CANDIDATES = [
    os.path.join(_WINDOWS_FONTS, "YuGothM.ttc"), os.path.join(_WINDOWS_FONTS, "msgothic.ttc"),
    os.path.join(_WINDOWS_FONTS, "meiryo.ttc"), os.path.join(_WINDOWS_FONTS, "msyh.ttc"),
    os.path.join(_WINDOWS_FONTS, "malgun.ttf"), os.path.join(_WINDOWS_FONTS, "simhei.ttf"),
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


def has_cjk(text: str) -> bool:
    return bool(_CJK_CHARS.search(text))


def find_cjk_font() -> str | None:
    """A system font that covers CJK, or None. Nothing is bundled: the fonts
    that cover CJK are large and each has its own license."""
    return next((c for c in _CJK_FONT_CANDIDATES if os.path.exists(c)), None)


def _note_missing_cjk_font(notes, regions) -> None:
    if notes is not None and not find_cjk_font() and any(
            has_cjk(b["translated_text"]) for b in regions):
        notes.append(("warning", "cjk_font_missing", CJK_FONT_MISSING_NOTE))


def sample_text_style(image_path: str, box, image=None) -> dict:
    """
    Samples a text region to guess whether it needs a decorative face --
    handwritten/brush lettering versus standard print.

    Doesn't identify the actual typeface (that needs a trained classifier,
    like BalloonsTranslator's YuzuMarker.FontDetection model -- a real,
    heavier alternative not implemented here); it estimates stroke weight
    and irregularity via classical CV so the renderer can pick a closer-
    matching font CATEGORY instead of defaulting every bubble on a page
    to the same bold sans. "suggested_style" is one of FONT_CATEGORIES
    and is what the Scanlate tab auto-fills each bubble's font_category
    with at detection time -- reviewable/overridable per bubble before
    render, same hybrid-workflow pattern as bubble detection itself.
    `image`: the page already decoded, gray or BGR (see page_gray()).
    """
    import cv2
    import numpy as np

    img = page_gray(image_path, image)
    if img is None:
        return {"weight": "regular", "irregular": False, "suggested_style": "regular"}
    h, w = img.shape[:2]
    x, y = max(0, box["x"]), max(0, box["y"])
    bw, bh = min(box["w"], w - x), min(box["h"], h - y)
    if bw <= 0 or bh <= 0:
        return {"weight": "regular", "irregular": False, "suggested_style": "regular"}

    roi = img[y:y + bh, x:x + bw]
    _, binary = cv2.threshold(roi, 128, 255, cv2.THRESH_BINARY_INV)
    ink_ratio = float(binary.mean()) / 255.0

    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    heights = [cv2.boundingRect(c)[3] for c in contours if cv2.contourArea(c) > 8]
    # Print lettering has consistent glyph heights; handwriting varies.
    irregular = bool(heights) and (np.std(heights) / max(np.mean(heights), 1)) > 0.45

    return {
        "weight": "bold" if ink_ratio > 0.22 else "regular",
        "irregular": irregular,
        "ink_ratio": round(ink_ratio, 3),
        "suggested_style": ("handwritten" if irregular else
                            ("bold" if ink_ratio > 0.22 else "regular")),
    }
