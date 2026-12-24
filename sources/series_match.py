"""sources/series_match.py -- whether two sites list the same series: names, authors and chapters scored and put in tiers. No I/O."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from glossary import glossary_phonetic as phonetic
from sources import chapter_order, query_variants, registry

# --- Tunables (the one place for the numbers) -------------------------------
# One name starting with the other is usually a subtitle or a translator's note, so it stays a
# likely match however long the rest is. A shorter start than this says nothing.
PREFIX_FLOOR = 0.8
PREFIX_MIN_CHARS, PREFIX_MIN_CHARS_CJK = 4, 2
# Sounding the same in two scripts is a hint, never proof.
PHONETIC_CEILING, SOUNDS_ALIKE = 0.9, 0.8
# "Room 404" is a name, "Room 2" may be a sequel.
MAX_SEQUEL_NUMBER = 20
MAX_NAME_CHARS = 200

AUTHOR_WEIGHT, CHAPTER_WEIGHT = 0.10, 0.15
# A name alone never makes a strong match.
NAME_ONLY_CEILING = 0.84
TIERS = (("strong", 0.85), ("possible", 0.60), ("weak", 0.45))

# What the search job reads from other sites to check its best candidates.
VERIFY_TOP = 5
VERIFY_MIN_TITLE = 0.6
VERIFY_MAX_REQUESTS = 10
VERIFY_REQUESTS_EACH = 4   # a long list is split over pages; one of those must not use up the rest
VERIFY_SECONDS_EACH = 30.0
MAX_SHOWN = 40

SAME_AUTHOR, OTHER_AUTHOR = 0.85, 0.45
FEW_CHAPTERS = 0.8         # a smaller share of the known chapters is pointed out
SAME_NUMBERING = 0.5       # of the shorter list; below it the two sites count differently

_BRACKETED = re.compile(r"\[[^\[\]]*\]|\([^()]*\)|【[^【】]*】|「[^「」]*」")
_BRACKETS = re.compile(r"[\[\]()【】「」]")
_NOISE_LATIN = "raw|manga|manhwa|manhua|webtoon|comic"
_NOISE_CJK = "漫画|漫畫|连载|連載|完结|完結|无删减|無刪減|만화|웹툰|コミック"
_LEADING_NOISE = re.compile(rf"^[\W_]*(?:(?:{_NOISE_LATIN})(?![^\W_])|(?:{_NOISE_CJK}))", re.I)
_TRAILING_NOISE = re.compile(rf"(?:(?<![^\W_])(?:{_NOISE_LATIN})|(?:{_NOISE_CJK}))[\W_]*$", re.I)

_CJK_NUMBER = "[0-9]{1,3}|[零〇一二两兩三四五六七八九十百]{1,4}"
_SEASON = re.compile(
    r"(?:season|part|シーズン|시즌)\s*([0-9]{1,2}|ii|iii|iv)(?![0-9a-z])"
    r"|([0-9]{1,2})(?:st|nd|rd|th)\s+season"
    rf"|第\s*({_CJK_NUMBER})\s*(?:[季期部]|シーズン)"
    r"|(?:제\s*)?([0-9]{1,2})\s*(?:季|期(?!生)|부(?![가-힣])|시즌)"
    r"|(?<![0-9a-z])s([0-9]{1,2})(?![0-9a-z])", re.I)
_SEQUEL = re.compile(r"(?<![0-9.])([0-9]{1,2})$|(?<![a-z])(ii|iii|iv)$", re.I)
_ROMAN = {"ii": 2, "iii": 3, "iv": 4}
_AUTHOR_SEPARATORS = re.compile(r"[,、/&;]+")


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
    value = _ROMAN.get(token.lower()) or chapter_order.number_value(token)
    return int(value or 0)


def _strip_noise(text: str) -> str:
    before = None
    while text != before:
        before = text
        text = _TRAILING_NOISE.sub("", _LEADING_NOISE.sub("", text))
    return " ".join(text.split())


@lru_cache(maxsize=4096)
def _name(text: str) -> _Name:
    text = unicodedata.normalize("NFKC", text[:MAX_NAME_CHARS])
    season = {_number(next(g for g in m.groups() if g)) for m in _SEASON.finditer(text)}
    unmarked = _SEASON.sub(" ", text)
    # Some titles are written inside brackets, and some are a noise word: those stay whole.
    clean = next((c for c in (_strip_noise(_BRACKETED.sub(" ", unmarked)),
                              _strip_noise(_BRACKETS.sub(" ", unmarked))) if registry.normalize_title(c)),
                 " ".join(text.split()))
    sequel = _SEQUEL.search(clean)
    if sequel and registry.normalize_title(clean[:sequel.start()]):
        number = _number(sequel.group())
        if number <= MAX_SEQUEL_NUMBER:
            season.add(number)
            clean = clean[:sequel.start()].strip()
    script = query_variants.script_of(clean)
    folded = registry.fold_key(clean)
    if script == "latin":
        # Sites differ in whether they write a long vowel as ō or o.
        folded = "".join(c for c in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(c))
    return _Name(clean, folded, script, frozenset(season - {0, 1}))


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
    needed = PREFIX_MIN_CHARS if a.script == "latin" else PREFIX_MIN_CHARS_CJK
    return max(score, PREFIX_FLOOR) if len(short) >= needed and long.startswith(short) else score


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


def title_score(wanted, names) -> float:
    """0 to 1: how well the best of one listing's `names` fits the best of the `wanted` ones,
    which are given most trusted first. Another season is another series: 0."""
    theirs = [_name(n) for n in names if n]
    their_season = next((n.season for n in theirs if n.season), frozenset())
    best, season = 0.0, frozenset()
    for ours in (_name(n) for n in wanted if n):
        # A series followed as season 2 is still season 2 where the Library's name doesn't say so.
        season = ours.season or season
        if season == their_season:
            best = max(best, *(_name_score(ours, n) or 0.0 for n in theirs), 0.0)
    return best


def author_score(wanted, authors) -> float | None:
    """title_score for author names; None when either side names nobody, or nobody comparable."""
    # A comma may part two people or one person's names, so the whole text is compared too.
    ours, theirs = ([_name(n) for text in side if text for n in (text, *_AUTHOR_SEPARATORS.split(text)) if n.strip()]
                    for side in (wanted, authors))
    return max((s for a in ours for b in theirs if (s := _name_score(a, b)) is not None), default=None)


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
    if author is None and not known:
        return Verdict(title, min(title, NAME_ONLY_CEILING), tuple(reasons), ())
    score, title_share = 0.0, 1.0
    if author is not None:
        score, title_share = AUTHOR_WEIGHT * author, title_share - AUTHOR_WEIGHT
        if author >= SAME_AUTHOR:
            reasons.append("same author")
        elif author < OTHER_AUTHOR:
            flags.append("Lists another author: " + ", ".join(authors)[:MAX_NAME_CHARS])
    if known:
        matched = len(chapter_order.match_chapters(known, chapters)[0])
        score, title_share = score + CHAPTER_WEIGHT * matched / len(known), title_share - CHAPTER_WEIGHT
        flags += _chapter_flags(known, chapters, matched)
        if matched >= FEW_CHAPTERS * len(known):
            reasons.append(f"{matched} of {len(known)} chapters match")
    return Verdict(title, score + title_share * title, tuple(reasons), tuple(flags))
