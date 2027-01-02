"""Small and medium Korean sound words on the art that the finder scores under its normal bar."""
import numpy as np

# The finder's normal bar (scanlate_tuning.ML_CONFIDENCE, 0.25) drops flat-coloured sound words
# drawn small or medium; measured on 44 Korean pictures they score 0.08 to 0.25.
LOW_CONFIDENCE = 0.08
# Sound words are one flat colour; paper forms, signs and grey print are not, and the finder boxes
# those at the same low scores.
MIN_INK_SATURATION = 0.2
# A wider box is a big sound word or artwork, and big ones stay as drawn.
MAX_WIDTH_SHARE = 0.24
MIN_SIDE_PX = 20
# Eyes, roses and ears are boxed at these scores too: nothing is lettered unless the reader returns
# a short Korean word with this confidence.
MIN_READ_CONFIDENCE = 0.85
MAX_SYLLABLES = 4
# One syllable also matches page-end marks and short credits, so it must read surer; 탁, 툭 and 쿵 do.
ONE_SYLLABLE_CONFIDENCE = 0.93
PAGE_END_WORDS = frozenset({"끝", "완결", "다음화"})
# Dense coloured art at the low score boxes many shapes; each candidate costs a read.
MAX_CANDIDATES = 8
INK_DISTANCE = 60
MIN_INK_PIXELS = 20
OVERLAP_MARGIN_PX = 4


def _is_short_hangul(text: str) -> bool:
    letters = [c for c in text if not c.isspace()]
    return (1 <= len(letters) <= MAX_SYLLABLES and all("\uac00" <= c <= "\ud7a3" for c in letters)
            and "".join(letters) not in PAGE_END_WORDS)


def _ink_saturation(page_bgr, box: dict) -> float:
    import cv2
    crop = page_bgr[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    if crop.size == 0:
        return 0.0
    ring = np.concatenate([crop[0], crop[-1], crop[:, 0], crop[:, -1]]).astype(float)
    ink = np.linalg.norm(crop.astype(float) - np.median(ring, axis=0), axis=2) > INK_DISTANCE
    if ink.sum() < MIN_INK_PIXELS:
        return 0.0
    return float(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[..., 1][ink].mean() / 255)


def _touches(box: dict, other: dict, margin: int = 0) -> bool:
    return (box["x"] < other["x"] + other["w"] + margin and other["x"] < box["x"] + box["w"] + margin
            and box["y"] < other["y"] + other["h"] + margin and other["y"] < box["y"] + box["h"] + margin)


def _contains(outer: dict, inner: dict) -> bool:
    return (outer["x"] <= inner["x"] and outer["y"] <= inner["y"]
            and outer["x"] + outer["w"] >= inner["x"] + inner["w"]
            and outer["y"] + outer["h"] >= inner["y"] + inner["h"])


def _repeats_a_neighbour(box: dict, text: str, regions: list) -> bool:
    """The reader's padded read of a box on a balloon's rim returns the lettering beside it: a small box
    reading the same words as a region within its own reach is that lettering again, not a sound word."""
    words = "".join(text.split())
    for r in regions:
        if "".join((r.get("source_text") or "").split()).strip(".!?…~") != words:
            continue
        gap = max(r["x"] - (box["x"] + box["w"]), box["x"] - (r["x"] + r["w"]),
                  r["y"] - (box["y"] + box["h"]), box["y"] - (r["y"] + r["h"]), 0)
        if gap <= min(r["w"], r["h"]):
            return True
    return False


def candidate_boxes(page_bgr, found: list, regions: list) -> list:
    """The low-score boxes that may be a small sound word: loose lettering outside, and not touching,
    any region the page already has, wide enough to be a word and not a big one, drawn in one colour.
    A word the finder boxed twice at two scores is kept once; at most MAX_CANDIDATES, the most colourful."""
    page_width = page_bgr.shape[1]
    kept = []
    for box in found:
        if (box.get("label") != "text_free" or box["w"] < MIN_SIDE_PX or box["h"] < MIN_SIDE_PX
                or box["w"] > MAX_WIDTH_SHARE * page_width
                or any(_touches(box, r, OVERLAP_MARGIN_PX) for r in regions)
                or any(_contains(k, box) or _contains(box, k) for k in kept)
                or _ink_saturation(page_bgr, box) < MIN_INK_SATURATION):
            continue
        kept.append(box)
    return sorted(kept, key=lambda b: -_ink_saturation(page_bgr, b))[:MAX_CANDIDATES]


def small_sound_word_regions(page_bgr, found: list, regions: list, read) -> list:
    """Caption regions for the sound words among `found` (the finder's boxes at LOW_CONFIDENCE).
    `regions` also holds the boxes the normal read dropped, so one it judged not to be text is not read again.
    `read(box)` returns the box's text and sets box["ocr_confidence"]; a box whose read is not one to
    four Korean syllables with MIN_READ_CONFIDENCE gets nothing erased or drawn."""
    words = []
    for box in candidate_boxes(page_bgr, found, regions):
        read_box = {k: box[k] for k in ("x", "y", "w", "h")}
        text = read(read_box)
        confidence = read_box.get("ocr_confidence")
        if not _is_short_hangul(text) or confidence is None or confidence < MIN_READ_CONFIDENCE:
            continue
        if len("".join(text.split())) == 1 and confidence < ONE_SYLLABLE_CONFIDENCE:
            continue
        if _repeats_a_neighbour(read_box, text, regions):
            continue
        words.append({**read_box, "source_text": "".join(text.split()), "ocr_confidence": confidence})
    return words
