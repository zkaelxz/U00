"""
language_packs.py -- built-in "language pack" glossaries (honorifics, address
terms, kinship, set phrases) loaded from JSON files in language_pack_data/.

Packs are data only: a file is parsed as JSON and validated against a fixed
shape, nothing in it is ever executed or used as a path. They are optional and
off until a title (or a source-language default) turns them on, and a title's
own glossary term always beats a pack entry for the same source text.

Only entries whose source text occurs in the text being translated are sent,
so the prompt stays short and, for one run, identical across its batches.
"""

import hashlib
import json
import logging
import os
import re
import threading
import unicodedata
from typing import Callable, Optional

# The data folder stays at the repo root (installer, privacy check and the pack tool read it
# there), so step out of glossary/.
PACK_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "language_pack_data")
# Packs are read from the app's own folder, but a stray huge file must not be
# loaded whole into memory or into a prompt. The VTuber name packs hold a few
# thousand generated entries (tools/vtuber_name_packs.py).
MAX_PACK_BYTES = 4 * 1024 * 1024
MAX_ENTRIES = 10000
MAX_SOURCE_LEN = 40
MAX_TEXT_LEN = 200
MAX_NOTE_LEN = 300
MAX_LINK_LEN = 200
# Short kana/hangul suffixes match inside many words; the cap keeps a run's
# prompt bounded even then.
MAX_PROMPT_ENTRIES = 60
ANY_LANGUAGE = "any"
LANGUAGES = ("zh", "ja", "ko", ANY_LANGUAGE)
ENTRY_CATEGORIES = ("honorific", "kinship", "role", "phrase", "interjection", "streamer", "term", "sfx")

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache: Optional[dict] = None
# What the cache was built from: the content hash of the overlay file, None for the shipped packs alone.
_cache_ident: Optional[str] = None
# Set by services/language_pack_service.py: root modules cannot import the content-pack service.
_overlay_reader: Optional[Callable[[], Optional[bytes]]] = None


class PackError(ValueError):
    """A pack file that does not match the schema; the message names the
    file and the entry, never a filesystem path."""


def _text(value, where: str, field: str, max_len: int, *, required: bool = False) -> str:
    if value is None or value == "":
        if required:
            raise PackError(f"{where}: '{field}' is required.")
        return ""
    if not isinstance(value, str):
        raise PackError(f"{where}: '{field}' must be text.")
    value = value.strip()
    if len(value) > max_len:
        raise PackError(f"{where}: '{field}' is longer than {max_len} characters.")
    # A zero-width or control character makes a source never match a transcript and is invisible in review.
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in value):
        raise PackError(f"{where}: '{field}' has an invisible or control character.")
    return value


def _styles(raw, where: str) -> dict:
    if raw is None:
        return {"default": "", "options": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("options"), dict) or not raw["options"]:
        raise PackError(f"{where}: 'styles' needs a non-empty 'options' object.")
    options = {_text(k, where, "styles option id", 30, required=True):
               _text(v, where, "styles option label", MAX_TEXT_LEN, required=True)
               for k, v in raw["options"].items()}
    default = _text(raw.get("default"), where, "styles.default", 30, required=True)
    if default not in options:
        raise PackError(f"{where}: styles.default '{default}' is not one of its options.")
    return {"default": default, "options": options}


def _not_in(raw, where: str, source: str) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PackError(f"{where}: 'not_in' must be a list of words.")
    words = [_text(w, where, "not_in word", MAX_SOURCE_LEN, required=True) for w in raw]
    if any(source not in w or w == source for w in words):
        raise PackError(f"{where}: each 'not_in' word must be a longer word containing the source.")
    return words


def _link(raw, where: str) -> str:
    """A source page for the entry, shown to people and never sent to a model."""
    link = _text(raw, where, "link", MAX_LINK_LEN)
    if link and not re.fullmatch(r"https://[A-Za-z0-9.-]+/[^\s?#]*", link):
        raise PackError(f"{where}: 'link' must be an https address without a query.")
    return link


def _entry(raw, n: int, where: str, styles: dict) -> dict:
    where = f"{where}, entry {n}"
    if not isinstance(raw, dict):
        raise PackError(f"{where}: must be an object.")
    en = raw.get("en")
    if isinstance(en, str):
        text = _text(en, where, "en", MAX_TEXT_LEN, required=True)
        en = {key: text for key in styles["options"]} if styles["options"] else text
    elif isinstance(en, dict):
        if set(en) != set(styles["options"]):
            raise PackError(f"{where}: 'en' must give one rendering for each style: "
                            f"{', '.join(styles['options']) or 'none (this pack has no styles)'}.")
        en = {k: _text(v, where, f"en.{k}", MAX_TEXT_LEN, required=True) for k, v in en.items()}
    else:
        raise PackError(f"{where}: 'en' is required (text, or one text per style).")
    category = raw.get("category") or "honorific"
    if category not in ENTRY_CATEGORIES:
        raise PackError(f"{where}: 'category' must be one of {', '.join(ENTRY_CATEGORIES)}.")
    source = _text(raw.get("source"), where, "source", MAX_SOURCE_LEN, required=True)
    return {
        "source": source,
        "en": en, "category": category,
        "note": _text(raw.get("note"), where, "note", MAX_NOTE_LEN),
        "context": _text(raw.get("context"), where, "context", MAX_NOTE_LEN),
        "not_in": _not_in(raw.get("not_in"), where, source),
        "link": _link(raw.get("link"), where),
    }


