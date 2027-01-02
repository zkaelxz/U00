"""
services/name_fix_service.py -- rewrite the ASR's spellings of a glossary name to the
term's own text, using the spellings saved as aliases of that term.

The series glossary is the memory: a creator's titles share one series, so a spelling
saved once is fixed on every later transcription of that creator's titles. Only those
exact spellings are rewritten.

A transcription rewrites lines, so the fixes run on the new lines in the same save path
and never raise into it. A title that joins another series later gets the same fix on its
existing lines (`after_series_change`), except lines a person has edited. No FastAPI import.
"""
import logging
import re
from typing import Dict, List

import db
import source_change
from services import edit_log_service, glossary_service, novel_line_chapters_service, translate_service

log = logging.getLogger(__name__)

MIN_SPELLING_LEN = 2        # a single character is a word in CJK, not a spelling of a name


def _replacement_map(terms: List[dict]) -> Dict[str, str]:
    """spelling -> text it becomes. Every term maps to itself so a longer term or alias
    that contains a shorter alias wins ("ヤソー" is not turned into "ヤソーー")."""
    mapping = {t["term_original"]: t["term_original"] for t in terms}
    claimed: Dict[str, str] = {}
    for t in terms:
        for alias in t["aliases"]:
            alias = alias.strip()
            if len(alias) < MIN_SPELLING_LEN or alias in mapping:
                continue
            # Two terms claiming one spelling makes it ambiguous: change neither.
            if claimed.setdefault(alias, t["term_original"]) != t["term_original"]:
                claimed[alias] = ""
    mapping.update({a: c for a, c in claimed.items() if c})
    return mapping


def _char_folder(drama: dict):
    """Traditional-to-Simplified, one character at a time so positions still line up with
    the original text; identity for a non-Chinese title or when OpenCC is missing.
    A glossary typed in Traditional then matches a Simplified transcript and the other way round."""
    if (drama.get("source_language") or "") != "zh":
        return lambda text: text
    try:
        import segment
        convert = segment.opencc_t2s().convert
    except ImportError:
        return lambda text: text

    def fold(text: str) -> str:
        out = []
        for ch in text:
            folded = convert(ch) if ord(ch) > 0x2E7F else ch
            out.append(folded if len(folded) == 1 else ch)
        return "".join(out)
    return fold


def _in_title_script(drama: dict):
    """A fixed name is written in the title's own script, or one line would mix both."""
    if (drama.get("source_language") or "") != "zh":
        return lambda text: text
    try:
        import segment
        convert = (segment.opencc_s2t() if (drama.get("chinese_script") or "simplified") == "traditional"
                   else segment.opencc_t2s()).convert
    except ImportError:
        return lambda text: text
    return convert


def _compile(mapping: Dict[str, str], fold=lambda t: t):
    folded: Dict[str, str] = {}
    for spelling, target in mapping.items():
        folded.setdefault(fold(spelling), target)
    ordered = sorted(folded, key=len, reverse=True)
    # A Latin spelling must not match inside a longer word ("Yaso" in "Yasodeen").
    parts = [(r"(?<![A-Za-z])" + re.escape(s) + r"(?![A-Za-z])") if s.isascii() else re.escape(s)
             for s in ordered]
    return re.compile("|".join(parts)), folded


def _plan(drama_id: int, mapping: Dict[str, str], lines, drama: dict, skip_ids=frozenset(), only_ids=None):
    """[(line, new text, names changed)] for the lines the replacement map changes."""
    if not any(k != v for k, v in mapping.items()):
        return []
    fold = _char_folder(drama)
    shown = _in_title_script(drama)
    pattern, folded = _compile(mapping, fold)
    # A novel's chapters are found by their title line's exact text, so rewriting a
    # name inside a title would drop that chapter from the chapter list.
    title_positions = {pos for _n, _t, pos in novel_line_chapters_service.starts_from_manifest(
        drama_id, [novel_line_chapters_service.norm(ln.zh) for ln in lines])}
    plan = []
    for pos, ln in enumerate(lines):
        text = ln.zh or ""
        if (not text or ln.sfx or pos in title_positions or ln.id in skip_ids
                or (only_ids is not None and ln.id not in only_ids)):
            continue
        out, last, count = [], 0, 0
        for m in pattern.finditer(fold(text)):
            new = shown(folded[m.group(0)])
            out.append(text[last:m.start()])
            out.append(new)
            last = m.end()
            count += new != text[m.start():m.end()]
        out.append(text[last:])
        new_text = "".join(out)
        if new_text != text:
            plan.append((ln, new_text, count))
    return plan


