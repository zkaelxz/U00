"""
scanlate_regions.py -- structured text regions for the Scanlate pipeline.

Classifies the raw boxes a detector returns (bubble, narration, sign, SFX),
guesses each region's language and writing direction, and decides which
regions the automated inpaint-and-replace pass leaves alone.
"""

from dataclasses import dataclass, asdict
from typing import Optional

import re

import numpy as np

from scanlate import scanlate_tuning
from scanlate.scanlate_balloons import (
    SENTENCE_SIGN_CONFIDENCE, TEXT_REGION_KINDS, _holds_balloon_interior, classify_text_regions, is_flat_dark_balloon,
)
from scanlate.scanlate_detect import inset_box_for_ocr
from scanlate.scanlate_page_decode import page_gray
from scanlate.scanlate_panels import detect_panels


# Region kinds whose text is fitted to the bubble's own outline rather than
# its bounding rectangle. Narration boxes are rectangles already; signs and
# SFX sit on artwork, where "the light region around the box" isn't a shape.
SHAPE_FITTED_KINDS = ("bubble", "thought")

# Every kind a stored region can hold: the detector's own, plus "caption" for
# lettering on the art (scanlate_art_text), which the render paints out and
# re-letters in its own style rather than fitting into a box.
REGION_KINDS = tuple(TEXT_REGION_KINDS) + ("caption",)

_CJK_LANGUAGES = ("ja", "zh", "ko")

# The kind rules that found a balloon (the model itself, or an outline round the text) instead of guessing one.
_FOUND_BALLOON_RULES = ("detector", "outlined_interior", "outlined_dark")


# Clause punctuation inside a sentence; a title or slogan ending in "!" has none, and 、 also separates the
# items of a slogan or credit.
_CLAUSE_MARK = re.compile(r"[，。,；;]")
_SOURCE_LETTER = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")
COVER_SENTENCE_MIN_CHARS = 10


def reads_as_story_sentence(text: str) -> bool:
    """Whether a region of a cover reads as a told sentence rather than a title, logo, credit or notice:
    COVER_SENTENCE_MIN_CHARS or more source-script letters and a clause mark inside it, and no colon, credit
    line or copyright wording."""
    text = text or ""
    return (len(_SOURCE_LETTER.findall(text)) >= COVER_SENTENCE_MIN_CHARS and bool(_CLAUSE_MARK.search(text))
            and not re.search(r"[:：©]", text) and not _CREDIT_LINE.search(text) and not _COPYRIGHT.search(text)
            and not _MAGAZINE_AD.search(text))


def region_excluded_from_auto(region: dict) -> bool:
    """True for a region the automated inpaint-and-replace pass (and the
    translate call) leaves alone: an SFX region, unless the person set its
    per-region include_sfx override. classify_text_regions()' own note is
    the reason -- SFX lettering is usually part of the art -- so SFX is
    flagged for manual review rather than painted over by default."""
    return (region.get("kind") == "sfx") and not region.get("include_sfx")


def _reads_as_japanese_sentence(text: str) -> bool:
    """Kanji together with hiragana is how a Japanese sentence is written; a
    sound effect is kana alone or a single kanji, so this text is speech
    sitting on dark art (a vertical line the detector took for lettering on
    the picture), not an onomatopoeia."""
    import re
    return bool(re.search(r"[぀-ゟ]", text) and re.search(r"[一-鿿]", text))


_HANGUL = re.compile(r"[가-힣]")
_KANA_OR_HANGUL = re.compile(r"[぀-ヿ가-힣]")
# A Korean sentence or clause ends on a verb or connective ("어쩐지", "왜냐하면", "울고있지?"); a
# sound effect ends on the sound ("쿵", "두근두근", "크아아악").
_KOREAN_CLAUSE_END = re.compile(r"[면지요다까네봐죠][\s.…?!~,]*$")


def _reads_as_korean_sentence(text: str) -> bool:
    """Korean words said aloud rather than a sound effect: several different words, or a clause
    ending. The detector took glowing narration on dark art for an effect, so it was left raw."""
    syllables = len(_HANGUL.findall(text))
    if not syllables:
        return False
    if len(set(_HANGUL.findall(text))) < 3:
        return False
    if len(set(text.split())) >= 2 and syllables >= 6:
        return True
    return bool(_KOREAN_CLAUSE_END.search(text.strip()))


_HAN = re.compile(r"[一-鿿]")
_SENTENCE_PUNCTUATION = re.compile(r"[。；：]")
# Words a Chinese sentence carries and a sound effect does not ("的", "了", "是", "我", "你" ...).
_CHINESE_FUNCTION_WORDS = re.compile(r"[的了是我你他她吗呢不没就在这那有被把么]")


def _reads_as_chinese_sentence(text: str) -> bool:
    """Chinese said or narrated rather than a sound effect: hanzi alone with a full stop, or three or
    more of them with a function word, or four or more with a comma. A sound effect repeats one character or is a
    short run ("轰隆隆", "砰砰"), so a single distinct character never counts."""
    if _KANA_OR_HANGUL.search(text):
        return False
    han = _HAN.findall(text)
    if len(set(han)) < 2:
        return False
    # One unit said again, even with a comma between ("滴答，滴答"), is a sound.
    if re.fullmatch(r"(.{1,3})\1+", "".join(han)):
        return False
    return bool(_SENTENCE_PUNCTUATION.search(text)) or (
        len(han) >= 3 and bool(_CHINESE_FUNCTION_WORDS.search(text))) or (
        len(han) >= 4 and "，" in text)


_KATAKANA_EFFECT = re.compile(r"^[゠-ヿー・…！？!?\s]*([゠-ヿ])\1{2,}[゠-ヿー・…！？!?\s]*$")


def flag_katakana_effects(regions: list) -> int:
    """Marks as sound effects the regions the detector called speech whose text
    is katakana alone with one kana repeated three or more times ("キュルルル",
    "ゴゴゴ"). Katakana speech does not stretch a syllable that way, and an effect
    typeset as English dialogue ("Kyuru-ru-ru...") sits on the art as a stray
    word. A region the person set to include_sfx is left as it is. Returns the count."""
    changed = 0
    for region in regions:
        if region.get("kind") != "bubble" or region.get("include_sfx"):
            continue
        if _KATAKANA_EFFECT.match((region.get("source_text") or "").strip()):
            region["kind"], region["kind_rule"] = "sfx", "katakana_effect"
            changed += 1
    return changed


_KANA_ONLY = re.compile(r"^[ぁ-ゟァ-ヿ]+$")
_KATAKANA = re.compile(r"[ァ-ヺ]")
_ONE_KANA_AGAIN = re.compile(r"^([ぁ-ゟァ-ヿ])\1{2,}$")
_NOT_LETTERS = re.compile(r"[\s・･…⋯.。、,！？!?~〜～ー—\-゙゚♡♥☆★♪]")
_ON_ART_RULES = ("blends", "fallback")
# A box the detector did not name a balloon: speech, or lettering that is part of the picture.
_ON_THE_PAGE_RULES = ("light", "too_large", *_ON_ART_RULES)


def _letters_of(region: dict) -> str:
    return _NOT_LETTERS.sub("", region.get("source_text") or "")