def validate_pack(raw, filename: str) -> dict:
    """The pack in normalised form, or PackError saying what is wrong."""
    if not isinstance(raw, dict):
        raise PackError(f"{filename}: the file must hold one JSON object.")
    where = filename
    pack_id = _text(raw.get("id"), where, "id", 40, required=True)
    if not all(c.islower() or c.isdigit() or c == "-" for c in pack_id):
        raise PackError(f"{where}: 'id' may use only lowercase letters, digits and '-'.")
    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise PackError(f"{where}: 'version' must be a whole number from 1.")
    language = raw.get("language")
    if language not in LANGUAGES:
        raise PackError(f"{where}: 'language' must be one of {', '.join(LANGUAGES)}.")
    styles = _styles(raw.get("styles"), where)
    entries_raw = raw.get("entries")
    if not isinstance(entries_raw, list) or not entries_raw:
        raise PackError(f"{where}: 'entries' must be a non-empty list.")
    if len(entries_raw) > MAX_ENTRIES:
        raise PackError(f"{where}: more than {MAX_ENTRIES} entries.")
    entries = [_entry(e, i + 1, where, styles) for i, e in enumerate(entries_raw)]
    sources = [e["source"] for e in entries]
    if len(set(sources)) != len(sources):
        dup = next(s for s in sources if sources.count(s) > 1)
        raise PackError(f"{where}: the source '{dup}' appears twice.")
    return {
        "id": pack_id, "version": version, "language": language,
        "title": _text(raw.get("title"), where, "title", 100, required=True),
        "description": _text(raw.get("description"), where, "description", 500, required=True),
        "styles": styles, "entries": entries,
    }


def load_pack_file(path: str) -> dict:
    name = os.path.basename(path)
    if os.path.getsize(path) > MAX_PACK_BYTES:
        raise PackError(f"{name}: the file is larger than {MAX_PACK_BYTES // 1024} KB.")
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (ValueError, UnicodeDecodeError):
        raise PackError(f"{name}: not valid JSON.") from None
    return validate_pack(raw, name)


def set_overlay_reader(reader: Optional[Callable[[], Optional[bytes]]]) -> None:
    global _overlay_reader
    _overlay_reader = reader


def parse_overlay(data: bytes) -> Optional[dict]:
    """{pack name: pack} when every entry passes the check shipped files pass, else None: one bad
    entry refuses the whole file so a pack is never half applied."""
    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(raw, dict) or not raw:
        return None
    found = {}
    try:
        for name, entry in raw.items():
            pack = validate_pack(entry, str(name))
            # The name is the overlay key, so it must be the id the rest of the app looks packs up by.
            if pack["id"] != name:
                return None
            found[name] = pack
    except PackError:
        return None
    return found


def _shipped_packs() -> dict:
    found = {}
    for name in sorted(os.listdir(PACK_DIR)) if os.path.isdir(PACK_DIR) else []:
        if not name.endswith(".json"):
            continue
        try:
            pack = load_pack_file(os.path.join(PACK_DIR, name))
        except (PackError, OSError) as exc:
            _log.warning("Skipping language pack %s: %s", name, exc)
            continue
        if pack["id"] in found:
            _log.warning("Skipping language pack %s: duplicate id", name)
            continue
        found[pack["id"]] = pack
    return found


def all_packs() -> dict:
    """{pack id: pack}. A file that fails validation is logged and left out so
    one bad file cannot break translation. A valid content pack's entries replace the
    shipped pack of the same id; the cache is rebuilt when that file changes."""
    global _cache, _cache_ident
    with _lock:
        data = None
        if _overlay_reader is not None:
            try:
                data = _overlay_reader()
            except Exception:  # noqa: BLE001 - a pack problem must leave the shipped packs in use
                data = None
        ident = hashlib.sha256(data).hexdigest() if data is not None else None
        if _cache is None or ident != _cache_ident:
            found = _shipped_packs()
            overlay = parse_overlay(data) if data is not None else None
            if overlay:
                found = {**found, **overlay}
            _cache, _cache_ident = found, ident
        return _cache


def packs_for_language(language: str) -> list:
    return [p for p in all_packs().values() if p["language"] in (language, ANY_LANGUAGE)]


def rendering(entry: dict, pack: dict, style: Optional[str] = None) -> str:
    """The entry's English for `style` (the pack default when unset or unknown)."""
    en = entry["en"]
    if isinstance(en, str):
        return en
    return en.get(style) or en[pack["styles"]["default"]]


