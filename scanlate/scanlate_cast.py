"""
scanlate_cast.py -- the series cast as the comic translator uses it: whose word wins, and how a
character's reference picture is introduced.

Three places can say how a character is named or referred to. The glossary settles how a name in
the text is spelled. The cast sheet settles who someone is, their pronouns and how they speak, and
the spelling of a name the glossary has no term for. What earlier pages learned only fills in what
neither of them says.
"""

import re
from collections import Counter

import db
from en_cleanup import has_cjk_letters
from engine_backends.llm_feature_prompts import term_in_text
from glossary.glossary_io import confirmed_aliases
from translate import translation_guide

# The separators Auto QC accepts in the same field (auto_qc.build_name_list).
_ALIAS_SPLIT = re.compile(r"[|,，、]")


def _one_line(text) -> str:
    # A name becomes part of a prompt line, and one that came with a restored library was
    # never checked for line breaks.
    return " ".join(str(text or "").split())


def _spellings(glossary_terms) -> dict:
    """{key of a source name: the glossary's English for it}, its confirmed aliases included."""
    terms = [t for t in glossary_terms or [] if t.get("term_original") and _one_line(t.get("term_translation"))]
    aliases = confirmed_aliases(terms)
    return {db.glossary_term_key(source): _one_line(t["term_translation"])
            for t in terms for source in (*aliases.get(t["term_original"], ()), t["term_original"])}


def people(rows, glossary_terms=None) -> list:
    """The series' characters (db.list_series_characters rows) as a comic prompt names them:
    [{"row", "name", "main", "written", "known_as", "pronouns"}]. `written` holds the forms the
    text uses, `main` the first of them: the character's own name, the others being nicknames
    that keep their own English. `name` is the English name, in the glossary's spelling when it
    has a term for `main`. `known_as` is every English name that means this character, a part
    of the full name ("Mira" of "Mira Vance") included unless another character shares it."""
    spelled = _spellings(glossary_terms)
    out = []
    for row in rows or ():
        own = _one_line(row.get("character_name"))
        if not own:
            continue
        forms = [own, *(_one_line(a) for a in _ALIAS_SPLIT.split(row.get("aliases") or ""))]
        written = [f for f in dict.fromkeys(forms) if has_cjk_letters(f)]
        # One character sits inside too many unrelated words to stand for a name.
        main = next((f for f in written if len(f) > 1), "")
        name = spelled.get(db.glossary_term_key(main)) or own
        out.append({"row": row, "name": name, "main": main, "written": written,
                    "known_as": {f.casefold() for f in (name, *forms) if f and not has_cjk_letters(f)},
                    "pronouns": _one_line(translation_guide.normalize_pronouns(row.get("gender")))})
    parts = [{part for name in person["known_as"] for part in name.split()} for person in out]
    owners = Counter(part for mine in parts for part in mine)
    for person, mine in zip(out, parts):
        person["known_as"] |= {part for part in mine if owners[part] == 1}
    return out


def with_cast_names(glossary_terms, rows) -> list:
    """The glossary plus a term for each character's own name it has none for, so a name set on
    the cast sheet is as fixed as one in the glossary. A written name two characters share is
    left out: it can't be tied to one of them."""
    spelled = _spellings(glossary_terms)
    claims: dict = {}
    for person in people(rows, glossary_terms):
        if person["main"] and not has_cjk_letters(person["name"]):
            claims.setdefault(db.glossary_term_key(person["main"]), []).append(person)
    return [*(glossary_terms or []),
            *({"term_original": found[0]["main"], "term_translation": found[0]["name"],
               "category": "person_name"}
              for key, found in claims.items() if key not in spelled and len(found) == 1)]


def character_notes(rows, glossary_terms=None) -> str:
    """The cast's part of a comic prompt: pronouns and voice notes as every translation path words
    them, under the names `people` settled, and the forms the text writes each character in."""
    cast = people(rows, glossary_terms)
    written = [f"  {p['name']}: {', '.join(p['written'])}" for p in cast
               if any(form != p["name"] for form in p["written"])]
    return "\n\n".join(block for block in (
        translation_guide.build_character_guidance(
            [{**p["row"], "character_name": p["name"]} for p in cast]),
        "\n".join(["HOW THE TEXT WRITES THESE CHARACTERS (each form is that same character; keep a "
                   "nickname as a nickname):", *written]) if written else "") if block)


def unsettled(names, votes, glossary_terms=None, rows=()) -> tuple:
    """(names, pronoun votes) that earlier pages learned, without what a person already settled.
    A learned spelling is dropped when the glossary (or a cast name in it, see with_cast_names)
    covers that name, and its votes move to the settled spelling, so the wrong one can't come
    back through them. Votes for a character whose pronouns the cast sheet gives are dropped."""
    spelled = _spellings(glossary_terms)
    names = dict(names or {})
    kept, respelled = {}, {}
    for source, english in names.items():
        settled = spelled.get(db.glossary_term_key(source))
        if settled is None:
            kept[source] = english
        else:
            respelled[english] = settled
    given = set()
    for person in people(rows, glossary_terms):
        if person["pronouns"]:
            forms = {db.glossary_term_key(form) for form in person["written"]}
            given |= person["known_as"] | {english.casefold() for source, english in names.items()
                                           if db.glossary_term_key(source) in forms}
    left: dict = {}
    for name, cast in (votes or {}).items():
        if name.casefold() in given:
            continue
        name = respelled.get(name, name)
        if name.casefold() in given:
            continue
        mine = left.setdefault(name, {})
        for pronoun, count in cast.items():
            mine[pronoun] = mine.get(pronoun, 0) + count
    return kept, left


def likeliest_first(cast: list, texts, nearby: str = "") -> list:
    """`cast` with the characters this page's text names first, then those the pages before it
    mention: only so many pictures fit one request."""
    page = "\n".join(t or "" for t in texts)

    def rank(person) -> int:
        if any(term_in_text(page, {"term_original": form}, ocr_tolerant=True)
               for form in person["written"]):
            return 0
        if (any(form in nearby for form in person["written"])
                or any(re.search(rf"\b{re.escape(name)}\b", nearby, re.IGNORECASE)
                       for name in person["known_as"])):
            return 1
        return 2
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
            "When one of these characters is on the page or is spoken about, use that name and those "
            "pronouns. Clothes, hair and drawing style may differ from the reference. Anyone who "
            "matches none of them is somebody else: never force a match.\n"
            f"Image {page}, the last one, is the page, and everything below is about that image "
            "only.\n\n")