def kana_effect_letters(region: dict) -> int:
    """How many letters a sound effect written in kana has, 0 for any other region. It is drawn straight on the
    picture, where one with kanji can be a label."""
    letters = _letters_of(region)
    return len(letters) if region.get("kind") == "sfx" and _KANA_ONLY.match(letters) else 0


def flag_kana_on_the_page(regions: list, page_area: int) -> int:
    """Sorts out kana that no balloon holds, which the pixels alone make speech when the ground is light:
    a single kana is a letter written in the picture or a stroke of the art misread, and stays as drawn
    (unless a crowd shouts it: the same one several times); more of it is a sound effect when it is on the art,
    or in katakana and larger than the size limit for translated effects. Large hiragana can be a cry, which is
    speech, but one letter over and over in that size is a laugh or a roar drawn over the panel. Returns the count."""
    t = scanlate_tuning
    # Only what the finder called loose text: it isn't sure of a pale balloon, and the plain outline finder
    # gives no labels, so with either a balloon looks like any other light box here.
    kana = [r for r in regions if r.get("kind_rule") in (*_ON_THE_PAGE_RULES, "dark_busy")
            and set(r.get("detector_labels") or ()) == {"text_free"}
            and not r.get("skip") and not r.get("include_sfx") and _KANA_ONLY.match(_letters_of(r))]
    alone = [r for r in kana if len(r["source_text"].strip()) == 1]
    said = [r["source_text"].strip() for r in alone]
    alone = [r for r in alone if said.count(r["source_text"].strip()) < t.LONE_KANA_CROWD]
    laughs = [r for r in regions if r.get("kind_rule") in _ON_THE_PAGE_RULES and r["kind"] != "sfx"
              and r.get("detector_label") == "text_free" and not r.get("skip") and not r.get("include_sfx")
              and _ONE_KANA_AGAIN.match(_letters_of(r)) and is_display_lettering(r, page_area)]
    for region in laughs:
        region.update(kind="sfx", kind_rule="kana_effect")
    changed = len(laughs)
    for region in kana:
        letters, large = _letters_of(region), region["w"] * region["h"] > t.SFX_AUTO_MAX_PAGE_SHARE * page_area
        held = sum(_holds(region, one) for one in alone if one is not region)
        if any(region is one for one in alone) or held > 1 or (held and len(letters) <= t.LONE_KANA_WORD):
            region.update(kind="sign", kind_rule="lone_kana", skip=True)
        elif region["kind"] != "sfx" and len(letters) <= t.SFX_MAX_CHARS and (
                (not large and region["kind_rule"] in _ON_ART_RULES)
                or (_KATAKANA.search(letters) and is_display_lettering(region, page_area))):
            region.update(kind="sfx", kind_rule="kana_effect")
        else:
            continue
        changed += 1
    return changed


def flag_scattered_kana(regions: list, gray: np.ndarray) -> int:
    """Leaves as drawn the kana strewn over a picture (an alphabet chart, a spirit board), which the finder
    boxes a few at a time and the reader strings into nonsense words. Lone letters all round a box give it away,
    and so does a box that runs over the gap between two panels, which no line of speech does; a kana box that
    touches such a one is part of the same picture. Runs after flag_kana_on_the_page. Returns the count."""
    loose = [r for r in regions if r.get("kind_rule") in _ON_THE_PAGE_RULES and not r.get("skip")
             and not r.get("include_sfx") and _KANA_ONLY.match(re.sub(r"\d", "", _letters_of(r)))]
    alone = [r for r in regions if r.get("kind_rule") == "lone_kana"
             or (r.get("skip") and len(_letters_of(r)) == 1 and _KANA_ONLY.match(_letters_of(r)))]
    across = [r for r in loose if _crosses_a_gutter(gray, r)]
    drawn = []
    for region in loose:
        x, y, w, h = region["x"], region["y"], region["w"], region["h"]
        reach = min(w, h)
        round_it = {"x": x - reach, "y": y - reach, "w": w + 2 * reach, "h": h + 2 * reach}
        if (sum(_holds(round_it, one) for one in alone) >= scanlate_tuning.SCATTERED_KANA_MIN
                or any(_overlap((x, y, x + w, y + h), (r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]))
                       for r in across)):
            drawn.append(region)
    for region in drawn:
        region.update(kind="sign", kind_rule="lone_kana", skip=True)
    return len(drawn)


def _crosses_a_gutter(gray, region: dict) -> bool:
    """Whether one panel's frame, white paper and the next panel's frame run side by side through the whole box."""
    t = scanlate_tuning
    box = gray[max(0, region["y"]):region["y"] + region["h"], max(0, region["x"]):region["x"] + region["w"]]
    # Wider is a caption's own frame round its text.
    widest = t.GUTTER_MAX_WIDTH_SHARE * gray.shape[1]
    for side in (box, box.T):
        frames = np.flatnonzero((side < t.GUTTER_FRAME_MAX_GRAY).mean(axis=0) >= t.GUTTER_MIN_SHARE)
        paper = (side > t.GUTTER_PAPER_MIN_GRAY).mean(axis=0) >= t.GUTTER_MIN_SHARE
        # More than one is a ruled ground or the strokes of the lettering, not a gap between panels.
        if sum(1 < b - a <= widest and paper[a + 1:b].mean() >= 0.5 for a, b in zip(frames, frames[1:])) == 1:
            return True
    return False


def flag_kana_captions(captions: list, page_area: int) -> int:
    """Makes sound effects of the large katakana that the reader of lettering on the art took for captions: the
    finder had no box for them, so none of the rules above saw them, and erasing them took the people behind.
    Digits among the katakana are its strokes misread. Returns the count."""
    changed = 0
    for region in captions:
        letters = re.sub(r"\d", "", _letters_of(region))
        if (region.get("kind") == "caption" and _KANA_ONLY.match(letters) and _KATAKANA.search(letters)
                and is_display_lettering(region, page_area)):
            region.update(kind="sfx", kind_rule="kana_effect")
            changed += 1
    return changed


def is_display_lettering(region: dict, page_area: int) -> bool:
    """Whether a sound effect is too large to erase: as a whole, or by the size of its letters, since a short
    one drawn across a person takes as much of them with it as a long one."""
    t, area = scanlate_tuning, region["w"] * region["h"]
    letters = _letters_of(region)
    return area > t.SFX_AUTO_MAX_PAGE_SHARE * page_area or bool(
        _KANA_ONLY.match(letters) and area > t.SFX_MAX_LETTER_PAGE_SHARE * page_area * len(letters))


def _holds(region: dict, other: dict) -> bool:
    """Whether the middle of `other` lies in `region`."""
    x, y = other["x"] + other["w"] / 2, other["y"] + other["h"] / 2
    return region["x"] <= x <= region["x"] + region["w"] and region["y"] <= y <= region["y"] + region["h"]


def include_small_sfx(regions: list, page_area: int) -> int:
    """Lets each sound effect take part in the erase, translation and redraw, unless it is display-size
    lettering (a cover title, a crash across the panel), whose erase left a blotchy patch on real pages. Runs
    after the reclassifying passes above, which read include_sfx as the person's own choice. Returns the count."""
    changed = 0
    for region in regions:
        if region.get("kind") == "sfx" and not region.get("include_sfx") \
                and not is_display_lettering(region, page_area):
            region["include_sfx"] = True
            changed += 1
    return changed


