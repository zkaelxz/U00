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
from difflib import SequenceMatcher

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
_DRAWN_NUMERAL = re.compile(r"(?<=\d)(?=[¹²³¼-¾⁰-⁹⅐-ↈ①-⒛⓪-⓿❶-➓㉑-㉟㊱-㊿])")


def _normal(title: str) -> str:
    """NFKC, which on its own reads 5① as 51 and 5½ as 51/2."""
    return unicodedata.normalize("NFKC", _DRAWN_NUMERAL.sub(" ", title or ""))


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
    t = _normal(title)
    # A volume marker's number isn't the chapter number ("第2卷 第5话" is chapter 5).
    stripped = _VOLUME.sub(" ", t)
    for m in _MARKER_NUM.finditer(stripped):
        n = number_value(next(g for g in m.groups() if g is not None))
        if n is not None:
            return n
    m = _BARE_NUM.search(stripped)
    return float(m.group(1)) if m else None


def volume_number(title: str):
    t = _normal(title)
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
    t = _normal(title)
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
# it is only ever matched as exact text. other_part tells the halves apart that this can't see.
_SPLIT = re.compile(r"season|第\s*\S{1,4}\s*[季期]|\bs\d+\s*e\d+|[(（\[]\s*[上中下前后後]|part\s*\d|[上中下前后後][篇編编]|[상중하전후]편|[上中下]\s*$", re.I)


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
    t = listed if len(listed) > _MAX_TITLE else " ".join(_normal(listed).split())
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


# How a title says which part of its chapter it is, once _words has read it: 1, b, 前, first.
_PART = re.compile(r"[0-9]{1,2}|[a-z]|[上中下前後상중하전후]|first|second|latter")
# What stands beside that: 前編, その2, パート2, 전편, half of.
_BESIDE_PART = frozenset("編编篇集部半巻卷편반부そのノ其之パート파트") | {"part", "pt", "half", "of"}
_READ_AS = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "one": "1", "two": "2", "three": "3",
            "four": "4", "后": "後"}
# v2 is the same chapter released again, so it stays one word that is no part.
_WORD = re.compile(r"v[0-9]+|[0-9]+|[" + _CN_CHARS + r"]+|[a-z]+|[^\W\d_]")


def _words(title: str) -> list:
    """What a title says besides its chapter's number, numerals as digits."""
    t = _normal(title[:_MAX_TITLE]).casefold()
    if len(t) > _MAX_TITLE or _TOO_MANY_DIGITS.search(t) or _BARE_NUM.fullmatch(t.strip()):
        return []
    words = _WORD.findall(_MARKER_NUM.sub(" ", _VOLUME.sub(" ", t), count=1))
    # 弐 and ❷ are numerals too, one at a time.
    return [_READ_AS.get(w) or (str(cn_to_int(w)) if w[0] in _CN_CHARS else
                                f"{unicodedata.numeric(w):g}" if len(w) == 1 and w.isnumeric() else w) for w in words]


def _only_part(words: list) -> bool:
    return (any(_PART.fullmatch(w) for w in words)
            and all(w in _BESIDE_PART or _PART.fullmatch(w) for w in words))


def other_part(a: str, b: str) -> bool:
    """Whether two titles with one chapter_key are different parts of a split chapter, or one of them a
    part of the other: nothing differs but 前編 and 後編, ① and ②, or a (2) only one of them has. An
    arc's numbers, which another site's title can leave out along with its name, don't count."""
    ours, theirs = _difference(a, b)
    return _only_part(ours + theirs)


def _difference(a: str, b: str) -> tuple[list, list]:
    x, y = _words(a), _words(b)
    head, tail = _same_ends(x, y)
    return x[head:len(x) - tail], y[head:len(y) - tail]


def _same_ends(a, b) -> tuple[int, int]:
    """How many items two lists share from the start, and how many of the rest from the end."""
    shortest = min(len(a), len(b))
    head = next((i for i in range(shortest) if a[i] != b[i]), shortest)
    return head, next((i for i in range(shortest - head) if a[-1 - i] != b[-1 - i]), shortest - head)


def match_chapters(old_titles, new_titles):
    """Pairs two chapter lists by chapter_key. Takes titles in listing order and returns
    (pairs, old_only, new_only) as index lists into them. A key that appears more than once
    on either side pairs nothing: the two sites list in different orders, so guessing which
    is which could mark an unsaved chapter as saved. Nor do two parts of one chapter pair."""
    return _pair_up(old_titles, new_titles, chapter_key, other_part)


def _pair_up(old_titles, new_titles, key, differ=lambda a, b: False):
    def index(titles):
        by_key = {}
        for i, t in enumerate(titles):
            k = key(t)
            if k is not None:
                by_key.setdefault(k, []).append(i)
        return by_key
    old_by, new_by = index(old_titles), index(new_titles)
    pairs = sorted((o[0], new_by[k][0]) for k, o in old_by.items()
                   if len(o) == 1 and len(new_by.get(k, ())) == 1
                   and not differ(old_titles[o[0]], new_titles[new_by[k][0]]))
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