def _rewrite(drama_id: int, mapping: Dict[str, str], only_ids=None) -> dict:
    lines = db.load_line_objects(drama_id)
    drama = db.get_drama(drama_id) or {}
    plan = _plan(drama_id, mapping, lines, drama, only_ids=only_ids)
    if not plan:
        return {"lines_changed": 0, "replacements": 0}
    changed_lines, counts = [], {}
    for ln, new_text, count in plan:
        ln.zh = new_text
        changed_lines.append(ln)
        counts[ln.id] = count
    # Only the source text is written, by id, so edits to other fields survive.
    # Compared with what was read above, so a line edited in Review meanwhile is kept.
    stale = set(db.save_lines(drama_id, changed_lines, fields=("zh",),
                              only_if_unchanged=True) or ())
    changed_lines = [ln for ln in changed_lines if ln.id not in stale]
    return {"lines_changed": len(changed_lines),
            "replacements": sum(counts[ln.id] for ln in changed_lines)}


def apply_known_aliases(drama_id: int, only_ids=None) -> dict:
    """Rewrite spellings saved as aliases. Offline and free. Nothing goes in the edit
    log: the lines are new transcription output, not corrections.
    only_ids: just these lines."""
    terms = glossary_service.effective_glossary_terms(drama_id)
    return _rewrite(drama_id, _replacement_map(terms), only_ids)


def after_series_change(drama_id: int) -> dict:
    """A title that joined a series (or moved to another) after it was transcribed gets the
    series' saved spellings on the lines it already has, except lines a person has edited
    (their text is theirs). One History snapshot is taken first, so the whole pass is one
    step to undo. Returns {names_fixed, lines_changed}; never raises."""
    none = {"names_fixed": 0, "lines_changed": 0}
    try:
        mapping = _replacement_map(glossary_service.effective_glossary_terms(drama_id))
        lines = db.load_line_objects(drama_id)
        drama = db.get_drama(drama_id) or {}
        by_person = {r["line_id"] for r in db.list_source_edits(drama_id, -1)
                     if r["path"] == edit_log_service.PERSON}
        plan = _plan(drama_id, mapping, lines, drama, skip_ids=by_person)
        if not plan:
            return none
        db.save_line_history_snapshot(drama_id, lines, "before series spelling fix")
        writes = [(ln.id, {"zh": new, **source_change.flag_values(ln.zh, new, ln.en)},
                   {"zh": ln.zh, "en": ln.en, "flag": ln.flag}) for ln, new, _n in plan]
        missed = set(db.update_lines_fields_if_many(drama_id, writes))
        done = [(ln, new, n) for ln, new, n in plan if ln.id not in missed]
        if done:
            translate_service.sync_translation_status(drama_id)
            edit_log_service.record_source_edits(
                drama_id, [(ln, new) for ln, new, _n in done], "name_fix")
        return {"names_fixed": sum(n for _l, _t, n in done), "lines_changed": len(done)}
    except Exception:
        log.exception("Series spelling fix failed for drama %s", drama_id)
        return none


def after_transcription(drama_id: int, new_line_ids=None) -> dict:
    """The transcription's hook: a failure here must never lose the new lines.
    new_line_ids: the lines the run made. A line it kept may be translated already, and
    nothing would mark its translation as out of date."""
    try:
        return apply_known_aliases(drama_id, new_line_ids)
    except Exception:
        log.exception("Name fixes after transcription failed for drama %s", drama_id)
        return {"lines_changed": 0, "replacements": 0}