def drop_read_again_fragments(regions: list) -> int:
    """Removes a balloon region whose box lies mostly inside a bigger one's and whose text is a
    piece of the bigger one's: the same lettering read twice, which was erased, translated and
    lettered twice over itself. A different text inside a bigger box is its own balloon and stays.
    A text of READ_AGAIN_PARTIAL_MIN_CHARS or more that is the head or tail of a longer one is dropped
    on a smaller overlap, whichever box is bigger (a refrain of one or two characters, "ha ha ha ha", is
    not a half read and stays): the detector sometimes boxes one balloon twice, the
    second box shifted over only part of it, so its overlap is under half and its area can be the larger.
    The longer text may also be a sign or caption box, but only one that covers the balloon's box
    (READ_AGAIN_COVERED_SHARE), so the balloon's own Chinese is not left to the sign's smaller box.
    Returns how many it dropped."""
    def squash(region):
        return "".join((region.get("source_text") or "").split())

    def overlap_share(small, big):
        w = min(small["x"] + small["w"], big["x"] + big["w"]) - max(small["x"], big["x"])
        h = min(small["y"] + small["h"], big["y"] + big["h"]) - max(small["y"], big["y"])
        return w * h / (small["w"] * small["h"]) if w > 0 and h > 0 else 0.0

    t = scanlate_tuning
    drop = []
    for i, small in enumerate(regions):
        text = squash(small)
        if len(text) < 2 or (small.get("kind") or "bubble") != "bubble":
            continue
        for j, big in enumerate(regions):
            big_kind = big.get("kind") or "bubble"
            if j == i or big_kind not in ("bubble", "sign", "caption") or text not in squash(big):
                continue
            share = overlap_share(small, big)
            mostly_inside = (big_kind == "bubble" and share >= t.READ_AGAIN_OVERLAP
                             and small["w"] * small["h"] < big["w"] * big["h"])
            whole = squash(big)
            half_read = (len(text) >= t.READ_AGAIN_PARTIAL_MIN_CHARS and len(text) < len(whole)
                         and len(set(text)) > 2 and (whole.startswith(text) or whole.endswith(text))
                         and share >= (t.READ_AGAIN_PARTIAL_OVERLAP if big_kind == "bubble"
                                       else t.READ_AGAIN_COVERED_SHARE))
            if mostly_inside or half_read:
                drop.append(i)
                break
    for i in reversed(drop):
        del regions[i]
    return len(drop)


def flag_furniture_rows(regions: list) -> int:
    """Leaves as drawn a row of FURNITURE_ROW_MIN or more same-size regions with a few characters
    each: a chapter's like/save/comment buttons or a row of ribbons, which the detector reads as
    balloons or effects. Real balloons are not cut to one size. Returns the count."""
    rows = []
    for region in regions:
        if (region.get("kind") not in ("bubble", "sfx") or region.get("skip") or region.get("include_sfx")
                or len("".join((region.get("source_text") or "").split())) > scanlate_tuning.SFX_MAX_CHARS):
            continue
        for row in rows:
            first = row[0]
            if (abs(first["w"] - region["w"]) <= 0.15 * first["w"] and abs(first["h"] - region["h"]) <= 0.15 * first["h"]
                    and abs(first["y"] - region["y"]) <= 0.15 * first["h"]):
                row.append(region)
                break
        else:
            rows.append([region])
    changed = 0
    for row in rows:
        if len(row) < scanlate_tuning.FURNITURE_ROW_MIN:
            continue
        for region in row:
            region.update(kind="sign", kind_rule="furniture_row", skip=True)
            changed += 1
    return changed


# A role, then the person. "Author" and "editor" are left out, since a chat in the story can be with one.
_CREDIT_LINE = re.compile(
    r"^\s*\S{0,4}?(主[笔筆]|编剧|編劇|[线線]稿|上色|色助|助理|[责責][编編]|[监監][制製]|[统統][筹籌]|制作|製作|出品|美[术術]|原著|原作"
    r"|[脚腳]本|分[镜鏡]|作画|構成|漫[画畫]|企画|그림|원작|각색|채색|콘티|작화|스토리)者?\s*[:：]\s*\S", re.M)
_CREDIT_ROLES_MIN = 2
_COPYRIGHT = re.compile(r"(?:禁止|不得|[严嚴]禁|[请請]勿|未[经經]).{0,12}[转轉][载載]|無断(?:転載|複製)|転載.{0,4}禁|무단(?:전재|복제|배포|도용)")
# What a magazine prints round a chapter. Whole phrases: people in a story talk about issues, serials and sale dates.
_MAGAZINE_AD = re.compile(r"[月火水木金土日]曜日\d+日発売|\d日[(（].[)）]発売|大好評発売中|(?:待望|人気).{0,8}コミカライズ"
                          r"|(?:巻頭|センター)カラー|増刊[『「]|週刊少年.{0,8}\d+号|持ち込み.{0,6}歓迎")


def flag_credits_and_titles(regions: list, page_width: int) -> int:
    """Leaves as drawn, neither erased nor lettered, what is printed round the story rather than told in
    it: credits, copyright notices, magazine ads, and titles or big effects by the size of their lettering.
    Text in a balloon the model or an outline found is never skipped, and size alone skips nothing that
    may be a balloon at all: leaving a title in English costs less than losing a line. Returns the count."""
    loose = [r for r in regions if not r.get("skip") and not region_excluded_from_auto(r)
             and r.get("kind_rule") not in _FOUND_BALLOON_RULES]
    roles = [set(_CREDIT_LINE.findall(r.get("source_text") or "")) for r in loose]
    has_credits = len(set().union(*roles)) >= _CREDIT_ROLES_MIN
    changed = 0
    for region, named in zip(loose, roles):
        text = "".join((region.get("source_text") or "").split())
        if not text:
            continue
        glyph = (region["w"] * region["h"] / len(text)) ** 0.5
        if ((has_credits and named) or _COPYRIGHT.search(text) or _MAGAZINE_AD.search(text)
                or (region.get("kind") in ("sign", "caption")
                    and 0 < scanlate_tuning.TITLE_MIN_GLYPH_SHARE * page_width <= glyph)):
            region["skip"] = True
            changed += 1
    return changed


def _shared_area(one: dict, other: dict) -> int:
    across = min(one["x"] + one["w"], other["x"] + other["w"]) - max(one["x"], other["x"])
    down = min(one["y"] + one["h"], other["y"] + other["h"]) - max(one["y"], other["y"])
    return max(0, across) * max(0, down)


def flag_margin_blurbs(regions: list, gray: np.ndarray) -> int:
    """Leaves as drawn what a Japanese magazine prints round its panels: blurbs, series names and sale dates
    down the outer margin and its own name along the top. Each is a long box with a strip of clean paper and
    then the panels' straight edge beside it. Clean paper alone is not enough: narration in a white panel or
    on a blank page has that too. A teaser down the margin reads like narration, so only the text along the
    top is looked at. Returns the count."""
    height, width = gray.shape[:2]
    paper = np.percentile(gray, 95)
    if paper < scanlate_tuning.MARGIN_PAPER_MIN_GRAY or height > scanlate_tuning.MAGAZINE_PAGE_MAX_ASPECT * width:
        return 0
    clean = gray > paper - scanlate_tuning.MARGIN_GAP_TOLERANCE
    changed = 0
    for region in regions:
        x, y, w, h = (region[k] for k in "xywh")
        # The frame line under a header as wide as the panels closes an outline round it, as round a balloon.
        found = region.get("kind_rule") in _FOUND_BALLOON_RULES and (
            region["kind_rule"] == "detector" or w < width / 2) and not _is_doubtful_column(region)
        if region.get("skip") or region_excluded_from_auto(region) or found:
            continue
        if (_is_margin_print(clean, x, y, w, h) or _is_margin_print(clean[:, ::-1], width - x - w, y, w, h)
                or not _reads_as_prose(region) and _is_header_print(clean, x, y, w, h)):
            region["skip"] = True
            changed += 1
    # The text reader finds a word of a header once more by itself, and English on it alone covered the header.
    captions = [r for r in regions if r.get("kind") == "caption"]
    for region in captions:
        if not region.get("skip") and any(_shared_area(region, other) > region["w"] * region["h"] / 2
                                          for other in captions if other.get("skip")):
            region["skip"] = True
            changed += 1
    return changed


