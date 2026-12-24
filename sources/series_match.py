"""sources/series_match.py -- whether two sites list the same series: names, authors and chapters scored and put in tiers. No I/O."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache

from glossary import glossary_phonetic as phonetic
from sources import chapter_order, query_variants, registry

# --- Tunables (the one place for the numbers) -------------------------------
# One name with something added to it is a subtitle, a translator's note or a sequel. Likely
# enough to show, but too low for a strong match even with the same author and every chapter: a
# sequel has both. A shorter start than this says nothing.
ADDED_TO = 0.79
PREFIX_MIN_CHARS, PREFIX_MIN_CHARS_CJK = 4, 2
# Sounding the same in two scripts is a hint, never proof.
PHONETIC_CEILING, SOUNDS_ALIKE = 0.9, 0.8
# "Room 404" is a name, "Room 2" may be a sequel.
MAX_SEQUEL_NUMBER = 20
# A site's page decides how many titles it lists, how long they are and how many names one holds.
MAX_NAME_CHARS, MAX_NAMES, MAX_NAMES_IN_TITLE = 200, 20, 4

AUTHOR_WEIGHT, CHAPTER_WEIGHT = 0.10, 0.15
# Of a match with fewer than two signs: the same title, the same author, most of the chapters.
# Chapters pair by number, so on their own they fit any series that is long enough.
UNPROVEN_CEILING = 0.84
MOST_CHAPTERS = 0.5
TIERS = (("strong", 0.85), ("possible", 0.60), ("weak", 0.45))

# What the search job reads from other sites to check its best candidates.
VERIFY_TOP = 5
VERIFY_MIN_TITLE = 0.6
VERIFY_MAX_REQUESTS = 10   # not counting redirects
VERIFY_REQUESTS_EACH = 4   # a long list is split over pages; one of those must not use up the rest
VERIFY_SECONDS_EACH = 30.0
MAX_CHAPTERS = 10_000      # comparing can't be cancelled, and takes a few seconds for this many odd titles
MAX_SHOWN = 40

SAME_AUTHOR = 0.85
FEW_CHAPTERS = 0.8         # a smaller share of the known chapters is pointed out
SAME_NUMBERING = 0.5       # of the shorter list; below it the two sites count differently

# "(Re)Lit" is one word.
_BRACKETED = re.compile(r"\[[^\[\]]*\]|\([^()]*\)(?![a-z0-9])|【[^【】]*】|「[^「」]*」", re.I)
_BRACKETS = re.compile(r"[\[\]()【】「」]")
_NOISE_LATIN, _NOISE_HANGUL = "raw|manga|manhwa|manhua|webtoon|comic", "만화|웹툰"
_NOISE_HAN_KANA = "漫画|漫畫|连载|連載|完结|完結|无删减|無刪減|コミック"
_NOISE_CJK = f"{_NOISE_HAN_KANA}|{_NOISE_HANGUL}"
# At the front only when set off from the name: 漫画家, "Comic Lanterns" and 웹툰 작가 are names. At the
# end Chinese sites write it straight after the name (纸灯笼街漫画), but 少女漫画 is a name too.
_LEADING_NOISE = re.compile(
    rf"^[\W_]*(?:(?:{_NOISE_LATIN}|{_NOISE_HANGUL})(?:\s*[:|~–—]|\s+-\s)"
    rf"|(?:{_NOISE_LATIN})\s+(?=[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3])"
    rf"|(?:{_NOISE_HAN_KANA})(?![^\W_]))", re.I)
_TRAILING_NOISE = re.compile(
    rf"(?:[\s:|/~–—-]*(?<![^\W_])(?:{_NOISE_LATIN}|{_NOISE_CJK})|(?<=[^\W_]{{3}})(?:{_NOISE_CJK}))[\W_]*$", re.I)
# Says that a listing is not the series itself, in whatever script and whether in brackets or after a slash.
_SPIN_OFF = re.compile(
    r"\W*(?:(?:side|after|bonus)[ -]?stor(?:y|ies)|spin[ -]?offs?|gaiden|extras|prequel|sequel"
    r"|[外前后後][传傳伝]|番外[篇編编]?|续集|續集|スピンオフ|외전|번외편?|스핀오프)\W*", re.I)
_SPACED_SLASH, _SLASH = re.compile(r"\s+[/|／｜]\s+"), re.compile(r"[/|／｜]")
_LETTER = re.compile(r"[^\W\d_]")

_CJK_NUMBER = "[0-9]{1,3}|[零〇一二两兩三四五六七八九十百]{1,4}"
_WORDS = {"ii": 2, "iii": 3, "iv": 4, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
          "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
_SEASON = re.compile(
    r"(?:(?<![a-z0-9])(?:season|part)|シーズン|시즌)\s*([0-9]{1,2}|ii|iii|iv|one|two|three|four|five)(?![a-z0-9])"
    r"|(?<![a-z0-9])(?:([0-9]{1,2})(?:st|nd|rd|th)|(first|second|third|fourth|fifth))\s+season(?![a-z0-9])"
    # 第七部队 is a unit and 第一期生 a class, not a season.
    rf"|第\s*({_CJK_NUMBER})\s*(?:季|期(?!生)|部(?![队隊门門分族落])|シーズン)"
    r"|(?:제\s*)?([0-9]{1,2})\s*(?:季|期(?!生)|시즌|[부기](?![가-힣]))"
    r"|(?<![a-z0-9])s([0-9]{1,2})(?![a-z0-9])", re.I)
# At the end of the name or before its subtitle: "Name 2", "Name 3rd", "Name II: Dawn", but not "Name 1/2" or "Name 7:05".
_SEQUEL = re.compile(r"(?:(?<![0-9./⁄])(?<![0-9]:)([0-9]{1,2})(?:st|nd|rd|th)?|(?<![a-z])(ii|iii|iv))"
                     r"(?=$|\s*[:~–—](?![0-9])|\s+-\s)", re.I)
# "No. 7" and "the 3rd" are part of a name.
_NUMBER_SIGN = re.compile(r"(?:(?<![a-z0-9])(?:no\.?|the)|#)\s*$", re.I)
# A colon parts a name from its label: 作者:张三.
_AUTHOR_SEPARATORS = re.compile(r"[,、/|&;:]+")


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Name:
    clean: str          # without decorations and season marker, readable
    folded: str         # what is compared
    script: str
    season: frozenset   # season or sequel numbers; season 1 is the same as none given


def _number(token: str) -> int:
    value = _WORDS.get(token.lower()) or chapter_order.number_value(token)
    return int(value or 0)


def _strip_noise(text: str) -> str:
    before = None
    while text != before:
        before = text
        text = _TRAILING_NOISE.sub("", _LEADING_NOISE.sub("", text))
    return " ".join(text.split())


def _bare(text: str) -> str:
    """Normalized `text` without season markers and decorations; "" when it is nothing else."""
    unmarked = _SEASON.sub(" ", text)
    # Some titles are written inside brackets.
    named = _BRACKETED.sub(lambda m: m[0] if _SPIN_OFF.fullmatch(m[0]) else " ", unmarked)
    return next((c for c in (_strip_noise(named), _strip_noise(_BRACKETS.sub(" ", unmarked)))
                 if registry.normalize_title(c)), "")


def _name(text: str) -> _Name:
    return _parsed(text[:MAX_NAME_CHARS])


@lru_cache(maxsize=4096)
def _parsed(text: str) -> _Name:
    text = unicodedata.normalize("NFKC", text)
    season = {_number(next(g for g in m.groups() if g)) for m in _SEASON.finditer(text)}
    # Some titles are a noise word: those stay whole.
    clean = _bare(text) or " ".join(text.split())
    sequel = _SEQUEL.search(clean)
    before = clean[:sequel.start()] if sequel else ""
    if sequel and registry.normalize_title(before) and not _NUMBER_SIGN.search(before):
        number = _number(next(g for g in sequel.groups() if g))
        if number <= MAX_SEQUEL_NUMBER:
            season.add(number)
            clean = before.strip() + clean[sequel.end():]
    script = query_variants.script_of(clean)
    folded = registry.fold_key(clean)
    if script == "latin":
        # Sites differ in whether they write a long vowel as ō or o.
        folded = "".join(c for c in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(c))
    return _Name(clean, folded, script, frozenset(season - {0, 1}))


def names_in(title: str) -> list:
    """The names a title holds: two in "English / 中文" and "Name / Side Story", one in "Left/right"
    and "Lantern 1/2". A part that names nothing ("Raw", "Season 2") is left out."""
    title = (title or "")[:MAX_NAME_CHARS]
    parts = _SPACED_SLASH.split(title, MAX_NAMES_IN_TITLE - 1)
    if len(parts) == 1:
        parts = _SLASH.split(title, MAX_NAMES_IN_TITLE - 1)
        if len({query_variants.script_of(p) for p in parts}) == 1:
            return [title]
    if not all(_LETTER.search(p) for p in parts):
        return [title]
    return [p for p in parts if _bare(unicodedata.normalize("NFKC", p))] or [title]


def translations_in(title: str) -> list:
    """The names in a title that each stand for all of it: both in "English / 中文". Of two in one
    script the second may be a subtitle, and the first alone another series, so those stay together."""
    names = names_in(title)
    return names if len({query_variants.script_of(n) for n in names}) == len(names) else [title]


def _names(title: str) -> list:
    names = [_name(n) for n in names_in(title)]
    # Said in one language, or on its own, a season holds for the whole title.
    season = _name(title).season.union(*(n.season for n in names))
    return [replace(n, season=season) for n in names]


def search_text(name: str) -> str:
    """`name` as another site should be asked for it: without decorations or a season marker,
    because sites that split a series spell the marker differently."""
    return _name(name or "").clean


@lru_cache(maxsize=4096)
def _sound(folded: str, language: str) -> str:
    return phonetic.phonetic_key(folded, language)[:phonetic.MAX_KEY_LEN]


def _dice(a: str, b: str) -> float:
    pairs_a, pairs_b = (Counter(zip(s, s[1:])) for s in (a, b))
    total = pairs_a.total() + pairs_b.total()
    return 2 * (pairs_a & pairs_b).total() / total if total else 0.0


def _spelling_score(a: _Name, b: _Name) -> float:
    score = _dice(a.folded, b.folded)
    short, long = sorted((a.folded, b.folded), key=len)
    if short not in long:
        return score
    needed = PREFIX_MIN_CHARS if a.script == "latin" else PREFIX_MIN_CHARS_CJK
    return ADDED_TO if len(short) >= needed and long.startswith(short) else min(score, ADDED_TO)


def _sound_score(a: _Name, b: _Name) -> float | None:
    """None when the names can't be compared because a reading library is missing here."""
    scripts = {a.script, b.script}
    # Han text alone doesn't say whether it is Chinese or Japanese.
    languages = ("ja",) if "kana" in scripts else ("zh", "ja") if "han" in scripts else ("ko",)
    best, unread = 0.0, False
    for language in languages:
        try:
            x, y = _sound(a.folded, language), _sound(b.folded, language)
        except phonetic.PhoneticUnavailable:
            unread = True
            continue
        # As in the glossary: with so few sounds, one slip is another name.
        long_enough = min(len(x), len(y)) >= phonetic.MIN_FUZZY_KEY_LEN
        best = max(best, 1 - phonetic.key_distance(x, y) if long_enough else float(x == y != ""))
    # The reading that is missing may have been the right one.
    return None if unread and best < SOUNDS_ALIKE else min(best, PHONETIC_CEILING)


