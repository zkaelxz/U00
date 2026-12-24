"""
sources/chapter_order.py -- sorting chapter lists the way a reader
expects.

"Chapter 1, 2, 10" -- not "1, 10, 2". Understands CJK chapter markers
(第1章 / 第十章 / 第001話 / 제3화), full-width digits, fractional
chapters (10.5), and the common non-numeric parts (Prologue, Interlude,
Side Story, Epilogue...). The original title is never changed; sorting
only adds a normalized key alongside it.

Imports and chapter lists go through reading_order, which keeps the
adapter's (the site's) order and sorts only for adapters that opt out.
"""

import re
import unicodedata
from collections import Counter

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "兩": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000, "万": 10000, "萬": 10000}
_CN_CHARS = "".join(_CN_DIGITS) + "".join(_CN_UNITS)

# Sections that come before chapter 1 / after the last chapter, and
# extras ("Side Story", "Interlude", "番外"), which sort after the main run.
_BEFORE = re.compile(r"prologue|序章|序幕|楔子|序|프롤로그|プロローグ|前日谭|前日談", re.I)
_AFTER_MAIN = re.compile(r"epilogue|终章|終章|尾声|尾聲|完结|完結|에필로그|エピローグ", re.I)
_EXTRA = re.compile(r"side ?story|extra|special|bonus|interlude|omake|番外|特别篇|特別篇|外传|外傳|"
                    r"외전|특별편|おまけ|幕間|间章|間章", re.I)

_MARKER_NUM = re.compile(
    r"(?:第\s*([0-9]+(?:\.[0-9]+)?|[" + _CN_CHARS + r"]+)\s*[章话話回集卷部篇节節幕])"
    r"|(?:제?\s*([0-9]+(?:\.[0-9]+)?)\s*[화장권])"
    r"|(?:(?:chapter|chap|ch|episode|ep|vol|volume)\.?\s*([0-9]+(?:\.[0-9]+)?))",
    re.I)
_BARE_NUM = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_VOLUME = re.compile(r"(?:第\s*([0-9]+|[" + _CN_CHARS + r"]+)\s*[卷部])|(?:vol(?:ume)?\.?\s*([0-9]+))", re.I)


def cn_to_int(s: str):
    """Chinese numerals to int: 十 -> 10, 二十三 -> 23, 一百零五 -> 105,
    also plain digit runs like 〇〇七 -> 7. None if it isn't one."""
    if not s:
        return None
    if all(ch in _CN_DIGITS for ch in s):
        return int("".join(str(_CN_DIGITS[ch]) for ch in s))
    total, section, number = 0, 0, 0
    for ch in s:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
            else:
                section += (number or 1) * unit
            number = 0
        else:
            return None
    return total + section + number


def number_value(tok: str):
    if tok is None:
        return None
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", tok):
        return float(tok)
    v = cn_to_int(tok)
    return float(v) if v is not None else None


def chapter_number(title: str):
    """The chapter's number, or None if the title has none."""
    t = unicodedata.normalize("NFKC", title or "")
    # A volume marker's number isn't the chapter number ("第2卷 第5话" is chapter 5).
    stripped = _VOLUME.sub(" ", t)
    for m in _MARKER_NUM.finditer(stripped):
        n = number_value(next(g for g in m.groups() if g is not None))
        if n is not None:
            return n
    m = _BARE_NUM.search(stripped)
    return float(m.group(1)) if m else None


def volume_number(title: str):
    t = unicodedata.normalize("NFKC", title or "")
    m = _VOLUME.search(t)
    if not m:
        return None
    return number_value(next(g for g in m.groups() if g is not None))


def sort_key(title: str, position: int = 0) -> tuple:
    """(bucket, volume, number, position). Buckets: 0 prologue, 1 the
    numbered run, 2 epilogue, 3 extras/side stories (by their own number
    if they have one, else where the source listed them). `position` is
    the entry's original index, which keeps ties and unnumbered entries
    stable."""
    t = unicodedata.normalize("NFKC", title or "")
    num = chapter_number(t)
    vol = volume_number(t)
    vol = vol if vol is not None else 0.0
    if num is None and _BEFORE.search(t):
        return (0, vol, 0.0, position)
    if _EXTRA.search(t):
        return (3, vol, float("inf") if num is None else num, position)
    if num is None and _AFTER_MAIN.search(t):
        return (2, vol, 0.0, position)
    return (1, vol, float("inf") if num is None else num, position)


