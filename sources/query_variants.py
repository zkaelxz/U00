"""Per-source search text for Find & Add: which spelling of a title each site is asked for, and which sites a query skips."""
from __future__ import annotations

import re

_HANGUL = re.compile(r"[ᄀ-ᇿ㄰-㆏가-힯]")
_KANA = re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾟ]")
_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_LATIN = re.compile(r"[A-Za-z]")


def script_of(text: str) -> str:
    """The script that decides which sites can answer: hangul, kana, han (no kana or hangul) or latin/other."""
    if _HANGUL.search(text or ""):
        return "hangul"
    if _KANA.search(text or ""):
        return "kana"
    if _HAN.search(text or ""):
        return "han"
    return "latin"


def to_simplified(text: str) -> str:
    """Traditional to Simplified, only for Han-only text; unchanged when OpenCC isn't installed."""
    if script_of(text) != "han":
        return text
    try:
        import segment
        return segment.opencc_t2s().convert(text)
    except ImportError:
        return text


def _to_traditional(text: str) -> str:
    try:
        import segment
        return segment.opencc_s2t().convert(text)
    except ImportError:
        return text


# What each site language can read, best candidate first. Japanese titles written in kanji alone
# are valid for a Japanese site, so "han" is a fallback there.
_ACCEPTS = {"ko": ("hangul",), "ja": ("kana", "han"), "zh": ("han",), "en": ("latin",)}


def text_for(adapter, candidates: list) -> str | None:
    """The text to send `adapter`, or None when no candidate is in a script its site can use.
    `candidates[0]` is the person's own query; the rest are aliases of the same title."""
    langs = list(getattr(adapter, "languages", None) or [])
    if not langs:
        return candidates[0]
    scripts = {c: script_of(c) for c in candidates}
    for lang in langs:
        for wanted in _ACCEPTS.get(lang, ()):
            for c in candidates:
                if scripts[c] != wanted:
                    continue
                if lang == "zh":
                    return (_to_traditional(c) if getattr(adapter, "query_script", "hans") == "hant"
                            else to_simplified(c))
                return c
    # A Latin query keeps going to every site, as before aliases existed: some sites match romanised or English titles.
    if scripts[candidates[0]] == "latin" or "en" in langs:
        return candidates[0]
    return None


def plan_queries(adapters, query: str, aliases=()) -> dict:
    """{source name: text} for the sources that should be asked; a source left out is skipped."""
    seen, candidates = set(), []
    for c in [query, *aliases]:
        c = (c or "").strip()
        if c and c not in seen:
            seen.add(c)
            candidates.append(c)
    plan = {}
    for a in adapters:
        text = text_for(a, candidates)
        if text is not None:
            plan[a.name] = text
    return plan