def _user_sources(user_terms) -> set:
    taken = set()
    for term in user_terms or []:
        taken.add((term.get("term_original") or "").strip())
        taken.update(a.strip() for a in (term.get("aliases") or "").split("|") if a.strip())
    taken.discard("")
    return taken


def _ascii_edge(c: str) -> bool:
    return c.isascii() and c.isalnum()


def _spans(word: str, text: str) -> list:
    """Where `word` occurs in `text`. A word that starts or ends with an ASCII
    letter or digit must not touch another one, so OP is not found in TOP."""
    pattern = re.escape(word)
    if _ascii_edge(word[0]):
        pattern = r"(?<![A-Za-z0-9])" + pattern
    if _ascii_edge(word[-1]):
        pattern += r"(?![A-Za-z0-9])"
    return [m.span() for m in re.finditer(pattern, text)]


def select_entries(choices: dict, text: str, user_terms=None,
                   limit: int = MAX_PROMPT_ENTRIES, language: Optional[str] = None) -> tuple:
    """(entries, dropped): the pack entries to send for `text` and how many
    matches the `limit` cap cut. Entries for `text`, as dicts with source, en, note, context,
    category and pack. `choices` is {pack id: style or None} for the packs
    turned on. An entry is dropped when its source is not in `text` or when
    the user's own glossary has a term (or alias) with the same source, so the
    user's wording always wins. Matching is longest-first over every entry of
    every pack for `language` (default: the languages of the enabled packs)
    and over the user's terms, enabled or not, and only enabled entries are
    returned: 様 must not fire inside お疲れ様 or the user's お嬢様 just because
    the pack holding the longer word is off. Order is stable (pack order, then
    file order) so the same text always gives the same prompt.

    When more than `limit` entries match, the ones with the most spans in
    `text` that no longer word claimed are kept (ties: pack order, then file
    order), so a long run keeps the terms it actually uses most instead of
    whichever pack came first. Entries come back in that rank order."""
    taken = _user_sources(user_terms)
    packs = all_packs()
    languages = {language} if language else {packs[i]["language"] for i in choices if i in packs}
    in_scope = [pid for pid, p in packs.items() if p["language"] in languages | {ANY_LANGUAGE}]
    claimants, emit = {}, {}
    for pack_id in in_scope:
        for entry in packs[pack_id]["entries"]:
            src = entry["source"]
            claimants.update((w, None) for w in entry["not_in"] if w in text)
            if src in text:
                claimants[src] = None
                if pack_id in choices and src not in taken and src not in emit:
                    emit[src] = (pack_id, entry)
    for src in taken:
        if src in text:
            claimants[src] = None
    # One flag per character instead of a list of spans: this runs on a whole
    # run's text, and checking each candidate against every claimed span was quadratic.
    claimed = bytearray(len(text))
    keep = {}
    for src in sorted(claimants, key=lambda w: -len(w)):
        spans = [sp for sp in _spans(src, text) if not any(claimed[sp[0]:sp[1]])]
        if spans:
            keep[src] = len(spans)
            for start, end in spans:
                claimed[start:end] = b"\x01" * (end - start)
    found, counts = [], []
    for pack_id in in_scope:
        for entry in packs[pack_id]["entries"]:
            src = entry["source"]
            if src in keep and emit.get(src, (None, None))[1] is entry:
                found.append({"source": src, "en": rendering(entry, packs[pack_id], choices[pack_id]),
                              "note": entry["note"], "context": entry["context"],
                              "category": entry["category"], "pack": pack_id})
                counts.append(keep[src])
    # sorted() is stable, so equal counts stay in pack and file order.
    ranked = sorted(range(len(found)), key=lambda i: -counts[i])
    return [found[i] for i in ranked[:limit]], max(0, len(found) - limit)


def matching_entries(choices: dict, text: str, user_terms=None,
                     limit: int = MAX_PROMPT_ENTRIES, language: Optional[str] = None) -> list:
    """The entries of select_entries(), without the dropped count."""
    return select_entries(choices, text, user_terms, limit, language)[0]


def build_pack_block(entries) -> str:
    """The prompt section for matching_entries() output; "" for none."""
    if not entries:
        return ""
    lines = ["LANGUAGE PACK TERMS -- starter defaults for forms of address and common terms. "
             "Pack entries are defaults; the note says when another rendering is right; choose by "
             "the scene and the speakers' relationship; a glossary term with the same source always "
             "wins. If a word is used in its literal sense (for example a real older sister, not an "
             "address), use plain English instead:"]
    for e in entries:
        # "default:" keeps the model from treating the rendering as the only
        # option; the hint says when to depart from it.
        hint = "; ".join(p for p in (f"use when: {e['context']}" if e["context"] else "",
                                     f"note: {e['note']}" if e["note"] else "") if p)
        lines.append(f"  {e['source']} → default: {e['en']}" + (f" ({hint})" if hint else ""))
    return "\n".join(lines)