def _reads_as_prose(region: dict) -> bool:
    """Whether the text has the hiragana of a sentence, as narration above the panels does; a name or a title
    line is mostly kanji, katakana and digits."""
    letters = re.findall(r"\w", region.get("source_text") or "")
    hiragana = sum("\u3041" <= letter <= "\u309f" for letter in letters)
    return hiragana > scanlate_tuning.HEADER_MAX_HIRAGANA_SHARE * len(letters)


def _is_doubtful_column(region: dict) -> bool:
    """Whether the detector was in doubt about a balloon far thinner than they are drawn: now and then it takes a
    long line down the margin for one."""
    sure = region.get("confidence") is None or region["confidence"] >= scanlate_tuning.SURE_BALLOON_CONFIDENCE
    return not sure and region["h"] >= scanlate_tuning.THIN_COLUMN_MIN_ASPECT * region["w"]


def _is_margin_print(clean: np.ndarray, x: int, y: int, w: int, h: int) -> bool:
    """Whether the box is printed down the left margin of `clean` (which pixels are paper). A box most of the
    page tall may reach into the panels: the finder joined the print with the lettering nearest to it."""
    t, (height, width) = scanlate_tuning, clean.shape
    edge, reach = int(t.MARGIN_BLURB_WIDTH_SHARE * width), int(t.MARGIN_REACH_SHARE * width)
    if h < t.MARGIN_BLURB_MIN_ASPECT * w:
        return False
    if x + w <= edge:
        # From the box towards the panels. The box may take in a pixel or two of the gap itself.
        inward = clean[:, max(0, x + w - 2):x + w + reach]
    elif x < edge and h >= t.MARGIN_JOINED_MIN_HEIGHT_SHARE * height:
        inward = clean[:, x:edge + reach]
    else:
        return False
    gap = inward[max(0, y):y + h].all(axis=0) & (inward.mean(axis=0) >= t.MARGIN_GAP_MIN_HEIGHT_SHARE)
    return bool(gap.any()) and 1 - inward[:, gap.argmax():].mean(axis=0).min() >= t.PANEL_EDGE_MIN_HEIGHT_SHARE


