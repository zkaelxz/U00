"""
scanlate.py -- hybrid manga/comic typesetting pipeline.

  1. detect_bubbles_cv(): free, local, OpenCV-only heuristic detection.
     Looks for large, mostly-uniform light-colored regions with a
     defined border -- the classic speech-bubble shape. No model
     download needed, works reasonably on typical clean scans. Misses
     irregular/borderless bubbles and dense sound-effect lettering.

  2. detect_bubbles_ml(): optional hook for a real trained detector
     (the same kind koharu/manga-image-translator use, e.g.
     ogkalu/comic-text-and-bubble-detector on Hugging Face) for
     meaningfully better accuracy. Heavier install, not run/verified in
     this environment -- wire in a real inference call here if you set
     one up locally.

  3. inpaint_region(): removes the original text from a detected box
     using OpenCV inpainting, so the translated text has a clean
     background to sit on.

  4. render_text_in_box(): auto-sizes and word-wraps translated text
     into a box using Pillow, shrinking the font until it fits.

Hybrid workflow: run detection + inpainting + auto-placement first,
then let the person review/adjust each bubble's box, font size, and
text in a table before final render -- the Scanlate page in the web app.
"""

import os
import re

import numpy as np
from memory_headroom import HeadroomError
from image_ocr.ocr import KO_HAYAI_BACKEND, RAPIDOCR_FAMILY, auto_ocr_backend, take_read_confidence

from scanlate import scanlate_censor
from scanlate.ko_name_memory import KoreanNameMemory
from scanlate.scanlate_box_merge import merge_fragment_boxes, without_same_read_twice
from scanlate.scanlate_joined_balloons import split_joined_balloons
from scanlate.scanlate_detect import BubbleModelUnavailable, detect_bubbles, detect_bubbles_cv, inset_box_for_ocr
from scanlate.scanlate_page_decode import decode_page, page_gray
from scanlate.scanlate_panels import split_webtoon_strip
from scanlate import scanlate_detect, scanlate_small_sfx, scanlate_text_gate, scanlate_tuning
from scanlate.scanlate_regions import (analyze_page_regions, detect_script_language, lettering_fill,
                              split_separate_lettering, strip_stray_sfx_mark,
                              lettering_size, reclassify_wordy_sfx, flag_katakana_effects, flag_corner_marks, is_corner_mark,
                              flag_credits_and_titles, flag_furniture_rows, flag_kana_captions, flag_kana_on_the_page,
                              flag_scattered_kana, flag_grey_stamps, flag_margin_blurbs, include_small_sfx,
                              drop_read_again_fragments,
                              region_excluded_from_auto, SHAPE_FITTED_KINDS)
from scanlate.scanlate_fonts import BALLOON_FONTS, sample_text_style
from scanlate.scanlate_translate import marks_only_english, translate_page_bubbles
from scanlate.scanlate_watermark import flag_site_marks, looks_like_site_mark, reads_as_stamp


def slice_webtoon_to_files(image_path: str, out_dir: str, target_height: int = 1600,
                           overlap: int = 100) -> list:
    """Writes each split_webtoon_strip() slice as its own PNG in
    `out_dir`; returns their paths in reading order."""
    import cv2

    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"Could not read image: {image_path}")
    paths = []
    for s in split_webtoon_strip(image_path, target_height, overlap):
        path = os.path.join(out_dir, f"slice_{s['index']:03d}.png")
        cv2.imwrite(path, img[s["y_start"]:s["y_end"]])
        paths.append(path)
    return paths


def clean_ocr_crop(crop):
    """`crop` (a PIL image) ready for OCR. A noisy scan's crop -- its paper
    varies by more than scanlate_tuning.OCR_DENOISE_MIN_NOISE gray levels --
    gets a 3 px median blur and its contrast stretched to full black and
    white: on the Scanlate bench that took PaddleOCR from 29% to 9% character
    error on scanned pages, while on clean pages the same step cost every
    backend a few points, so a clean crop is returned as it is (and only the
    backends in OCR_DENOISE_BACKENDS get it at all)."""
    try:
        import cv2
    except ImportError:
        return crop
    from PIL import Image as _PILImage
    gray = np.asarray(crop.convert("L"))
    if gray.size < 64:
        return crop
    otsu, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    paper = gray[gray > otsu]
    if paper.size < 32 or float(paper.std()) < scanlate_tuning.OCR_DENOISE_MIN_NOISE:
        return crop
    smooth = cv2.medianBlur(gray, 3)
    lo, hi = np.percentile(smooth, 2), np.percentile(smooth, 98)
    if hi - lo < 30:
        return crop
    stretched = np.clip((smooth.astype(np.float32) - lo) * 255.0 / (hi - lo), 0, 255)
    return _PILImage.fromarray(stretched.astype(np.uint8))


def _padded(box: dict, pad: int) -> dict:
    """`box` grown by `pad` px on each side; the crop is clipped to the page where it is cut."""
    if pad <= 0:
        return box
    return {"x": box["x"] - pad, "y": box["y"] - pad, "w": box["w"] + 2 * pad, "h": box["h"] + 2 * pad}


def _save_temp_png(crop) -> str:
    """The crop in a temp file the caller removes; a failed save removes it here, since the
    caller's cleanup only starts once it has the path."""
    import tempfile
    with tempfile.NamedTemporaryFile(prefix="baihe_tmp_", suffix=".png", delete=False) as tmp:
        path = tmp.name
    try:
        crop.save(path)
    except BaseException:
        os.unlink(path)
        raise
    return path


