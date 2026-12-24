"""
scanlate_cast.py -- the series cast as the comic translator uses it: whose word wins, and how a
character's reference picture is introduced.

Three places can say how a character is named or referred to. The glossary settles how a name in
the text is spelled. The cast sheet settles who someone is, how their own name is spelled, their
pronouns and how they speak. What earlier pages learned only fills in what neither of them says.

The sheet doesn't say which written form is a character's whole name and which is a first name, a
nickname or a title, and many casts were typed in before comics used them. So a form never becomes
a fixed term and never renames anyone: the translator is told whose it is and works out the rest.
"""

import re

import db
from en_cleanup import has_cjk_letters
from engine_backends.llm_feature_prompts import source_spellings, term_in_text
from glossary.glossary_io import confirmed_aliases
from translate import translation_guide

# The separators Auto QC accepts in the same field (auto_qc.build_name_list), and the bar as a
# Japanese or Chinese keyboard types it.
_ALIAS_SPLIT = re.compile(r"[|｜,，、]")
_PART_SPLIT = re.compile(r"[\s・·]+")
# In kana, or in hangul too long for a Korean name: a name whose pieces are short forms ("エド" of
# "エドワード"), not a family and a given name.
_FOREIGN_NAME = re.compile(r"[\u3040-\u30ff]|[\uac00-\ud7a3]{4}")


def _one_line(text) -> str:
    # A name becomes part of a prompt line, and one that came with a restored library was
    # never checked for line breaks.
    return " ".join(str(text or "").split())


def _source_keys(form: str) -> list:
    """How a name in the source script is compared: itself, then in the other Chinese script."""
    return [db.glossary_term_key(s) for s in source_spellings({"term_original": form})]


def _spellings(glossary_terms) -> dict:
    """{key of a source name: the glossary's English for it}, its confirmed aliases included."""
    terms = [t for t in glossary_terms or [] if t.get("term_original") and _one_line(t.get("term_translation"))]
    aliases = confirmed_aliases(terms)
    typed = [(source, _one_line(t["term_translation"]))
             for t in terms for source in (*aliases.get(t["term_original"], ()), t["term_original"])]
    out = {db.glossary_term_key(source): english for source, english in typed}
    for source, english in typed:
        for key in _source_keys(source):
            out.setdefault(key, english)
    return out


def people(rows, glossary_terms=None) -> list:
    """The series' characters (db.list_series_characters rows) as a comic prompt names them:
    [{"row", "name", "forms", "written", "keys", "name_keys", "english", "known_as", "pronouns"}].
    `name` is the sheet's own, or the glossary's English for it when the sheet has it in the source
    script. `forms` are the sheet's other forms, `written` all those in the source script and `keys`
    what they are compared by. `name_keys` are the keys of those that are the name itself, while the
    rest may be nicknames and titles. `english` are the sheet's English names, and `known_as` every
    English name, or word of the character's own, that can mean them."""
    spelled = _spellings(glossary_terms)
    out = []
    for row in rows or ():
        own = _one_line(row.get("character_name"))
        if not own:
            continue
        aliases = [_one_line(a) for a in _ALIAS_SPLIT.split(row.get("aliases") or "")]
        sheet = [f for f in dict.fromkeys((own, *aliases)) if f]
        written = [f for f in sheet if has_cjk_letters(f)]
        name = (spelled.get(db.glossary_term_key(own)) or own) if own in written else own
        keys = {key for form in written for key in _source_keys(form)}
        english = [f for f in dict.fromkeys((name, *sheet)) if not has_cjk_letters(f)]
        out.append({"row": row, "name": name, "written": written, "keys": keys, "english": english,
                    "forms": [f for f in sheet if f.casefold() != name.casefold()],
                    "name_keys": {key for form in written if _is_the_name(form, written[0], english[:1])
                                  for key in _source_keys(form)},
                    "known_as": {f.casefold() for f in english} | set(_name_words(english[0] if english else ""))
                    | {spelled[key].casefold() for key in keys if key in spelled},
                    "pronouns": _one_line(translation_guide.normalize_pronouns(row.get("gender")))})
    return out


def _is_the_name(form: str, first: str, english: list) -> bool:
    """Whether `form` is the name typed first, or one of its parts when the English has a word for
    each."""
    parts = _PART_SPLIT.split(first)
    whole = len(parts) > 1 or _FOREIGN_NAME.search(first)
    return form == first or (" " in "".join(english) and form in (parts if whole else first))


def _name_words(name: str) -> list:
    """The words of an English name that can stand for it alone: not the "of" and "the" of a title."""
    return [w.casefold() for w in name.split() if name.islower() or not w.islower()]