def _name_score(a: _Name, b: _Name) -> float | None:
    if not a.folded or not b.folded:
        return None
    if a.folded == b.folded:
        return 1.0
    return _spelling_score(a, b) if a.script == b.script else _sound_score(a, b)


def _titles_score(ours: list, theirs: list) -> float:
    """How well two titles fit, each given as the names it holds."""
    pairs = [(score, a, b) for a in ours for b in theirs if (score := _name_score(a, b)) is not None]
    if not pairs:
        return 0.0
    score, *matched = max(pairs, key=lambda pair: pair[0])
    # "Name / Side Story" is not "Name", and two titles that end in "/ Official" share a tag, not a name.
    for names, others in ((ours, theirs), (theirs, ours)):
        for name in names:
            same_script = {o.folded for o in others if o.script == name.script}
            if name in matched or name.folded in same_script:
                continue
            if same_script or _SPIN_OFF.fullmatch(name.clean):
                return min(score, ADDED_TO)
    return score


def title_score(wanted, names) -> float:
    """0 to 1: how well the best of one listing's `names` fits the best of the `wanted` ones,
    which are given most trusted first. Another season is another series: 0."""
    theirs = [_names(t) for t in names[:MAX_NAMES] if t]
    their_season = next((t[0].season for t in theirs if t[0].season), frozenset())
    best, season = 0.0, frozenset()
    for ours in (_names(t) for t in wanted[:MAX_NAMES] if t):
        # A series followed as season 2 is still season 2 where the Library's name doesn't say so.
        season = ours[0].season or season
        if season == their_season:
            best = max(best, *(_titles_score(ours, t) for t in theirs), 0.0)
    return best