def sort_chapters(chapters, key=lambda c: c.title):
    """Returns a new list sorted by sort_key, and fills each item's
    `sort_key` attribute when it has one. The titles are untouched."""
    items = list(chapters)
    keyed = []
    for i, c in enumerate(items):
        k = sort_key(key(c), i)
        if hasattr(c, "sort_key"):
            try:
                c.sort_key = k
            except AttributeError:
                pass
        keyed.append((k, c))
    keyed.sort(key=lambda kc: kc[0])
    return [c for _, c in keyed]


def reading_order(adapter, chapters):
    """The chapters in the order to import and list them: the adapter's own
    (the source site's) unless it says its listing isn't in reading order
    (`chapters_in_site_order` False), in which case natural order within
    each section."""
    chapters = list(chapters)
    if getattr(adapter, "chapters_in_site_order", True):
        return chapters
    return sort_chapters_grouped(chapters)


def sort_chapters_grouped(chapters):
    """Like sort_chapters, but keeps a source's own sections (单话 /
    单行本 / 番外篇...) together in the order the source lists them, and
    sorts naturally within each -- so volume 1 doesn't get interleaved
    with chapter 1."""
    groups = {}
    for c in chapters:
        groups.setdefault(getattr(c, "group", ""), []).append(c)
    out = []
    for items in groups.values():
        out.extend(sort_chapters(items))
    return out


# A title that names a season or one half of a split chapter says more than its number, so
# it is only ever matched as exact text.
_SPLIT = re.compile(r"season|第\s*\S{1,4}\s*[季期]|\bs\d+\s*e\d+|[(（\[]\s*[上中下前后後]|part\s*\d|[上中下前后後]篇|[上中下]\s*$", re.I)


# Text past either limit is no chapter title. Normalizing it and the number patterns take quadratic
# time on it, and a float can't tell two numbers that long apart.
_MAX_TITLE = 300
_TOO_MANY_DIGITS = re.compile(r"[0-9]{16}")


def chapter_key(title: str) -> str | None:
    """What two listings of the same chapter share: "n:<volume>:<number>" when the title names
    a chapter with a chapter marker (or is just a number), else "t:" and its normalized text.
    None for an empty title. Anything that can't be told apart safely (seasons, split chapters,
    prologues, extras, a stray number) stays exact text, because a false match would mark a
    chapter as already saved when it is not."""
    listed = " ".join((title or "").split())
    if not listed:
        return None
    # One character can normalize to eighteen, so both lengths count.
    t = listed if len(listed) > _MAX_TITLE else " ".join(unicodedata.normalize("NFKC", listed).split())
    if len(t) > _MAX_TITLE:
        return f"t:{listed.casefold()}"
    text_key = f"t:{t.casefold()}"
    if (_TOO_MANY_DIGITS.search(t) or _SPLIT.search(t) or _BEFORE.search(t)
            or _AFTER_MAIN.search(t) or _EXTRA.search(t)):
        return text_key
    stripped = _VOLUME.sub(" ", t)
    marked = _MARKER_NUM.search(stripped)
    bare = re.fullmatch(r"\s*[0-9]+(?:\.[0-9]+)?\s*", stripped)
    number = chapter_number(t) if (marked or bare) else None
    if number is None:
        return text_key
    return f"n:{_plain_number(volume_number(t) or 0.0)}:{_plain_number(number)}"


def _plain_number(value: float) -> str:
    return str(int(value)) if value.is_integer() else repr(value)


def match_chapters(old_titles, new_titles):
    """Pairs two chapter lists by chapter_key. Takes titles in listing order and returns
    (pairs, old_only, new_only) as index lists into them. A key that appears more than once
    on either side pairs nothing: the two sites list in different orders, so guessing which
    is which could mark an unsaved chapter as saved."""
    def index(titles):
        by_key = {}
        for i, t in enumerate(titles):
            k = chapter_key(t)
            if k is not None:
                by_key.setdefault(k, []).append(i)
        return by_key
    old_by, new_by = index(old_titles), index(new_titles)
    pairs = sorted((o[0], new_by[k][0]) for k, o in old_by.items()
                   if len(o) == 1 and len(new_by.get(k, ())) == 1)
    paired_old = {i for i, _ in pairs}
    paired_new = {j for _, j in pairs}
    return (pairs, [i for i in range(len(old_titles)) if i not in paired_old],
            [j for j in range(len(new_titles)) if j not in paired_new])


def ambiguous_count(old_titles, new_titles) -> int:
    """How many of the new list's chapters match_chapters left out only because their key is
    listed more than once on either side."""
    old = Counter(chapter_key(t) for t in old_titles)
    new = Counter(chapter_key(t) for t in new_titles)
    return sum(n for k, n in new.items() if k is not None and old[k] and (n > 1 or old[k] > 1))