# Lining up two lists takes time for every pair of equal titles in the part that changed. Past this
# many the titles say nothing anyway: hundreds of chapters share one.
_MAX_EQUAL_PAIRS = 100_000
_LEADING_NUM = re.compile(r"^\W*[0-9]+(?:\.[0-9]+)?(?:\s*[章话話回集卷部篇节節幕화장권]|(?=\W|$))")


def follow_renumbering(old_titles, new_titles):
    """Which chapter of an earlier listing each one listed now is, for a site whose chapter ids are only
    places in its list. Takes titles in listing order and returns ([old index or None per new title],
    {indexes of those without one that may not be new}): only what comes after everything listed before is
    surely new. One in the middle can have been taken down and put back, and one where another stood can be
    that one renamed. None when too little of the list still reads the same: a site that renamed
    everything would otherwise look like one full of new chapters."""
    old, new = [_folded(t) for t in old_titles], [_folded(t) for t in new_titles]
    head, tail = _same_ends(old, new)
    was: list = [None] * len(new)
    was[:head] = range(head)
    was[len(new) - tail:] = range(len(old) - tail, len(old))

    old_end, new_end = len(old) - tail, len(new) - tail
    # Between those by name: a number in a title changes when a chapter is added or removed before it.
    old[head:old_end] = map(_name, old_titles[head:old_end])
    new[head:new_end] = map(_name, new_titles[head:new_end])
    counts = Counter(new[head:new_end])
    if sum(counts[t] for t in old[head:old_end]) > _MAX_EQUAL_PAIRS:
        return None
    changed = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old[head:old_end], new[head:new_end],
                                               autojunk=False).get_opcodes():
        if tag == "equal":
            was[head + j1:head + j2] = range(head + i1, head + i2)
        else:
            changed.append((range(head + i1, head + i2), range(head + j1, head + j2)))

    # A chapter put somewhere else looks like one gone from there and one new here.
    gone, come = [i for olds, _ in changed for i in olds], [j for _, news in changed for j in news]
    pairs, left_out, _ = _pair_up([old[i] for i in gone], [new[j] for j in come], _folded)
    for o, n in pairs:
        was[come[n]] = gone[o]
    unmatched = {gone[o] for o in left_out}

    renamed: list = []
    unsure: set = set()
    for olds, news in changed:
        left, fresh = [i for i in olds if i in unmatched], [j for j in news if was[j] is None]
        while left and fresh and _renamed(old_titles[left[0]], new_titles[fresh[0]]):
            was[fresh.pop(0)] = left.pop(0)
        while left and fresh and _renamed(old_titles[left[-1]], new_titles[fresh[-1]]):
            was[fresh.pop()] = left.pop()
        if len(left) == len(fresh) and fresh and fresh[-1] + 1 < len(new):
            # As many as before, with a chapter that stayed after them: these were given other titles.
            renamed += zip(fresh, left)
        elif left:
            unsure.update(fresh)
    if 2 * sum(i is not None for i in was) < min(len(old), len(new)):
        return None
    for j, i in renamed:
        was[j] = i
    last = max((j for j, i in enumerate(was) if i is not None), default=0)
    return was, unsure | {j for j in range(last) if was[j] is None}


def _folded(title: str) -> str | None:
    return " ".join((title or "").split()).casefold() or None


def _name(title: str) -> str | None:
    """A title without its chapter number, or all of it when nothing else is in it, or only which part
    of that chapter it is."""
    t = _normal((title or "")[:_MAX_TITLE])
    if len(t) > _MAX_TITLE or _TOO_MANY_DIGITS.search(t) or _only_part(_words(title or "")):
        return _folded(title)
    bare = _LEADING_NUM.sub(" ", _MARKER_NUM.sub(" ", t), count=1)
    return _folded(re.sub(r"^[\W_]+|[\W_]+$", "", bare)) or _folded(title)


def own_name(title: str) -> str | None:
    """What a title says besides its chapter's number, or None when it says nothing else."""
    name = _name(title)
    return None if name == _folded(title) else name


def _renamed(old: str, new: str) -> bool:
    """Whether a title standing in another's place still names the same chapter: by its number, or by
    the old title with something added or taken away."""
    a, b = chapter_key(old), chapter_key(new)
    if a is None or b is None:
        return True
    ours, theirs = _difference(old, new)
    if ours and theirs and _only_part(ours + theirs):
        return False
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    # A word or two can be in any title.
    return shorter.startswith("t:") and longer.startswith("t:") and len(shorter) > 4 and shorter[2:] in longer