def _authors(texts) -> list:
    texts = [unicodedata.normalize("NFKC", t[:MAX_NAME_CHARS]) for t in texts[:MAX_NAMES] if t]
    # A comma may part two people or one person's names, so the whole text is compared too.
    names = [n for t in texts for n in (t, *_AUTHOR_SEPARATORS.split(t)) if n.strip()]
    # Family name first or last: "Li Wei" and "Wei Li".
    names += [" ".join(reversed(words)) for n in names if len(words := n.split()) == 2]
    return [_name(n) for n in names[:MAX_NAMES]]


def _author_pair(a: _Name, b: _Name) -> float | None:
    score = _name_score(a, b)
    if score is not None and score >= SOUNDS_ALIKE and a.script != b.script:
        # A reading rarely comes out letter for letter: 张三 and "Zhang San" score 0.83.
        return max(score, SAME_AUTHOR)
    return score


def author_score(wanted, authors) -> float | None:
    """title_score for author names; None when either side names nobody, or nobody comparable."""
    ours, theirs = _authors(wanted), _authors(authors)
    return max((s for a in ours for b in theirs if (s := _author_pair(a, b)) is not None), default=None)


# ---------------------------------------------------------------------------
# Chapters
# ---------------------------------------------------------------------------

def _last_number(titles) -> float | None:
    keys = [chapter_order.chapter_key(t) or "" for t in titles]
    return max((float(k.rsplit(":", 1)[1]) for k in keys if k.startswith("n:")), default=None)