def ocr_box_region(image_path: str, box: dict, source_language: str, backend: str | None = None,
                    chinese_script: str = "simplified", tesseract_cmd: str | None = None,
                    image=None, inset: bool = False) -> str:
    """
    Crops `box` out of image_path -- Tesseract, or `inset=True`, via inset_box_for_ocr()
    (OCRing a bubble's own border can make some backends return nothing at all); other
    readers get the box plus a few pixels of margin (OCR_PAD_PX) -- and OCRs it with
    the auto-routed backend for source_language, or an explicit
    `backend` override.

    Shared by auto-detected bubbles and manual-region
    OCR: draw/type a box the auto-detector missed and run OCR on it,
    instead of requiring the translated text to be typed in by hand.

    image: the page already decoded as BGR (see decode_page()), so a page's
    bubbles share one decode; image_path is then not read.
    """
    from image_ocr import ocr as ocr_module
    from PIL import Image as _PILImage

    resolved_backend = backend or auto_ocr_backend(source_language)
    if resolved_backend == KO_HAYAI_BACKEND:
        # A box read on its own (a region the person drew) has no stamp judge to pair Hayai with.
        resolved_backend = "rapidocr"
    # Tesseract returns nothing on a bordered crop, hence the inset; the other readers took the inset's
    # cut-off edges for lettering (a third of the gate's crops lost text), so they get the box padded.
    ocr_box = inset_box_for_ocr(box) if inset or resolved_backend == "tesseract" else _padded(box, scanlate_tuning.OCR_PAD_PX)
    tmp_path = None
    if image is not None:
        x0, y0 = max(0, ocr_box["x"]), max(0, ocr_box["y"])
        region = image[y0:max(y0, ocr_box["y"] + ocr_box["h"]),
                       x0:max(x0, ocr_box["x"] + ocr_box["w"])]
        if not region.size:
            return ""
        crop = _PILImage.fromarray(np.ascontiguousarray(region[:, :, ::-1]))
        if resolved_backend in scanlate_tuning.OCR_DENOISE_BACKENDS:
            crop = clean_ocr_crop(crop)
        tmp_path = _save_temp_png(crop)
    else:
        with _PILImage.open(image_path) as img:
            crop = img.crop((max(0, ocr_box["x"]), max(0, ocr_box["y"]),
                              ocr_box["x"] + ocr_box["w"], ocr_box["y"] + ocr_box["h"]))
            if resolved_backend in scanlate_tuning.OCR_DENOISE_BACKENDS:
                crop = clean_ocr_crop(crop)
            tmp_path = _save_temp_png(crop)
    try:
        return ocr_module.extract_text_from_images(
            [tmp_path], backend=resolved_backend, source_language=source_language,
            chinese_script=chinese_script, tesseract_cmd=tesseract_cmd,
            **({"vertical": True} if box.get("orientation") == "vertical" else {})).strip()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


# ---------------------------------------------------------------------------
# Bulk find-and-replace across a drama's saved bubble text
# ---------------------------------------------------------------------------

def bulk_find_replace_preview(items: list, find: str, replace: str, text_field: str = "translated_text",
                               case_sensitive: bool = False, use_regex: bool = False,
                               whole_word: bool = False) -> list:
    """
    Previews a bulk find-and-replace across an already-translated
    project's text before anything is applied -- same "don't silently
    overwrite" pattern used everywhere else in this app. Distinct from
    the glossary (shapes *future* translations) and translation memory
    (*suggests* reuse going forward): this retroactively corrects text
    already saved across many rows at once (a name translated
    inconsistently before a glossary entry existed, a typo that repeats).

    items: dicts carrying whatever identifying fields the caller needs
    (Scanlate: "id"/"page_idx" from db.list_bubbles_for_drama(); the
    novel/workspace lines: "idx", or "id" once Line rows are
    saved) plus text_field itself -- "translated_text" for a Scanlate
    bubble (the default, unchanged from before this parameter existed),
    "en" for a drama's translated lines. Returns only the items that
    actually change, each as the original dict plus "old_text"/"new_text".
    whole_word leaves out a match that starts or ends inside a longer word
    ("he" in "The").
    Nothing here touches the database -- the caller applies each match
    (by whichever id field it needs) only after the person reviews this
    list.
    """
    import re

    if not find:
        return []
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = find if use_regex else re.escape(find)
    if whole_word:
        # Not between two word characters. Unlike \b, this lets text that itself starts or
        # ends with punctuation ("Mr.") match next to a space.
        edge = r"(?!(?<=\w)\w)"
        pattern = f"{edge}(?:{pattern}){edge}"
    try:
        compiled = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"Invalid find pattern: {exc}") from exc

    matches = []
    for item in items:
        old_text = item.get(text_field) or ""
        if not compiled.search(old_text):
            continue
        new_text = compiled.sub(replace, old_text)
        if new_text != old_text:
            match = dict(item)
            match["old_text"] = old_text
            match["new_text"] = new_text
            matches.append(match)
    return matches


# The Korean recognizer knows Hangul alone: a Japanese title on a cover reads as "3<3", and a
# site stamp's address as nothing, so neither is translated nor recognised as a stamp.
_HANGUL = re.compile(r"[\uac00-\ud7af]")
# Kana and kanji, without the long-vowel bar and middle dot that dashes and dots read as.
_KANA_OR_HAN = re.compile(r"[\u3040-\u30fa\u30fd-\u30ff\u4e00-\u9fff]")
# A read that is mostly Latin letters is English lettering or an address the Korean recognizer
# already reads, so asking the other recognizer would only repeat it. Three letters, because
# strokes of kana read as "ll" or "rn".
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_MIN_LATIN_LETTERS = 3


def _reads_as_latin(text: str) -> bool:
    letters = len(_LATIN_LETTER.findall(text))
    return letters >= _MIN_LATIN_LETTERS and letters * 2 >= len("".join(text.split()))


# One kana or kanji, or one repeated (a rule line read as 一一), is as likely a misread stroke
# ("•" read as 二) as lettering.
_MIN_OTHER_SCRIPT_CHARS = 2
# A stamp's small print is only read once enlarged.
_REREAD_ENLARGE_BELOW_PX = 120


