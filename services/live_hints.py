"""Owns the term hints a Live session gives Whisper and the translator: glossary, packs and downloaded VTuber names."""

import re
import unicodedata

import db
from glossary import language_packs
from engine_backends import llm_tasks
from lib.errors import NotFoundError
from live import live_translate
from services import language_pack_service, ownership_service, vdb_names_service

WHISPER_NAME_TERMS = 20
# A glossary note is advice for a translator, not text to repeat per chunk.
HINT_NOTE_CHARS = 120
# The downloaded list holds names only, with no English spelling to give, so the row says how
# to write one instead.
KNOWN_NAME_EN = "(romanised)"
KNOWN_NAME_HINT = "a VTuber's name: write it romanised, never translate its meaning"
# The downloaded list is mostly Chinese and Japanese names; its Latin spellings would match
# ordinary capitalised words in other languages.
KNOWN_NAME_LANGUAGES = ("zh", "ja")
# A stream with nothing picked gets the built-in names pack and the downloaded list, and most
# one- and two-character names there are everyday words too (a poetic "toward evening", an
# animal, a surname), which the "keep the name" hint would turn into a streamer. A shorter
# name is hinted only when it stands alone between punctuation, spaces or line ends.
MIN_FREE_NAME_CHARS = 3
# Downloaded names hinted per chunk. A few seconds of speech names a handful of people at
# most, and every row costs prompt tokens and is one more line a weak model may echo.
LIVE_KNOWN_NAMES = 10


def _title_term_hints(principal, drama_id, source_language, own_terms=()):
    """A hint function for a chosen title, read-only: a lookup of the
    title's glossary and enabled pack entries that occur in the texts it is
    given. Raises NotFoundError for a title the caller cannot see, like every
    other title-scoped route."""
    ownership_service.require_visible(principal, "drama", drama_id)
    drama = db.get_drama(int(drama_id))
    if drama is None:
        raise NotFoundError("Title not found.")
    return _hint_function(drama.get("series_id"), drama, source_language, glossary_title=drama, own_terms=own_terms)


def _series_term_hints(principal, series_id, source_language, own_terms=()):
    """Like _title_term_hints for a chosen series: its glossary, and the packs
    of its newest visible title that has its own pack choice (a language
    default alone is not a choice, so with none there are no packs). Raises
    NotFoundError for a series the caller cannot see."""
    ownership_service.require_visible(principal, "series", series_id)
    titles = sorted(db.list_dramas_by_series(int(series_id)),
                    key=lambda d: (d.get("created_at") or "", d["id"]), reverse=True)
    pack_title = next((d for d in titles
                       if language_pack_service.has_title_choice(d["id"])
                       and ownership_service.can_see_drama(principal, d["id"])), None)
    return _hint_function(int(series_id), pack_title, source_language, own_terms=own_terms)


def _default_packs(source_language) -> dict:
    """The built-in packs a stream with no title or series picked uses: VTuber names and stream terms."""
    known = language_packs.all_packs()
    return {pid: None for pid in (f"{source_language}-vtuber-names", f"{source_language}-vtuber-core")
            if pid in known}


def _boundary(ch: str) -> bool:
    return ch.isspace() or unicodedata.category(ch)[0] in "PSZ"


def _name_matches(name: str, text: str) -> bool:
    """Whether a default-path name is clearly the name in `text`, not part of a word."""
    if len(name) >= MIN_FREE_NAME_CHARS:
        return True
    pos = text.find(name)
    while pos >= 0:
        end = pos + len(name)
        if (pos == 0 or _boundary(text[pos - 1])) and (end == len(text) or _boundary(text[end])):
            return True
        pos = text.find(name, pos + 1)
    return False


def _hint_function(series_id, pack_title, source_language, glossary_title=None, own_terms=(),
                   default_packs=None):
    """`pack_title`: the title whose packs apply, or None for glossary only.
    `glossary_title`: set when the hints are for one title, so its own terms count too.
    `own_terms`: a followed channel's word list, which wins over a glossary entry for the same source text.
    `default_packs`: {pack id: style} for a stream with no title or series picked; such a stream
    also gets the downloaded VTuber name list, when there is one."""
    terms = (db.list_run_glossary_terms(glossary_title) if glossary_title
             else db.list_effective_glossary_terms(series_id) if series_id else [])
    own = [{"term_original": t["original"], "term_translation": t["translation"], "notes": ""} for t in own_terms]
    taken = {t["term_original"] for t in own}
    glossary = own + [t for t in terms
                      if t.get("term_original") and t.get("term_translation") and t["term_original"] not in taken]
    # A pack is written for its own source language; a stream in another one
    # would match nothing meaningful.
    packs_apply = pack_title is not None and (pack_title.get("source_language") or "zh") == source_language
    drama = pack_title

    def hints(texts):
        text = "\n".join(t for t in texts if isinstance(t, str))
        found = [(t["term_original"], t["term_translation"], (t.get("notes") or "")[:HINT_NOTE_CHARS])
                 for t in llm_tasks.matching_glossary_terms(text, glossary, cross_script=False)]
        if packs_apply and drama is not None:
            entries = language_pack_service.entries_for_text(drama, text, glossary)
        elif default_packs:
            names_pack = f"{source_language}-vtuber-names"
            entries = [e for e in language_packs.matching_entries(default_packs, text, glossary,
                                                                  language=source_language)
                       if e["pack"] != names_pack or e["category"] != "streamer"
                       or _name_matches(e["source"], text)]
        else:
            entries = []
        for e in entries:
            found.append((e["source"], e["en"], "; ".join(
                p for p in (e["context"], e["note"]) if p)[:HINT_NOTE_CHARS]))
        if default_packs is not None and source_language in KNOWN_NAME_LANGUAGES:
            covered = [row[0] for row in found]
            names = [n for n in vdb_names_service.entries_for_text(text)
                     if not any(n in c for c in covered) and _name_matches(n, text)]
            found.extend((n, KNOWN_NAME_EN, KNOWN_NAME_HINT) for n in names[:LIVE_KNOWN_NAMES])
        # Same cap the packs have; a glossary term is listed first, so it is
        # the one kept when the cap cuts.
        return [tuple(re.sub(r"\s+", " ", v) for v in row) for row in found[:language_packs.MAX_PROMPT_ENTRIES]]
    # Unlike the translator's lookup, Whisper hears the audio before any text exists, so the glossary's
    # names go in whole. Capped so the previous chunk's tail, which Whisper keeps, still has room.
    import whisper_transcribe
    names = whisper_transcribe.build_initial_prompt(glossary, max_terms=WHISPER_NAME_TERMS)
    return live_translate.TermHints(hints, names)


def auto_term_hints(build, languages):
    """One hint function for an auto-language session: `build(language)` for each language it may hear,
    their rows joined (a glossary row only once) since a pack or name list only matches text in its own."""
    parts = [build(lang) for lang in languages]

    def lookup(texts):
        rows, seen = [], set()
        for part in parts:
            for row in part.lookup(texts):
                if row[0] not in seen:
                    seen.add(row[0])
                    rows.append(row)
        return rows[:language_packs.MAX_PROMPT_ENTRIES]
    return live_translate.TermHints(lookup, parts[0].names)