def _chapter_flags(known, listed, matched: int) -> list:
    flags = []
    if matched < FEW_CHAPTERS * len(known):
        flags.append(f"Only {matched} of your {len(known)} chapters match")
    ours, theirs = _last_number(known), _last_number(listed)
    if matched < SAME_NUMBERING * min(len(known), len(listed)):
        flags.append("The chapters are numbered differently")
    elif ours is not None and theirs is not None and theirs < ours:
        flags.append("Stops before the last chapter you have")
    return flags


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Wanted:
    """The series being moved, as this PC has it stored."""
    names: tuple            # most trusted first
    authors: tuple = ()
    chapters: tuple = ()    # titles
    typed: tuple = ()       # names the person searched for instead, judged on their own


@dataclass(frozen=True)
class Verdict:
    title: float
    score: float
    reasons: tuple          # why it is offered, a few words each
    flags: tuple            # what to look at before moving

    @property
    def tier(self) -> str | None:
        """strong / possible / weak, or None for a match too poor to show."""
        return next((name for name, low in TIERS if round(self.score, 4) >= low), None)


def judge(wanted: Wanted, names, authors=(), chapters=None) -> Verdict:
    """How likely a listing is the wanted series. `chapters` (titles) None: the listing was not
    opened, so only its name counts. A part that can't be compared leaves its share to the title."""
    title = max(title_score(wanted.names, names), title_score(wanted.typed, names))
    reasons, flags = ["Same title" if title == 1.0 else "Similar title"], []
    author = None if chapters is None else author_score(wanted.authors, authors)
    known = [] if chapters is None else [t for t in wanted.chapters if t]
    score, title_share, signs, ceiling = 0.0, 1.0, int(title == 1.0), 1.0
    if author is not None:
        score, title_share = AUTHOR_WEIGHT * author, title_share - AUTHOR_WEIGHT
        if author >= SAME_AUTHOR:
            signs += 1
            reasons.append("same author")
        else:
            ceiling = UNPROVEN_CEILING
            # Both are shown, because a site may only spell the same name differently.
            listed, own = (", ".join(a for a in side[:MAX_NAMES] if a)[:MAX_NAME_CHARS] for side in (authors, wanted.authors[:1]))
            flags.append(f"Lists the author as {listed}, not {own}")
    if known:
        matched = len(chapter_order.match_chapters(known, chapters)[0])
        score, title_share = score + CHAPTER_WEIGHT * matched / len(known), title_share - CHAPTER_WEIGHT
        flags += _chapter_flags(known, chapters, matched)
        if matched >= MOST_CHAPTERS * len(known):
            signs += 1
        if matched >= FEW_CHAPTERS * len(known):
            reasons.append(f"{matched} of {len(known)} chapters match")
    if signs < 2:
        ceiling = UNPROVEN_CEILING
    return Verdict(title, min(score + title_share * title, ceiling), tuple(reasons), tuple(flags))