def _read_without_hangul(page, box: dict):
    """(text, confidence) of the Chinese/Japanese recognizer's read of `box` on a Korean page,
    which also reads Latin addresses, when that is lettering or a site's stamp; else None. A
    second engine the PC has no room for leaves the Korean read as it is."""
    import cv2
    from image_ocr import ocr as ocr_module
    from image_ocr import ocr_worker
    # The whole box, not the inset one the Korean read used: a stamp the detector boxed only in
    # part loses its address to the inset.
    crop = page[max(0, box["y"]):box["y"] + box["h"], max(0, box["x"]):box["x"] + box["w"]]
    if not crop.size:
        return None
    if min(crop.shape[:2]) < _REREAD_ENLARGE_BELOW_PX:
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    try:
        # The Korean reads of this page keep the GPU engine; a read for the Chinese/Japanese
        # set there would swap it out and back for every box.
        with ocr_worker.cpu_only():
            lines = ocr_module.rapidocr_lines(np.ascontiguousarray(crop), "ja")
    except Exception:
        return None
    if not lines:
        return None
    columns = sum(h > w for _t, _c, (_x, _y, w, h) in lines) * 2 > len(lines)
    # Vertical Japanese is read in columns from the right.
    lines.sort(key=(lambda line: -line[2][0]) if columns else (lambda line: (line[2][1], line[2][0])))
    other = "\n".join(text for text, _c, _b in lines)
    if len(set(_KANA_OR_HAN.findall(other))) < _MIN_OTHER_SCRIPT_CHARS and not looks_like_site_mark(other):
        return None
    return other, sum(conf for _t, conf, _b in lines) / len(lines)


def _hangul_fallback_read(text: str, box: dict, source_language: str, kwargs: dict, other_script: bool = True):
    """(text, confidence) from the other recognizer when the Korean one read no Hangul, else None.
    The same fallback runs on the inset re-read, since that is where a faint site address
    ("NEWTOKI468") turns up that the Korean recognizer cannot read."""
    page = kwargs.get("image")
    if (other_script and source_language == "ko" and page is not None and not _HANGUL.search(text)
            and not _reads_as_latin(text)
            and (kwargs.get("backend") or auto_ocr_backend(source_language)) in RAPIDOCR_FAMILY):
        return _read_without_hangul(page, box)
    return None


def _ocr_scored(image_path: str, box: dict, source_language: str, **kwargs) -> str:
    """ocr_box_region() that also records the read's confidence on the box, None when the
    backend gives none, so a later step can tell which text deserves a second look."""
    name_memory = kwargs.pop("name_memory", None)
    # Only the small-sound-word pass turns it off: it keeps a read only when it is pure Hangul, which
    # the other recognizer's text never is, and each second read of a drawing costs about a second.
    # The one exception, a read it would keep, is handled below.
    other_script = kwargs.pop("other_script", True)
    if source_language == "ko" and (kwargs.get("backend") or auto_ocr_backend(source_language)) == KO_HAYAI_BACKEND:
        return _korean_balloon_read(image_path, box, kwargs, name_memory, other_script)
    take_read_confidence()
    text = ocr_box_region(image_path, box, source_language, **kwargs)
    box["ocr_confidence"] = take_read_confidence()
    other = _hangul_fallback_read(text, box, source_language, kwargs, other_script)
    if other is not None:
        text, box["ocr_confidence"] = other
    # A padded read that would be kept as a sound word (short pure Hangul, sure enough) still gets the
    # inset re-read's other-script check: a stamp or an empty inset read is what drops it.
    keeps = (scanlate_small_sfx._is_short_hangul(text)
             and (box.get("ocr_confidence") or 0) >= scanlate_small_sfx.MIN_READ_CONFIDENCE)
    return _keep_watermark_reading(image_path, box, source_language, text, kwargs, other_script or keeps)


def _korean_balloon_read(image_path: str, box: dict, kwargs: dict, name_memory: KoreanNameMemory | None = None,
                         other_script: bool = True) -> str:
    """Hayai OCR's wording for an ordinary Korean box; RapidOCR's read, confidence and stamp rules stay for
    everything else. On 145 real boxes Hayai got 118 right and RapidOCR 112, keeping word spaces RapidOCR
    drops, but it writes a stray kana or dot on a box with no text and garbles watermarks, and it reports no
    confidence, which the re-read rules need. So its text is used only when it holds Hangul and RapidOCR did not
    read a stamp, Latin lettering or another script; a box RapidOCR finds empty takes Hayai's read only when that
    has Hangul, which also drops the stray marks. Hayai spells an invented name as a common word (a name read as a similar-looking word),
    so `name_memory` puts RapidOCR's syllable back where an earlier box of the run backs it."""
    rapid = _ocr_scored(image_path, box, "ko", **{**kwargs, "backend": "rapidocr", "other_script": other_script})
    try:
        hayai = ocr_box_region(image_path, box, "ko", **{**kwargs, "backend": "hayai_ocr"}).strip()
    except HeadroomError:
        raise
    except Exception:
        return rapid  # Hayai not downloadable or not loadable: the page is read as it was before Hayai
    if not _HANGUL.search(hayai) or reads_as_stamp(rapid) or (rapid.strip() and not _HANGUL.search(rapid)):
        return rapid
    return name_memory.correct(hayai, rapid) if name_memory is not None else hayai


def _keep_watermark_reading(image_path: str, box: dict, source_language: str, text: str, kwargs: dict,
                            other_script: bool = True) -> str:
    """The padded read of `box`, unless the old inset read says it is a site watermark. The pad
    garbled faint watermarks (the site-mark rule then missed them) and made a grey stamp read
    something where the inset read nothing (the grey-stamp rule then missed it). Only a low
    confidence read is checked again, so most boxes cost no second read."""
    conf = box.get("ocr_confidence")
    # No confidence (a reader that gives none) or Tesseract (always inset) means nothing to compare.
    # Korean only: the watermarks that need it are the Korean sites'; ja and zh read as before.
    if (source_language != "ko" or not text.strip() or conf is None
            or conf >= scanlate_tuning.OCR_WATERMARK_RECHECK_CONF
            or (kwargs.get("backend") or auto_ocr_backend(source_language)) == "tesseract"):
        return text
    take_read_confidence()
    try:
        inset_text = ocr_box_region(image_path, box, source_language, inset=True, **kwargs)
    except HeadroomError:
        raise
    except Exception:
        box["ocr_confidence"] = conf
        return text  # the padded read is already good enough to keep if the check can't run
    inset_conf = take_read_confidence()
    other = _hangul_fallback_read(inset_text, box, source_language, kwargs, other_script)
    if other is not None:
        inset_text, inset_conf = other
    t = scanlate_tuning
    floor, light = box.get("ink_floor"), box.get("light_share")
    could_be_grey_stamp = (floor is not None and light is not None and box.get("kind_rule") != "detector"
                           and light >= t.CLASSIFY_MIN_LIGHT_SHARE and floor >= t.STAMP_MIN_INK_FLOOR)
    if reads_as_stamp(inset_text):
        box["ocr_confidence"] = inset_conf
        return inset_text
    if could_be_grey_stamp and not inset_text.strip():
        box["ocr_confidence"] = None
        return ""
    box["ocr_confidence"] = conf
    return text