def _is_header_print(clean: np.ndarray, x: int, y: int, w: int, h: int) -> bool:
    """Whether the box is printed along the top margin of `clean`. A balloon may rise over the panels' top edge
    beside it, so the paper is looked at under the box alone."""
    t, (height, width) = scanlate_tuning, clean.shape
    if y + h > t.HEADER_HEIGHT_SHARE * height or w < t.HEADER_MIN_ASPECT * h:
        return False
    # From the box's middle: a loose box reaches over the gap and the edge itself.
    below = clean[max(0, y + h // 2):y + h + int(t.MARGIN_REACH_SHARE * width)]
    gap = below[:, max(0, x):x + w].all(axis=1)
    return bool(gap.any()) and 1 - below[gap.argmax():].mean(axis=1).min() >= t.PANEL_EDGE_MIN_WIDTH_SHARE


def is_corner_mark(region: dict, page_width: int, page_height: int) -> bool:
    """Whether a box is tiny and in a page corner: the mark a site or reader app puts there. The
    ML detectors box it as lettering; a box that small and that far out is not dialogue or an effect."""
    limit = scanlate_tuning.CORNER_MARK_MAX_SIDE_SHARE * min(page_width, page_height)
    edge = scanlate_tuning.CORNER_MARK_EDGE_PX
    if region.get("kind_rule") == "detector" or region["w"] > limit or region["h"] > limit:
        return False
    near_x = region["x"] <= edge or region["x"] + region["w"] >= page_width - edge
    near_y = region["y"] <= edge or region["y"] + region["h"] >= page_height - edge
    return near_x and near_y


def flag_corner_marks(regions: list, page_width: int, page_height: int) -> int:
    """Leaves the corner marks (is_corner_mark) as drawn. Returns the count."""
    marks = [r for r in regions if not r.get("skip") and not r.get("include_sfx")
             and is_corner_mark(r, page_width, page_height)]
    for region in marks:
        region.update(kind="sign", kind_rule="corner_mark", skip=True)
    return len(marks)


def flag_grey_stamps(regions: list) -> int:
    """Leaves as drawn a box of grey lettering on a light ground that the ML detector did not call a
    balloon and that OCR read nothing from: a site's semi-transparent watermark that
    flag_site_marks() could not read. Grey alone is not enough: pale dialogue and webtoon floating
    text are as grey, but read. Returns the count."""
    changed = 0
    for region in regions:
        floor, light = region.get("ink_floor"), region.get("light_share")
        if (region.get("skip") or region.get("kind_rule") == "detector" or floor is None or light is None
                or light < scanlate_tuning.CLASSIFY_MIN_LIGHT_SHARE or floor < scanlate_tuning.STAMP_MIN_INK_FLOOR
                or (region.get("source_text") or "").strip()):
            continue
        region.update(kind="sign", kind_rule="grey_stamp", skip=True)
        changed += 1
    return changed


def reclassify_wordy_sfx(regions: list) -> int:
    """Turns a region the detector called an SFX into a sign when its text is
    too long to be one, or reads as a Japanese, Korean or Chinese sentence. The detector sees
    only pixels, so a caption on dark art looks the same as a stylised sound
    effect until the text is read.
    Leaves a region the person set to include_sfx alone. Returns the count."""
    changed = 0
    for region in regions:
        if region.get("kind") != "sfx" or region.get("include_sfx"):
            continue
        text = (region.get("source_text") or "").strip()
        chars = len("".join(text.split()))
        lines = len([ln for ln in text.splitlines() if ln.strip()])
        if (chars > scanlate_tuning.SFX_MAX_CHARS or lines > scanlate_tuning.SFX_MAX_LINES
                or _reads_as_japanese_sentence(text) or _reads_as_korean_sentence(text)
                or _reads_as_chinese_sentence(text)):
            region.update(kind="sign", kind_rule="wordy_sfx", kind_confidence=SENTENCE_SIGN_CONFIDENCE)
            changed += 1
    return changed


_STRAY_LEADING_MARK = re.compile(
    r"^[0OoＯ０]\s?(?=[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af])")


def strip_stray_sfx_mark(text: str, kind: str) -> str:
    """Drops a lone "0"/"O" glued to the front of a CJK sound effect. OCR
    reads the round start of a stroke or a speck of screentone as one, and a
    short effect has nothing around it to outvote the error. Only effects
    are touched: in a sentence a leading digit can be real."""
    if kind != "sfx":
        return text
    return _STRAY_LEADING_MARK.sub("", text or "", count=1)


def detect_script_language(text: str, fallback: str) -> str:
    """Best guess at a region's language from the script its OCR'd text is
    written in: any kana means Japanese, any Hangul means Korean. Han-only
    text is ambiguous between Chinese and all-kanji Japanese, so it keeps
    the drama's own source language when that's either of those. Latin-only
    text on a CJK-source page is most often English lettering (signs, SFX).
    No text at all, or nothing recognisable, keeps `fallback`."""
    import re
    text = text or ""
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af\u1100-\u11ff]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return fallback if fallback in ("ja", "zh") else "zh"
    if re.search(r"[A-Za-z]", text) and fallback in _CJK_LANGUAGES:
        return "en"
    return fallback


def _widest_gap(profile) -> int:
    """Widest run of empty positions between the first and last inked one."""
    idx = np.flatnonzero(profile)
    return int(np.diff(idx).max()) - 1 if len(idx) > 1 else 0


def trim_to_lettering(gray, box: dict) -> dict:
    """The caption box cut to be centred on its lettering. The detector's box
    can run on over a site watermark beside the frame, which pulls the box
    off-centre, so the text is typeset off-centre in its frame and the stamp
    is read as part of the caption. The side with more room is cut back to
    the smaller half-width; the box is returned unchanged when the lettering
    is already centred or no single block of it is found."""
    h, w = gray.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    roi = gray[y0:min(h, box["y"] + box["h"]), x0:min(w, box["x"] + box["w"])]
    if roi.size == 0 or roi.shape[1] < 2:
        return box
    darkest, median = float(np.percentile(roi, 1)), float(np.median(roi))
    ink = roi < darkest + scanlate_tuning.TRIM_INK_LEVEL * (median - darkest)
    cols = np.flatnonzero(ink.sum(axis=0) >= 2)
    if len(cols) == 0:
        return box
    bridge = scanlate_tuning.TRIM_BRIDGE * roi.shape[0]
    blocks = np.split(cols, np.flatnonzero(np.diff(cols) > bridge) + 1)
    main = max(blocks, key=lambda c: int(ink[:, c].sum()))
    centre = (int(main[0]) + int(main[-1])) / 2
    if abs(centre - roi.shape[1] / 2) < scanlate_tuning.TRIM_OFF_CENTRE * roi.shape[1]:
        return box
    half = min(centre, roi.shape[1] - centre)
    left = x0 + int(round(centre - half))
    return dict(box, x=left, w=int(round(2 * half)))


def _letter_ink(gray, box: dict):
    """Boolean mask of the lettering inside `box` (inset as for OCR), or None
    for an empty crop. Ink is the minority shade; marks touching the crop's
    edge are the bubble's outline curving into its corners, not lettering."""
    import cv2
    inner = inset_box_for_ocr(box)
    h, w = gray.shape[:2]
    x, y = max(0, inner["x"]), max(0, inner["y"])
    roi = gray[y:min(h, y + inner["h"]), x:min(w, x + inner["w"])]
    if not roi.size:
        return None
    # A dark balloon with a pale margin averages a little above 128.
    light_ink = roi.mean() < 128 or is_flat_dark_balloon(roi)
    ink = ((roi > 128) if light_ink else (roi < 128)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    rh, rw = ink.shape
    keep = [i for i in range(1, n)
            if stats[i, cv2.CC_STAT_LEFT] > 0 and stats[i, cv2.CC_STAT_TOP] > 0
            and stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH] < rw
            and stats[i, cv2.CC_STAT_TOP] + stats[i, cv2.CC_STAT_HEIGHT] < rh]
    return np.isin(labels, keep)


_SPLIT_GLYPH_MAX_SPAN = 0.12     # of the box's short side
_SPLIT_ROW_GLYPH_MAX_SPAN = 0.25  # for marks in a row of like marks
_SPLIT_GLYPH_MIN_PX = 8
_SPLIT_JOIN_SPAN = 0.12          # lettering closer than this is one block
_SPLIT_MIN_GLYPHS = 4
_SPLIT_MIN_BOX_SIDE = 300
_SPLIT_PAD_SPAN = 0.08
_SPLIT_ROW_SHARE = 0.8             # of the shorter piece, shared by two pieces of one row
_SPLIT_ROW_HEIGHT_RATIO = 0.6     # shorter piece over taller, for two pieces of one line
_SPLIT_ROW_GAP = 1.5             # of the taller mark's height, between letters of a line


def split_separate_lettering(gray, box: dict) -> list:
    """The boxes for a large region whose lettering falls into separate blocks,
    or [box] when it is one block. Two caption frames drawn close together are
    detected as one region, and one translation was then fitted across both and
    laid over their border. Each block of lettering, grown by a margin, becomes
    a region of its own, kept inside `box`. Glyphs are the small compact marks;
    frames and art are larger or sparser and do not count."""
    import cv2
    if min(box["w"], box["h"]) < _SPLIT_MIN_BOX_SIDE:
        return [box]
    h, w = gray.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    roi = gray[y0:min(h, y0 + box["h"]), x0:min(w, x0 + box["w"])]
    if not roi.size:
        return [box]
    # A tall balloon of vertical lettering is one region however its columns
    # fall apart: the gaps between phrases would otherwise cut it into pieces
    # that are erased and fitted separately. Horizontal lettering in one
    # outline still splits, since lobes and joined frames are drawn that way.
    # The probe is CJK because vertical lettering is only ever CJK.
    if _holds_balloon_interior(roi) and estimate_text_orientation(gray, box, "zh") == "vertical":
        return [box]
    if float(np.median(roi)) < 100 or is_flat_dark_balloon(roi):
        # A dark balloon with a pale margin round it has a median a little above 100.
        #
        # Light lettering on dark art (a glowing caption) is one caption, not
        # frames drawn side by side. The dark gaps between its letters were
        # taken for glyphs, and the pieces each covered only part of it, so
        # the rest of the source showed round the English.
        return [box]
    ink = (roi < int(min(max(150, float(np.median(roi)) * 0.8), 240))).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    side = min(roi.shape[:2])
    limit = _SPLIT_GLYPH_MAX_SPAN * side
    marks = [i for i in range(1, n)
             if min(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]) >= _SPLIT_GLYPH_MIN_PX
             and max(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]) <= _SPLIT_ROW_GLYPH_MAX_SPAN * side
             and stats[i, cv2.CC_STAT_AREA] >= 0.25 * stats[i, cv2.CC_STAT_WIDTH] * stats[i, cv2.CC_STAT_HEIGHT]]
    # In a balloon of three lines a letter is a sixth of the box's side, over the limit: only
    # its stray strokes counted, and the balloon was cut into pieces of words. Letters standing
    # in a row of like letters count up to a larger size.
    lettered = set(_in_a_row(stats, marks))
    if lettered and _ringed_by_glow(roi, ink, labels, lettered):
        # Lettering outlined lighter than its ground is laid on the art (a narration in a lace
        # frame), not a balloon's: kept whole it became a balloon the size of the frame, erased
        # and lettered huge, where the caption pass reads it as the line it is.
        lettered = set()
    compact = [i for i in marks if i in lettered or max(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]) <= limit]
    if not compact:
        return [box]
    # Lettering is one size; an ornament's curl is larger, a speck smaller. The
    # median is no judge on a frame with many small curls or a stamp, though, so
    # marks standing in a row of like marks are letters whatever their size.
    in_rows = set(_in_a_row(stats, compact))
    typical = float(np.median([stats[i, cv2.CC_STAT_HEIGHT] for i in compact]))
    glyphs = np.zeros(ink.shape, np.uint8)
    for i in compact:
        if i in in_rows or 0.6 * typical <= stats[i, cv2.CC_STAT_HEIGHT] <= 1.6 * typical:
            glyphs[labels == i] = 1
    typical = float(np.median([stats[i, cv2.CC_STAT_HEIGHT] for i in in_rows or compact]))
    join = max(3, int(_SPLIT_JOIN_SPAN * side)) | 1
    blocks = cv2.dilate(glyphs, np.ones((join, join), np.uint8))
    count, block_labels, block_stats, _ = cv2.connectedComponentsWithStats(blocks, connectivity=8)
    found = []
    for i in range(1, count):
        if int(glyphs[block_labels == i].sum()) >= 1:
            ys, xs = np.nonzero((block_labels == i) & (glyphs > 0))
            if len(xs) >= _SPLIT_MIN_GLYPHS * _SPLIT_GLYPH_MIN_PX ** 2 // 2:
                found.append((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
    if len(found) < 2:
        return [box]
    found = [_with_dashes(f, stats, limit, typical) for f in found]
    pad = int(_SPLIT_PAD_SPAN * side)
    pieces = []
    for fx0, fy0, fx1, fy1 in found:
        nx0, ny0 = max(0, fx0 - pad), max(0, fy0 - pad)
        nx1, ny1 = min(roi.shape[1], fx1 + pad), min(roi.shape[0], fy1 + pad)
        pieces.append((x0 + nx0, y0 + ny0, x0 + nx1, y0 + ny1))
    bounds = (x0, y0, x0 + roi.shape[1], y0 + roi.shape[0])
    pieces = _join_pieces_of_one_line(pieces, gray)
    pieces = _around_text_boxes(pieces, box.get("text_boxes") or (), bounds)
    if len(pieces) < 2:
        return [box]
    return [dict(box, x=a, y=b, w=c - a, h=d - b) for a, b, c, d in pieces]


def _join_pieces_of_one_line(pieces: list, gray) -> list:
    """`pieces` (x0, y0, x1, y1) with those on one row whose padded boxes overlap joined: blocks that
    close, of like height, are the words of one line, as in a burst balloon ("不不，" then "我只是…"). A
    ruled line between them parts them (joined frames), and a block twice the height of the other is
    a banner beside a logo, not a word."""
    from scanlate.scanlate_box_merge import _ruled_line_between

    def one_row(a, b):
        shared = min(a[3], b[3]) - max(a[1], b[1])
        short, tall = sorted((a[3] - a[1], b[3] - b[1]))
        return short > 0 and shared >= _SPLIT_ROW_SHARE * short and short >= _SPLIT_ROW_HEIGHT_RATIO * tall

    def as_box(piece):
        return {"x": piece[0], "y": piece[1], "w": piece[2] - piece[0], "h": piece[3] - piece[1]}

    pieces = list(pieces)
    joined = True
    while joined and len(pieces) > 1:
        joined = False
        for i in range(len(pieces)):
            for j in range(i + 1, len(pieces)):
                if (_overlap(pieces[i], pieces[j]) and one_row(pieces[i], pieces[j])
                        and not _ruled_line_between(gray, as_box(pieces[i]), as_box(pieces[j]))):
                    pieces[i] = (min(pieces[i][0], pieces[j][0]), min(pieces[i][1], pieces[j][1]),
                                 max(pieces[i][2], pieces[j][2]), max(pieces[i][3], pieces[j][3]))
                    del pieces[j]
                    joined = True
                    break
            if joined:
                break
    return pieces


def _overlap(a: tuple, b: tuple) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _around_text_boxes(pieces: list, text_boxes, bounds: tuple) -> list:
    """`pieces` (x0, y0, x1, y1), each grown over a text box of the detector's that
    it alone cuts into. On a noisy background most letters of a line can fail the
    glyph test, so the one piece on the line covered only a few of them and the
    rest was neither erased nor translated. The text box already holds its line
    with a margin, so it is not padded again: on a speckled cloud the erase
    takes every speck inside the region and smeared a grey patch past the line.
    A text box that two pieces share is left split: that is two frames the
    detector boxed as one."""
    def clip(a):
        return (max(bounds[0], a[0]), max(bounds[1], a[1]), min(bounds[2], a[2]), min(bounds[3], a[3]))

    def union(a, b):
        return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))

    for t in text_boxes:
        line = clip((t["x"], t["y"], t["x"] + t["w"], t["y"] + t["h"]))
        if line[2] <= line[0] or line[3] <= line[1]:
            continue
        cut = [k for k, p in enumerate(pieces) if _overlap(p, line)]
        if len(cut) == 1:
            pieces[cut[0]] = union(pieces[cut[0]], line)
    return pieces