def _spells(english: str, names) -> bool:
    """Whether `english` is one of `names`, a part of one ("Mira" of "Mira Vance"), or holds one
    ("Captain Mira Vance"), word for word."""
    mine = english.casefold().split()
    for name in names:
        short, long = sorted((mine, name.casefold().split()), key=len)
        if any(long[i:i + len(short)] == short for i in range(len(long))):
            return True
    return False


def character_notes(rows, glossary_terms=None) -> str:
    """The cast's part of a comic prompt: pronouns and voice notes as every translation path words
    them, and whose name each form the text uses is."""
    cast = people(rows, glossary_terms)
    # A name with no other form gets a line only for its English spelling, and only when the
    # pronouns don't show that already.
    lines = [f"  {p['name']}" + (f": {', '.join(p['forms'])}" if p["forms"] else "")
             for p in cast if p["forms"] or not (p["pronouns"] or p["name"] in p["written"])]
    return "\n\n".join(block for block in (
        translation_guide.build_character_guidance(
            [{**p["row"], "character_name": p["name"]} for p in cast]),
        "\n".join(["HOW THIS SERIES' CHARACTERS ARE WRITTEN (one character a line: the name, then other "
                   "ways the text names them. Spell an English name as its line does, but write only as much "
                   "of it as the text gives: a first name stays a first name, and a nickname or a title is "
                   "translated as one. The glossary wins over this list, and this list wins over names from "
                   "earlier pages):", *lines]) if lines else "") if block)


def unsettled(names, votes, glossary_terms=None, rows=()) -> tuple:
    """(names, pronoun votes) that earlier pages learned, without what a person already settled.
    A learned spelling gives way, with its votes, when the glossary covers that name or when the
    sheet has it as someone's name and spells it otherwise. One learned for a nickname or a title
    stays, because the sheet doesn't say what those are in English, and so does any name the sheet
    doesn't list: it may be somebody else's, however alike. Votes also go when the sheet gives the
    pronouns of everyone who is called that."""
    spelled = _spellings(glossary_terms)
    cast = people(rows, glossary_terms)
    kept, replaced = {}, set()
    for source, english in (names or {}).items():
        key = db.glossary_term_key(source)
        whose = [p for p in cast if key in p["keys"]]
        if key in spelled or (len(whose) == 1 and key in whose[0]["name_keys"] and whose[0]["english"]
                              and not _spells(english, whose[0]["english"])):
            replaced.add(english)
            continue
        kept[source] = english
        for person in whose:
            person["known_as"].add(english.casefold())
    # Two people the pages spelled the same: the votes stay with the one who still is.
    replaced.difference_update(kept.values())

    def settled(name: str) -> bool:
        called = [p for p in cast if name.casefold() in p["known_as"]]
        return name in replaced or (bool(called) and all(p["pronouns"] for p in called))
    return kept, {name: counted for name, counted in (votes or {}).items() if not settled(name)}


def likeliest_first(cast: list, texts, nearby: str = "") -> list:
    """`cast` with the characters this page's text names first, then those the pages before it
    mention: only so many pictures fit one request."""
    page = "\n".join(t or "" for t in texts)

    def written_in(text: str, person) -> bool:
        return any(term_in_text(text, {"term_original": form}, ocr_tolerant=True) for form in person["written"])

    def rank(person) -> int:
        if written_in(page, person):
            return 0
        return 1 if written_in(nearby, person) or any(
            re.search(rf"\b{re.escape(name)}\b", nearby, re.IGNORECASE) for name in person["known_as"]) else 2
    return sorted(cast, key=rank)


def picture_intro(pictures) -> str:
    """What a page's prompt opens with when reference pictures ([{"name", "written", "pronouns"}],
    in the order sent, the page after them) go with it. A request holds its pictures as a plain
    list, so the numbers are what tie a face to a name."""
    who = "\n".join(
        f"Image {i} is {p['name']}" + (f" (written {p['written']})" if p.get("written") else "")
        + (f", {p['pronouns']}." if p.get("pronouns") else ".") for i, p in enumerate(pictures, 1))
    page = len(pictures) + 1
    return (f"{page} images come with this request. Every image but the last is a reference picture "
            "of one of this series' characters, to recognise them by; never translate anything in "
            f"those.\n{who}\n"
            "When one of these characters is on the page or is spoken about, use those pronouns and "
            "that name in English, but only as much of the name as the text gives; a glossary spelling "
            "wins. "
            "Clothes, hair and drawing style may differ from the reference. Anyone who matches none of "
            "them is somebody else: never force a match.\n"
            f"Image {page}, the last one, is the page, and everything below is about that image "
            "only.\n\n")