def _post_classify_flags(bubbles: list, source_language: str, notes: list, gray=None) -> None:
    reclassify_wordy_sfx(bubbles)
    _adjust_voice_hints(bubbles)
    flag_katakana_effects(bubbles)
    if drop_read_again_fragments(bubbles):
        for order, b in enumerate(bubbles):
            b["reading_order"] = order
    flag_furniture_rows(bubbles)
    if gray is not None:
        flag_kana_on_the_page([b for b in bubbles if not is_corner_mark(b, gray.shape[1], gray.shape[0])],
                              gray.shape[0] * gray.shape[1])
        flag_scattered_kana(bubbles, gray)
        include_small_sfx(bubbles, gray.shape[0] * gray.shape[1])
        flag_corner_marks(bubbles, gray.shape[1], gray.shape[0])
    flag_site_marks(bubbles)
    flag_grey_stamps(bubbles)
    english_flagged = flag_english_text(bubbles, source_language)
    flag_bare_numbers(bubbles, source_language)
    flag_marks_only_guesses(bubbles)
    _flag_already_english_page(bubbles, english_flagged, notes)
    _note_skipped_sfx(bubbles, notes)
    _warn_ambiguous_sfx(bubbles, notes)


def detect_and_ocr_page(image_path: str, source_language: str, detect_backend: str = "auto",
                        hf_token: str | None = None, ocr_backend: str | None = None,
                        tesseract_cmd: str | None = None,
                        page_id: int | None = None, art_captions: bool = False,
                        art_captions_max_regions: int | None = None, art_caption_stamps: bool = True,
                        right_to_left: bool | None = None, small_sound_words: bool = False, name_memory: KoreanNameMemory | None = None):
    """Detect -> structure (analyze_page_regions) -> OCR -> font-style
    sample for one page. Shared by the single-page Detect button and the
    run service's per-page loop, so both do exactly the same thing per page.

    Returns (bubbles, notes): bubbles are TextRegion.to_bubble() dicts with
    source_text filled in and translated_text left empty for the translate
    step; notes are (level, message) pairs -- "warning" when the ML
    detector fell back to the heuristic, "error" when nothing was found --
    for the caller to show.

    detect_backend "koharu" reads the page with the Koharu high-res detector
    (scanlate_koharu), and with "auto" when it can't run, after a note.

    small_sound_words: Korean only; also read the small and medium sound words the finder scores under
    its bar (scanlate_small_sfx) and return them as regions of kind "caption".

    art_captions: also find lettering drawn straight onto the artwork (see
    scanlate_art_text), which the bubble detector never sees, and return it as
    regions of kind "caption" after the bubbles; a page with more bubbles than
    `art_captions_max_regions` skips it; `art_caption_stamps=False` skips its Paddle stamp search.

    The page is decoded once (decode_page()) and that array shared by every
    step, instead of each step and each bubble reading the file again."""
    notes = []
    try:
        page = decode_page(image_path)
    except ValueError:
        # Each step then reads the file itself, so an unreadable page fails
        # (or falls back) exactly where and how it did before.
        page = None
    gray = page_gray(image_path, page) if page is not None else None
    boxes = _detected_boxes(image_path, detect_backend, hf_token, page, notes)
    boxes = merge_fragment_boxes(boxes + _layout_addon_boxes(page, boxes, source_language, detect_backend), gray)
    boxes = split_joined_balloons(boxes, gray)
    boxes, split_parts = _split_frames(boxes, gray)
    boxes = _without_censored(page, boxes, notes)

    captions = None
    if not boxes:
        # A page of lettering on the art alone is not "no bubbles found".
        if art_captions:
            captions = _art_caption_regions(image_path, source_language, [], page, notes,
                                               ocr_backend, art_caption_stamps)
        if not captions:
            _note_no_bubbles(image_path, page, notes)
            return [], notes

    bubbles = []
    ocr_failed = left_out = 0
    for region in analyze_page_regions(image_path, boxes, source_language, page_id=page_id,
                                       image=page, right_to_left=right_to_left):
        b = region.to_bubble()
        if gray is not None and scanlate_text_gate.is_wrong_guess(gray, b):
            left_out += 1
            continue
        # ocr_box_region() pads or insets the box as the reader needs.
        try:
            b["source_text"] = _ocr_scored(
                image_path, b, source_language, backend=ocr_backend,
                tesseract_cmd=tesseract_cmd,
                image=page, name_memory=name_memory)
        except HeadroomError:
            raise  # blank text would hide the refusal
        except Exception:
            b["source_text"] = ""
            ocr_failed += 1
        if _is_thought_dots(b["source_text"], source_language):
            continue
        # A block cut out of a frame that reads as nothing is a curl of its
        # ornament, not lettering; it would only be an empty row to review.
        if (b["x"], b["y"], b["w"], b["h"]) in split_parts and not b["source_text"].strip():
            continue
        b["source_text"] = strip_stray_sfx_mark(b["source_text"], b.get("kind"))
        b["language"] = detect_script_language(b["source_text"], b["language"])
        _guess_style(image_path, b, gray)
        b.update(translated_text="", font_size=suggest_font_size(gray, b), skip=bool(b.get("skip")),
                 include_sfx=False)
        bubbles.append(b)
    bubbles = _in_reading_order(bubbles)
    _note_left_out(notes, left_out)
    _post_classify_flags(bubbles, source_language, notes, gray)
    if art_captions and _within_caption_limit(_balloons_with_lines(bubbles), art_captions_max_regions):
        bubbles = with_captions(bubbles, captions if captions is not None else _art_caption_regions(
            image_path, source_language, bubbles, page, notes, ocr_backend, art_caption_stamps))
    bubbles = (_with_small_sound_words(image_path, page, bubbles, boxes, ocr_backend, tesseract_cmd)
               if small_sound_words and source_language == "ko" and detect_backend != "koharu" else bubbles)
    # After the captions on the art joined: titles are mostly read there.
    _leave_credits_and_titles(bubbles, source_language, gray, notes)
    if ocr_failed:
        # Fixed text: the exception may carry a model path, and the caller
        # needs "OCR broke" kept apart from "the bubble holds no text".
        notes.append(("error", f"OCR failed on {ocr_failed} of {len(bubbles)} regions. Check "
                               "that the OCR backend is installed (Diagnostics)."))
    return bubbles, notes