def _with_dashes(block: tuple, stats, limit: float, reach: float) -> tuple:
    """`block` grown over the dash, full stop or ellipsis dot ("바로 이곳—", "그래.")
    standing at the end of its line: too small to count as a letter, but still ink
    the render must paint out, or it is left floating beside the English."""
    import cv2
    x0, y0, x1, y1 = block
    for i in range(1, len(stats)):
        x, y, w, h = (int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP]),
                      int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT]))
        dash = min(w, h) < _SPLIT_GLYPH_MIN_PX <= max(w, h) <= limit and max(w, h) >= 2 * min(w, h)
        thin = dash or max(w, h) < _SPLIT_GLYPH_MIN_PX + 2
        on_the_line = y0 <= y + h / 2.0 <= y1
        near = x - x1 <= reach and x0 - (x + w) <= reach
        if thin and on_the_line and near and (x + w > x1 or x < x0):
            x0, x1 = min(x0, x), max(x1, x + w)
    return (x0, y0, x1, y1)


# Glow is read just outside the letters, ground a little farther out; the glow is this much lighter.
_GLOW_NEAR_PX = 3
_GLOW_GROUND_FROM_PX = 9
_GLOW_GROUND_TO_PX = 15
_GLOW_LIFT = 8


def _ringed_by_glow(roi, ink, labels, marks: set) -> bool:
    """Whether the paper just round `marks` is lighter than the ground a little farther out. Both
    are taken on the one stretch of paper most of the letters sit on: past a balloon's outline
    lies other paper, which may be darker without the letters glowing."""
    import cv2
    letters = np.isin(labels, list(marks)).astype(np.uint8)

    def grown(px):
        return cv2.dilate(letters, np.ones((2 * px + 1, 2 * px + 1), np.uint8)).astype(bool)

    paper = ink == 0
    near = grown(_GLOW_NEAR_PX) & paper
    if not near.any():
        return False
    _count, sheets = cv2.connectedComponents(paper.astype(np.uint8), connectivity=8)
    own = sheets == np.bincount(sheets[near]).argmax()
    near &= own
    ground = grown(_GLOW_GROUND_TO_PX) & ~grown(_GLOW_GROUND_FROM_PX) & own
    if not near.any() or not ground.any():
        return False
    return float(np.median(roi[near])) - float(np.median(roi[ground])) >= _GLOW_LIFT