def _in_reading_order(bubbles: list) -> list:
    """The read regions, each caption once, numbered in the order they were found."""
    bubbles = without_same_read_twice(bubbles)
    for order, b in enumerate(bubbles):
        b["reading_order"] = order
    return bubbles


def _detected_boxes(image_path: str, detect_backend: str, hf_token, page, notes: list) -> list:
    """The detector's boxes for the page; a detector that can't run leaves a note and the next
    one reads it: Koharu, then the live "auto" choice, then the OpenCV heuristic."""
    if detect_backend == "koharu":
        from scanlate import scanlate_koharu
        boxes = scanlate_koharu.detect_boxes(page, notes)
        if boxes is not None:
            return boxes
        detect_backend = "auto"
    try:
        return detect_bubbles(image_path, backend=detect_backend, hf_token=hf_token, image=page)
    except BubbleModelUnavailable as exc:
        notes.append(("warning", str(exc)))
        return detect_bubbles_cv(image_path, image=page)


def _layout_addon_boxes(page, boxes: list, source_language: str, detect_backend: str) -> list:
    """The layout add-on's extra lettering boxes on a Korean or Chinese page read with the automatic or ML detector choice (also when that falls back to OpenCV),
    where the owner's side-by-side test preferred it; Japanese pages read worse with it (it lettered
    background text), and a run that picked a detector by hand is left as picked."""
    if source_language not in ("ko", "zh") or detect_backend not in ("auto", "ml"):
        return []
    from scanlate import scanlate_layout_addon
    return scanlate_layout_addon.extra_boxes(page, boxes)


BALLOON_KINDS = SHAPE_FITTED_KINDS + ("narration",)


_VOICE_WHISPER_RATIO = 0.6
_VOICE_SHOUT_RATIO = 1.6