def _in_a_row(stats, candidates: list) -> list:
    """The candidate marks that have a neighbour of like height on their own line,
    close by: letters. The curls of a corner ornament are alone, or far from the
    next one across the frame. Taking the median height over every mark let the
    many small curls decide the size of lettering, so a caption's letters were
    dropped as too tall and the ornaments kept as text."""
    import cv2

    def box(i):
        return (int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP]),
                int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT]))

    kept = []
    for i in candidates:
        x, y, w, h = box(i)
        for j in candidates:
            if j == i:
                continue
            x2, y2, w2, h2 = box(j)
            shared = min(y + h, y2 + h2) - max(y, y2)
            gap = max(x2 - (x + w), x - (x2 + w2), 0)
            if (shared >= 0.5 * min(h, h2) and 0.5 <= h / float(h2) <= 2.0
                    and gap <= _SPLIT_ROW_GAP * max(h, h2)):
                kept.append(i)
                break
    return kept


def _runs(profile, bridge: int) -> list:
    """Lengths of the inked runs in a 1-D profile, joining runs split by
    fewer than `bridge` empty positions."""
    idx = np.flatnonzero(profile)
    if not len(idx):
        return []
    runs, start = [], idx[0]
    for a, b in zip(idx[:-1], idx[1:]):
        if b - a - 1 >= bridge:
            runs.append(a - start + 1)
            start = b
    runs.append(idx[-1] - start + 1)
    return runs


def lettering_size(gray, box: dict, orientation: str | None):
    """The source lettering's size in px -- the width of its columns for
    vertical text, the height of its lines for horizontal -- or None when no
    lettering is found. Used to start the English at a size matching the
    original instead of one fixed size for every balloon."""
    letters = _letter_ink(gray, box)
    if letters is None or not letters.any():
        return None
    profile = letters.any(axis=0) if orientation == "vertical" else letters.any(axis=1)
    runs = [r for r in _runs(profile, bridge=3) if r >= 6]
    if not runs:
        return None
    # An ellipsis or a punctuation mark is a thin run beside the glyph columns;
    # counting it pulled the median down and the English started too small.
    runs = [r for r in runs if r >= scanlate_tuning.LETTERING_RUN_OF_LARGEST * max(runs)]
    return float(np.median(runs))


def lettering_size_in_mask(mask, box: dict, orientation: str | None):
    """`lettering_size` read off the text mask `mask` instead of the page's dark ink, which misses coloured and
    pale lettering (an orange caption measured at 18 px for letters of 45)."""
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    part = np.asarray(mask, bool)[y0:int(box["y"] + box["h"]), x0:int(box["x"] + box["w"])]
    if part.size == 0 or not part.any():
        return None
    profile = part.any(axis=0) if orientation == "vertical" else part.any(axis=1)
    runs = [r for r in _runs(profile, bridge=3) if r >= 6]
    if not runs:
        return None
    runs = [r for r in runs if r >= scanlate_tuning.LETTERING_RUN_OF_LARGEST * max(runs)]
    return float(np.median(runs))


def lettering_fill(gray, box: dict):
    """Share of the box's OCR-inset area taken by the block around all its
    lettering, or None when no lettering is found. A small share means short
    text in a large balloon."""
    letters = _letter_ink(gray, box)
    if letters is None or not letters.any():
        return None
    rows, cols = np.flatnonzero(letters.any(axis=1)), np.flatnonzero(letters.any(axis=0))
    block = (rows[-1] - rows[0] + 1) * (cols[-1] - cols[0] + 1)
    return min(1.0, block / float(letters.shape[0] * letters.shape[1]))


def estimate_text_orientation(gray, box: dict, language: str) -> str:
    """"vertical" or "horizontal" for the text inside `box` of a grayscale
    page. Only CJK text is ever vertical. CJK characters leave gaps in both
    directions, so counting ink runs can't tell lines from characters: a
    single horizontal line reads as many columns. Instead the lettering's own
    block decides -- a clearly wide block is horizontal and a clearly tall one
    vertical (scanlate_tuning.ORIENTATION_ASPECT) -- and a squarish block goes
    by its widest gap, since the space between lines (or columns) is wider than
    any space between characters along one. Korean is the exception: its words
    are spaced, so a squarish Korean block is always horizontal. Marks touching the crop's edge are
    the bubble's outline curving into its corners, not lettering (_letter_ink).
    A tie falls back to the box's own shape (tall = vertical)."""
    if language not in _CJK_LANGUAGES:
        return "horizontal"
    letters = _letter_ink(gray, box)
    if letters is not None and letters.any():
        cols, rows = letters.any(axis=0), letters.any(axis=1)
        col_idx, row_idx = np.flatnonzero(cols), np.flatnonzero(rows)
        aspect = (col_idx[-1] - col_idx[0] + 1) / float(row_idx[-1] - row_idx[0] + 1)
        limit = scanlate_tuning.ORIENTATION_ASPECT
        if aspect >= limit:
            return "horizontal"
        if aspect <= 1.0 / limit:
            return "vertical"
        # Korean spaces its words, so a gap along a line can beat the gap between lines: only a
        # clearly tall block is vertical.
        if language == "ko":
            return "horizontal"
        col_gap, row_gap = _widest_gap(cols), _widest_gap(rows)
        if col_gap > row_gap:
            return "vertical"
        # Furigana can only hide the gap between columns, so leaving it out may turn a
        # reading to vertical but never to horizontal.
        main = _without_reading_aids(letters)
        if _widest_gap(main.any(axis=0)) > _widest_gap(main.any(axis=1)):
            return "vertical"
        if col_gap != row_gap:
            return "horizontal"
    return "vertical" if box["h"] > 1.2 * box["w"] else "horizontal"


# Furigana and other reading aids are about half the height of the glyphs they gloss.
_READING_AID_OF_GLYPH = 0.6


def _without_reading_aids(letters):
    """`letters` without the small marks that stand in no column of the glyphs (furigana set
    between two vertical columns) or stand apart from every glyph (specks of the art's tone).
    Furigana fills the gap that tells the columns apart, and a speck above the lettering opens
    a wide gap of its own, so a balloon of columns was read as horizontal and cut into pieces.
    Small kana and marks inside a column (っ, ？) share its glyphs' columns and stay."""
    import cv2
    n, labels, stats, _ = cv2.connectedComponentsWithStats(letters.astype(np.uint8), connectivity=8)
    if n <= 2:
        return letters
    left, top = stats[1:, cv2.CC_STAT_LEFT], stats[1:, cv2.CC_STAT_TOP]
    width, height = stats[1:, cv2.CC_STAT_WIDTH], stats[1:, cv2.CC_STAT_HEIGHT]
    spans = np.maximum(width, height)
    glyph = float(np.percentile(spans, 90))
    big = spans >= _READING_AID_OF_GLYPH * glyph
    in_glyph_columns = np.zeros(letters.shape[1], bool)
    near_glyphs = np.zeros(letters.shape, bool)
    reach = int(_READING_AID_OF_GLYPH * glyph)
    for i in np.flatnonzero(big):
        in_glyph_columns[left[i]:left[i] + width[i]] = True
        near_glyphs[max(0, top[i] - reach):top[i] + height[i] + reach,
                    max(0, left[i] - reach):left[i] + width[i] + reach] = True
    aids = [i + 1 for i in np.flatnonzero(~big)
            if not in_glyph_columns[left[i]:left[i] + width[i]].any()
            or not near_glyphs[top[i]:top[i] + height[i], left[i]:left[i] + width[i]].any()]
    return letters & ~np.isin(labels, aids) if aids else letters


def _panel_for_box(box: dict, panels: list):
    """Index of the panel (from detect_panels(), already in reading order)
    that overlaps this box the most -- a bubble spilling across a gutter
    still belongs to one beat. None if it overlaps no panel at all."""
    best, best_area = None, 0
    for i, p in enumerate(panels):
        ox = min(box["x"] + box["w"], p["x"] + p["w"]) - max(box["x"], p["x"])
        oy = min(box["y"] + box["h"], p["y"] + p["h"]) - max(box["y"], p["y"])
        if ox > 0 and oy > 0 and ox * oy > best_area:
            best, best_area = i, ox * oy
    return best


@dataclass
class TextRegion:
    """One detected text region as a single structured object,
    instead of fields scattered across detection, classification
    and panel functions.

    confidence is the detector's own score -- only the ML detector has
    one; the free OpenCV heuristic leaves it None rather than inventing a
    number. kind/kind_confidence come from classify_text_regions(),
    panel_id from detect_panels() (None when no panel contains it),
    orientation from estimate_text_orientation(), and language starts as
    the drama's source language and is refined from the OCR'd text's
    script once OCR has run (detect_script_language())."""
    x: int
    y: int
    w: int
    h: int
    reading_order: int
    language: str
    confidence: Optional[float]
    orientation: str
    panel_id: Optional[int]
    kind: str
    kind_confidence: float
    page_id: Optional[int] = None
    # Which rule set the kind, and the ML detector's classes behind the box (None for the OpenCV
    # detector): gate runs read them to prove which override fired on each region.
    kind_rule: Optional[str] = None
    detector_label: Optional[str] = None
    detector_labels: tuple = ()
    ink_contrast: Optional[float] = None
    ink_floor: Optional[float] = None
    light_share: Optional[float] = None
    skip: bool = False

    @property
    def bbox(self) -> tuple:
        return (self.x, self.y, self.w, self.h)

    def to_bubble(self) -> dict:
        """The dict shape db.save_bubbles()/process_page() work with."""
        d = asdict(self)
        d.pop("page_id")
        return d


def _vertical_overlap(a: dict, b: dict) -> float:
    """Shared height of two boxes over the shorter one's, 0..1."""
    shared = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(shared, 0) / float(max(min(a["h"], b["h"]), 1))


def reading_sequence(boxes: list, right_to_left: bool) -> list:
    """Indices of `boxes` (panels, or the regions of one panel) in reading
    order: rows from the top, and within a row from the right for manga and
    from the left otherwise. A box joins the row of the box above it when
    they overlap vertically by scanlate_tuning.READING_ROW_OVERLAP of the
    shorter one; two boxes in one row that sit one above the other (same
    column) are read top first. Grouping by overlap rather than by fixed
    height bands keeps two balloons side by side together however their tops
    happen to fall."""
    frac = scanlate_tuning.READING_ROW_OVERLAP
    rows = []
    for i in sorted(range(len(boxes)), key=lambda k: (boxes[k]["y"], boxes[k]["x"])):
        if rows and _vertical_overlap(boxes[rows[-1][0]], boxes[i]) >= frac:
            rows[-1].append(i)
        else:
            rows.append([i])
    return [i for row in rows for i in _row_order(boxes, row, right_to_left)]


def _row_order(boxes: list, row: list, right_to_left: bool) -> list:
    """One row's boxes in reading order. Boxes that share half the narrower
    one's width form a column, read top first; columns are read by their
    centre. Grouping first gives one total order, which pairwise rules
    (same column -> by top, otherwise -> by centre) can't: a wide box over
    two narrow ones shares a column with both while they don't share one."""
    columns = []
    for i in sorted(row, key=lambda k: (boxes[k]["x"], boxes[k]["y"])):
        b = boxes[i]
        if columns:
            left, right, members = columns[-1]
            shared = min(right, b["x"] + b["w"]) - max(left, b["x"])
            if shared >= 0.5 * min(b["w"], right - left):
                columns[-1] = (left, max(right, b["x"] + b["w"]), members + [i])
                continue
        columns.append((b["x"], b["x"] + b["w"], [i]))
    columns.sort(key=lambda c: (c[0] + c[1]) / 2.0, reverse=right_to_left)
    return [i for _, _, members in columns
            for i in sorted(members, key=lambda k: (boxes[k]["y"], boxes[k]["x"]))]


def analyze_page_regions(image_path: str, boxes: list, source_language: str,
                         page_id: int | None = None, image=None, right_to_left: bool | None = None) -> list:
    """Turns raw detector boxes into TextRegion objects: classifies each
    one (bubble/narration/sign/sfx/thought), assigns it to a panel, reads
    its text orientation, and puts the lot in reading order (reading_sequence())
    -- panel by panel, then within each panel, right to left when `right_to_left`
    says so, or, when it is None, for a source language read that way
    (scanlate_tuning.RIGHT_TO_LEFT_LANGUAGES), and left to right otherwise. Regions outside every panel come after the panelled
    ones, in the same order among themselves. `image`: the page already
    decoded as BGR (see decode_page())."""
    classified = classify_text_regions(image_path, boxes, image=image)
    gray = page_gray(image_path, image)
    if gray is not None:
        classified = [trim_to_lettering(gray, b) if b.get("kind") == "narration" else b
                      for b in classified]
    try:
        panels = detect_panels(image_path, image=image)
    except ValueError:
        panels = []
    rtl = scanlate_tuning.reads_right_to_left(source_language) if right_to_left is None else right_to_left
    panels = [panels[i] for i in reading_sequence(panels, rtl)]

    by_panel = {}
    for i, b in enumerate(classified):
        by_panel.setdefault(_panel_for_box(b, panels), []).append(i)
    rank = {}
    for panel_id in sorted(by_panel, key=lambda p: len(panels) if p is None else p):
        members = by_panel[panel_id]
        for k in reading_sequence([classified[i] for i in members], rtl):
            rank[members[k]] = len(rank)

    staged = []
    for i, b in enumerate(classified):
        panel_id = _panel_for_box(b, panels)
        orientation = (estimate_text_orientation(gray, b, source_language)
                       if gray is not None else "horizontal")
        staged.append((rank[i], i, b, panel_id, orientation))
    staged.sort(key=lambda t: t[0])

    regions = []
    for order, (_, _, b, panel_id, orientation) in enumerate(staged):
        conf = b.get("confidence")
        regions.append(TextRegion(
            x=int(b["x"]), y=int(b["y"]), w=int(b["w"]), h=int(b["h"]),
            reading_order=order, language=source_language,
            confidence=float(conf) if conf is not None else None,
            orientation=orientation, panel_id=panel_id,
            kind=b.get("kind", "bubble"), kind_confidence=float(b.get("kind_confidence", 0.0)),
            page_id=page_id, kind_rule=b.get("kind_rule"), detector_label=b.get("label"),
            detector_labels=tuple(b.get("member_labels") or ((b["label"],) if b.get("label") else ())),
            ink_contrast=b.get("ink_contrast"), ink_floor=b.get("ink_floor"),
            light_share=b.get("light_share"), skip=bool(b.get("skip"))))
    return regions