def _adjust_voice_hints(bubbles: list) -> None:
    """Balloons whose source lettering is much smaller or larger than the page
    median get a lighter or heavier face: a whisper uses regular, a shout uses
    bold (kept as-is since bold is the default for balloons)."""
    sizes = [b["font_size"] for b in bubbles
             if (b.get("kind") or "bubble") in BALLOON_KINDS and b.get("font_size")]
    if len(sizes) < 3:
        return
    median = sorted(sizes)[len(sizes) // 2]
    if median < 1:
        return
    for b in bubbles:
        if (b.get("kind") or "bubble") not in BALLOON_KINDS:
            continue
        fs = b.get("font_size") or 0
        if fs and fs / median <= _VOICE_WHISPER_RATIO:
            b["font_category"] = "regular"


def _font_category(region: dict, style: dict) -> str:
    return BALLOON_FONTS.get(region.get("kind", "")) or style["suggested_style"]


# The small circles that trail a thought balloon's tail are read as the letters
# o and O or the digit 0; a script that has none of them in its lettering has
# no text there to translate.
_THOUGHT_DOTS = re.compile(r"[oO0°○◦.·・\s]+")


_SOURCE_SCRIPT = re.compile("[\u1100-\u11ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_ENGLISH_MIN_LETTERS = 4


def _within_caption_limit(region_count: int, limit: int | None) -> bool:
    return limit is None or region_count <= limit


def _balloons_with_lines(regions: list) -> int:
    """How many regions are balloons holding at least two letters. A title drawn on the art
    comes back from the detector as a scatter of one-glyph balloons and signs; counted as
    balloons they put a title page over the caption limit, so the caption that joins the
    title was never read and each glyph was translated alone."""
    return sum(1 for r in regions if (r.get("kind") or "bubble") in SHAPE_FITTED_KINDS
               and sum(c.isalpha() for c in r.get("source_text") or "") >= 2)


def flag_english_text(regions: list, source_language: str) -> int:
    """Sets skip on a region of a Chinese, Japanese or Korean page whose text has
    no source-script character and at least a few Latin letters: it is already
    English (a shirt's "SCHOOL CHILD" in the art), and translating it only
    painted a blur over the drawing. Returns how many it flagged."""
    if source_language not in ("ja", "zh", "ko"):
        return 0
    flagged = 0
    for region in regions:
        text = region.get("source_text") or ""
        if (not region.get("skip") and not _SOURCE_SCRIPT.search(text)
                and sum(c.isascii() and c.isalpha() for c in text) >= _ENGLISH_MIN_LETTERS):
            region["skip"] = True
            flagged += 1
    return flagged


_BARE_NUMBER = re.compile(r"(?=.*[0-9０-９])[0-9０-９\s.,:;!?！？…%％/\-–—]+")


def flag_marks_only_guesses(regions: list) -> int:
    """Sets skip on a light area that only looks like a balloon and that OCR read nothing but marks in
    ("...", "♪"). The marks read the same in English, and "..." is what OCR makes of a small drawing,
    whose face was then painted out. Returns how many it flagged."""
    flagged = 0
    for region in regions:
        if not region.get("skip") and region.get("kind_rule") == "light" \
                and marks_only_english(region.get("source_text") or ""):
            region["skip"] = True
            flagged += 1
    return flagged


def flag_bare_numbers(regions: list, source_language: str) -> int:
    """Sets skip on a region whose whole text is a number. It reads the same in
    English, so translating it changes nothing, and OCR of a face or a pattern in
    the art ("610" over a character's face) gave such a number its own region that
    was then painted over the drawing. Returns how many it flagged."""
    if source_language not in ("ja", "zh", "ko"):
        return 0
    flagged = 0
    for region in regions:
        if not region.get("skip") and _BARE_NUMBER.fullmatch((region.get("source_text") or "").strip()):
            region["skip"] = True
            flagged += 1
    return flagged


_ENGLISH_PAGE_THRESHOLD = 0.7


def _flag_already_english_page(regions: list, english_flagged: int, notes: list) -> bool:
    """When >70% of a CJK page's non-SFX regions were flagged as already-English
    by flag_english_text, the image is likely a rendered output or wrong-language
    grab.  Emits a warning note so the person can review."""
    non_sfx = sum(1 for r in regions if (r.get("kind") or "bubble") != "sfx")
    if non_sfx < 3 or english_flagged < 1:
        return False
    if english_flagged / non_sfx >= _ENGLISH_PAGE_THRESHOLD:
        notes.append(("warning", f"{english_flagged} of {non_sfx} regions are already "
                                 "English — the page may be a rendered copy or wrong language."))
        return True
    return False


def _split_frames(boxes: list, gray) -> tuple:
    """`boxes` with each large one cut into its blocks of lettering, and the set
    of (x, y, w, h) of the blocks that came from a cut."""
    split_parts = set()
    if gray is None:
        return boxes, split_parts
    pieces = []
    for box in boxes:
        parts = split_separate_lettering(gray, box)
        if len(parts) > 1:
            split_parts.update((p["x"], p["y"], p["w"], p["h"]) for p in parts)
        pieces.extend(parts)
    return pieces, split_parts


def _without_censored(page, boxes: list, notes: list) -> list:
    """`boxes` less those on a censor bar or a mosaic, which the detector takes for lettering."""
    if page is None or not boxes:
        return boxes
    censored = scanlate_censor.Protected(page, boxes)
    kept = [b for b in boxes if not censored.covers(b)]
    left = len(boxes) - len(kept)
    if left:
        notes.append(("info", "Left 1 censored area alone." if left == 1 else f"Left {left} censored areas alone."))
    return kept


def _guess_style(image_path: str, b: dict, gray) -> None:
    """Classical-CV style guess (see sample_text_style()), reviewable per bubble before render."""
    style = sample_text_style(image_path, b, image=gray)
    b["font_category"] = _font_category(b, style)
    b["ink_ratio"] = style.get("ink_ratio")
    b["irregular"] = style.get("irregular")


def _is_thought_dots(text: str, source_language: str) -> bool:
    text = text.strip()
    return (source_language in ("ja", "zh", "ko") and bool(text)
            and any(c in "oO0" for c in text) and bool(_THOUGHT_DOTS.fullmatch(text)))


def _is_short_word(text) -> bool:
    return 0 < len(re.findall(r"[\uac00-\ud7a3]", text or "")) <= scanlate_tuning.SHORT_SOUND_WORD_LETTERS


def suggest_font_size(gray, region: dict, measured: float | None = None) -> int:
    """The size the English starts at for a region: its source lettering's
    size scaled by scanlate_tuning.TYPESET_FONT_PER_SOURCE_PX, within
    TYPESET_START_MIN_PX..TYPESET_START_MAX_PX; the render then shrinks it to fit
    the balloon. Short lettering in a much larger balloon starts bigger (up to
    TYPESET_GROW_MAX), because the render only ever shrinks and would otherwise
    leave a few small words floating in the balloon.
    When no lettering is measurable (pale ink that the dark-ink threshold
    misses, say), the default grows with the box's short side, so a large
    balloon is not left with one small line of English."""
    t = scanlate_tuning
    size = measured or (lettering_size(gray, region, region.get("orientation")) if gray is not None else None)
    if not size:
        by_box = round(min(region["w"], region["h"]) * t.TYPESET_UNMEASURED_PER_BOX_SIDE)
        return int(min(max(t.TYPESET_DEFAULT_FONT_PX, by_box), t.TYPESET_START_MAX_PX))
    ko = region.get("language") == "ko"
    size *= t.TYPESET_KO_FONT_PER_SOURCE_PX if ko else t.TYPESET_FONT_PER_SOURCE_PX
    ceiling = t.TYPESET_START_MAX_PX
    if ko:
        # Korean lettering is small in a big balloon, so growing into the free area
        # puts English far above the original; keep it near the source and in scale
        # with the balloon.
        ceiling = min(ceiling, round(min(region["w"], region["h"]) * t.TYPESET_KO_MAX_PER_BOX_SIDE))
        if region.get("kind_rule") == "light" and _is_short_word(region.get("source_text")):
            # A sound word drawn on the art: its box is tight round big letters, so the balloon scale above would
            # start its English far below the lettering it stands for.
            ceiling = max(ceiling, min(round(size), t.TYPESET_START_MAX_PX))
    else:
        fill = lettering_fill(gray, region)
        if fill and fill < t.TYPESET_GROW_BELOW_FILL:
            # Linear size grows with the square root of the free area.
            size *= min(t.TYPESET_GROW_MAX, (t.TYPESET_GROW_BELOW_FILL / fill) ** 0.5)
    return int(min(max(round(size), t.TYPESET_START_MIN_PX), max(ceiling, t.TYPESET_START_MIN_PX)))


def _note_skipped_sfx(bubbles: list, notes: list) -> None:
    """Says how many sound effects the page leaves as they are, so a page whose
    big lettering was not translated does not look like a missed detection."""
    skipped = sum(1 for b in bubbles if region_excluded_from_auto(b))
    if skipped:
        notes.append(("info", "1 sound-effect region left as it is." if skipped == 1
                      else f"{skipped} sound-effect regions left as they are."))


def _leave_credits_and_titles(bubbles: list, source_language: str, gray, notes: list) -> None:
    left = flag_credits_and_titles(bubbles, gray.shape[1] if gray is not None else 0)
    # Japanese only: a webtoon also has a white margin all the way down, with story text in it.
    if source_language == "ja" and gray is not None:
        left += flag_margin_blurbs(bubbles, gray)
    if left:
        notes.append(("info", "1 title, credit or ad left as drawn." if left == 1
                      else f"{left} titles, credits or ads left as drawn."))


def _warn_ambiguous_sfx(bubbles: list, notes: list) -> None:
    """Warns when an SFX region's text reads like a sentence: the classifier may
    have mistaken dark-background dialogue for a sound effect."""
    from scanlate import scanlate_render
    from scanlate.scanlate_regions import (
        _reads_as_japanese_sentence, _reads_as_korean_sentence, _reads_as_chinese_sentence,
    )
    for b in bubbles:
        if b.get("kind") != "sfx" or b.get("include_sfx"):
            continue
        conf = b.get("kind_confidence")
        text = (b.get("source_text") or "").strip()
        if conf is not None and conf < 0.5 and text and (
                _reads_as_japanese_sentence(text) or _reads_as_korean_sentence(text)
                or _reads_as_chinese_sentence(text)):
            notes.append(("warning", f"{scanlate_render.region_name(b)} may be dialogue "
                                     "classified as SFX — review it."))


def _note_no_bubbles(image_path: str, page, notes: list) -> None:
    _, rejected = detect_bubbles_cv(image_path, debug=True, image=page)
    reasons = {}
    for r in rejected:
        reasons[r[4]] = reasons.get(r[4], 0) + 1
    top = sorted(reasons.items(), key=lambda x: -x[1])[:3]
    detail = (" Skipped: " + ", ".join(f"{n} {why}" for why, n in top) + ".") if top else ""
    # A warning, not an error: covers and splash art legitimately have no bubbles.
    notes.append(("warning",
        "No bubbles found on this page. That is normal for covers and splash art; "
        "otherwise try the ML detector (Advanced) or add boxes by hand." + detail))


# Share of a region's area inside an art caption from which it is a piece of
# that caption, not lettering of its own.
_CAPTION_PART_SHARE = 0.6


def drop_parts_of_captions(regions: list, captions: list) -> list:
    """`regions` without the ones that are pieces of an art caption. The bubble
    detector can cut a large glowing caption into sign or sfx fragments; each
    line then sits less than half inside any one fragment, so the caption is
    found as well, and the fragments' English was set on top of the caption's.
    A balloon stays unless it is a box on the caption's own lettering (its text
    is part of the caption's): a title logo's single glyph gets boxed as a
    balloon, and lettering both would put English twice over the title."""
    from scanlate.scanlate_art_text import _overlap

    def inside(region, caption):
        return _overlap(region, caption) >= _CAPTION_PART_SHARE

    def is_caption_lettering(region, caption):
        # Letters only: OCR adds a stray digit or mark to a lone glyph ("的\n7").
        letters = [c for c in (region.get("source_text") or "") if c.isalpha()]
        return bool(letters) and all(c in (caption.get("source_text") or "") for c in letters)

    def on_caption_lines(region, caption):
        # A glyph cut out of a stylised title is often misread (察 as 祭, or manga-ocr's
        # "そんな"), so its text can't show it belongs; its place on the caption's own lines
        # can. A real balloon's lines were left out of the caption, so it is never on them.
        area = float(region["w"] * region["h"]) or 1.0
        covered = sum(_overlap(region, line) * area for line in caption.get("line_boxes") or ())
        return covered / area >= _CAPTION_PART_SHARE

    return [r for r in regions
            if not any(inside(r, c) and (r.get("kind") not in SHAPE_FITTED_KINDS
                                         or is_caption_lettering(r, c) or on_caption_lines(r, c))
                       for c in captions)]


def with_captions(regions: list, captions: list) -> list:
    """`regions` without the pieces of `captions`, then the captions, renumbered
    in that reading order."""
    joined = drop_parts_of_captions(regions, captions) + captions
    # Captions join after the page's own regions were checked, so a site's stamp read as a caption would
    # otherwise be translated and lettered over its Korean instead of being skipped and painted out.
    flag_site_marks(joined)
    for caption in captions:
        caption.pop("line_boxes", None)
    for order, region in enumerate(joined):
        region["reading_order"] = order
    return joined


def caption_line_backend(source_language: str, ocr_backend: str):
    """The backend that reads the page's lines for the captions on the art: the page's own
    when it reads whole lines, else RapidOCR when its page models are on disk (a Japanese
    page's balloons are read with manga-ocr, which reads one box at a time, so its titles
    were never read), else None."""
    if ocr_backend in RAPIDOCR_FAMILY or ocr_backend == "paddle":
        return "rapidocr" if ocr_backend in RAPIDOCR_FAMILY else ocr_backend
    from image_ocr import ocr
    on_disk = all(os.path.isfile(ocr.rapidocr_model_path(spec))
                  for spec in (ocr.RAPIDOCR_MEDIUM_DET_MODEL, ocr.RAPIDOCR_MEDIUM_REC_MODEL))
    return "rapidocr" if source_language != "ko" and on_disk else None


def _note_left_out(notes: list, left_out: int) -> None:
    if left_out:
        notes.append(("info", "Left out 1 area that does not look like text." if left_out == 1
                      else f"Left out {left_out} areas that do not look like text."))


def _with_small_sound_words(image_path: str, page, bubbles: list, boxes: list, ocr_backend: str | None,
                            tesseract_cmd: str | None) -> list:
    """Caption regions for the small and medium sound words the finder scores under its bar. A second,
    low-score finder run; any failure of it leaves the page as the normal read made it."""
    # Without the model the normal read fell back to the heuristic finder; retrying a failed load on every page
    # would only repeat it.
    if page is None or not scanlate_detect.bubble_ml_weights_cached():
        return bubbles
    try:
        found = scanlate_detect.detect_bubbles_ml(
            image_path, confidence=scanlate_small_sfx.LOW_CONFIDENCE, image=page)
    except HeadroomError:
        raise
    except Exception:
        return bubbles
    words = scanlate_small_sfx.small_sound_word_regions(
        page, found, bubbles + boxes,
        lambda box: _ocr_scored(image_path, box, "ko", backend=ocr_backend,
                                tesseract_cmd=tesseract_cmd, image=page, other_script=False))
    if not words:
        return bubbles
    return with_captions(bubbles, [_sound_word_caption(w, len(bubbles) + i) for i, w in enumerate(words)])


def _sound_word_caption(word: dict, order: int) -> dict:
    return {"x": word["x"], "y": word["y"], "w": word["w"], "h": word["h"], "reading_order": order,
            "language": "ko", "confidence": None,
            "orientation": "vertical" if word["h"] > 1.4 * word["w"] else "horizontal",
            "panel_id": None, "kind": "caption", "kind_confidence": 0.5,
            "source_text": word["source_text"], "ocr_confidence": word["ocr_confidence"],
            "line_boxes": [], "font_category": "bold", "ink_ratio": None, "irregular": None,
            "translated_text": "", "font_size": 18, "skip": False, "include_sfx": False}


def _art_caption_regions(image_path: str, source_language: str, bubbles: list, page,
                         notes: list, ocr_backend: str | None = None,
                         find_stamps: bool = True) -> list:
    """Regions (kind "caption") for lettering on the artwork that no bubble
    covers, with the OCR detector's own text. Appended after the bubbles in
    reading order. A failure leaves the page with its bubbles and a note."""
    from scanlate import scanlate_art_text
    first = caption_line_backend(source_language,
                                 ocr_backend or auto_ocr_backend(source_language)) or "paddle"
    # A PC without the first reader (PaddleOCR is a separate install) must not lose the page's
    # captions without a word: the other reader gets a turn, but RapidOCR only with its models
    # already on disk, so a run never starts a download.
    second = "paddle" if first == "rapidocr" else caption_line_backend(source_language, "manga_ocr")
    found, failures = None, []
    for backend in (first, second):
        if backend is None:
            continue
        try:
            found = scanlate_art_text.find_art_captions(image_path, source_language, bubbles,
                                                        image=page, backend=backend,
                                                        find_stamps=find_stamps)
            break
        except HeadroomError:
            raise
        except Exception as exc:
            failures.append(exc)
    if found is None:
        reason = ("no reader for them is installed (RapidOCR's models or PaddleOCR; see Diagnostics)"
                  if all(isinstance(f, ImportError) for f in failures) else type(failures[-1]).__name__)
        notes.append(("warning", f"Captions on the art could not be read ({reason}); "
                                 f"the bubbles were still translated."))
        return []
    regions = []
    for i, c in enumerate(found):
        regions.append({
            "x": c["x"], "y": c["y"], "w": c["w"], "h": c["h"],
            "reading_order": len(bubbles) + i,
            "language": detect_script_language(c["source_text"], source_language),
            "confidence": None,
            "orientation": "vertical" if c["h"] > 1.4 * c["w"] else "horizontal",
            "panel_id": None, "kind": "caption", "kind_confidence": 0.5,
            "source_text": c["source_text"], "ocr_confidence": c.get("ocr_confidence"),
            "line_boxes": c.get("line_boxes", []),
            "font_category": "bold",
            "ink_ratio": None, "irregular": None,
            "translated_text": "", "font_size": 18, "skip": False, "include_sfx": False})
    if page is not None:
        # A mark no detector box covers reaches the page as an art caption, past the flags above.
        flag_corner_marks(regions, page.shape[1], page.shape[0])
        flag_kana_captions(regions, page.shape[0] * page.shape[1])
    return regions


def join_caption_across_pages(previous: dict, bubbles: list, engine,
                              drama_meta: dict, context: str, glossary_terms, usage_cb,
                              save_fn=None, character_notes: str = "") -> str:
    """A caption cut by the page break is OCR'd as two fragments that translate
    badly alone. Translates the pair as one line and splits the English back
    between the pages by the share of source each held, changing both regions
    in place; `save_fn(page_id, bubbles)`, when given, saves the previous page
    again with its half. A pair with a locked half is left alone: that half keeps
    its words, and the other can't carry the joined line on its own. A failed
    translation keeps both per-page translations; a memory refusal, a cancel or a
    stopped run is raised, as for a page."""
    from scanlate import scanlate_art_text
    from engine_backends.run_limits import TranslateRunStopped
    from engine_backends.shared import LLMTaskTimeout, TranslationCancelled

    def live_captions(items):
        return [b for b in items if b.get("kind") == "caption" and not b.get("skip")
                and (b.get("source_text") or "").strip() and (b.get("translated_text") or "").strip()]

    uppers, lowers = live_captions(previous["bubbles"]), live_captions(bubbles)
    if not uppers or not lowers:
        return context
    upper = max(uppers, key=lambda b: b["y"] + b["h"])
    lower = min(lowers, key=lambda b: b["y"])
    if (upper.get("locked") or lower.get("locked")
            or not scanlate_art_text.continues_across_pages(upper, lower, previous["height"])):
        return context
    joined = {"kind": "caption", "skip": False, "include_sfx": False,
              "source_text": upper["source_text"] + lower["source_text"], "translated_text": ""}
    try:
        new_context = translate_page_bubbles([joined], engine, drama_meta, previous_context=context,
                                             glossary_terms=glossary_terms, usage_cb=usage_cb,
                                             character_notes=character_notes)
    except (HeadroomError, LLMTaskTimeout, TranslateRunStopped, TranslationCancelled):
        raise
    except Exception:
        return context
    halves = scanlate_art_text.split_by_source_share(
        joined["translated_text"], upper["source_text"], lower["source_text"])
    if halves is None:
        return new_context
    upper["translated_text"], lower["translated_text"] = halves
    if save_fn is not None:
        save_fn(previous["id"], previous["bubbles"])
    return new_context
