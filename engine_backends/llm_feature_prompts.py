"""engine_backends/llm_feature_prompts.py -- The prompt builders and pure helpers of the
single-prompt LLM features (segmentation, consistency, summary, flagging).

Moved out of engine_backends/llm_tasks.py to keep it under the size ceiling; that
module re-exports these names. The functions that call `call_llm_json` stay there
because tests patch `engine_backends.llm_tasks.call_llm_json`. This module imports
nothing from llm_tasks, so it can be imported on its own.
"""

import functools
import re
import unicodedata

from .flag_reasons import FLAG_REASONS, SYSTEM_FLAG_REASONS
from .line_text import language_name


def smart_segment_lines(en_lines, target_wpm: float = 160, min_seconds: float = 1.2,
                        too_long_margin: float = 1.15, short_ratio: float = 0.4):
    """Post-translation pacing pass (idea borrowed from KrillinAI/
    VideoLingo): flags English lines that are too short to read
    comfortably at their assigned duration, or too long to say
    naturally within it, using a simple words-per-minute estimate.
    Returns a list of {idx, issue, suggestion} for lines worth a second
    look before dubbing -- this doesn't auto-edit anything, just tells
    you where the pacing is likely to feel rushed or dragged out.
    `severity` (how many times over the slot, or how empty it is) lets a
    caller list the worst first."""
    flags = []
    for ln in en_lines:
        # Untranslated lines are already counted as untranslated; flagging them here too inflates the coverage badge.
        if not (ln.en or "").strip():
            continue
        duration = max(ln.end - ln.start, 0.01)
        word_count = len(ln.en.split())
        needed_seconds = word_count / (target_wpm / 60)
        if needed_seconds > duration * too_long_margin:
            flags.append({"idx": ln.idx, "issue": "too_long_for_slot",
                          "severity": needed_seconds / duration,
                          "detail": f"~{needed_seconds:.1f}s needed, only {duration:.1f}s available"})
        elif duration > min_seconds and needed_seconds < duration * short_ratio:
            flags.append({"idx": ln.idx, "issue": "very_short_relative_to_slot",
                          "severity": duration / max(needed_seconds, 0.01),
                          "detail": f"~{needed_seconds:.1f}s needed, {duration:.1f}s available -- "
                                    "may sound like a long pause"})
    return flags


def build_consistency_prompt(batch: list, source_language=None) -> str:
    """The consistency-check prompt for one window of already-translated
    lines. Position-based (1., 2., ...), not id-keyed -- an issue names a
    TERM ("a character's name spelled two ways"), never a specific line,
    so there's no per-line id for the model to echo back here. Shared by
    check_consistency_llm (live) and bulk_translate.py's bulk submission:
    both send byte-for-byte the same prompt for the same
    window of lines."""
    pairs = "\n".join(f"{i+1}. {ln.zh} -> {ln.en}" for i, ln in enumerate(batch))
    return (
        f"Below are {language_name(source_language, 'source-language')} source lines paired with "
        "their English translations, from the "
        "same drama. Look for CONSISTENCY issues: the same source-language name, term, or recurring "
        "phrase translated differently in different lines (e.g. a character's name spelled "
        "two ways, or a recurring term like a nickname/title rendered inconsistently). "
        "Ignore normal translation variation for ordinary sentences -- only flag terms that "
        "should clearly stay fixed (names, titles, recurring phrases) but don't.\n\n"
        'Return ONLY a JSON array of objects: [{"term": "...", "variants": ["...", "..."], '
        '"note": "brief description"}]. Empty array if nothing found. No preamble, no '
        "markdown fences.\n\n" + pairs
    )


# A summary of a very long episode sent every line: 112,000 characters for 4,563 lines, which a
# local model cannot answer inside the request deadline, so the title got no summary after a
# 10-minute wait. An episode over this size is cut to its opening and, mostly, its ending, since
# the next episode needs where things stand now. Shorter episodes are sent whole, as before.
EPISODE_SUMMARY_SOURCE_CHARS = 40_000
_EPISODE_SUMMARY_HEAD_CHARS = 12_000
_CUT_MARK = "\n[... the middle of the episode is left out ...]\n"


def _summary_source(body: str) -> str:
    if len(body) <= EPISODE_SUMMARY_SOURCE_CHARS:
        return body
    tail = EPISODE_SUMMARY_SOURCE_CHARS - _EPISODE_SUMMARY_HEAD_CHARS
    return body[:_EPISODE_SUMMARY_HEAD_CHARS] + _CUT_MARK + body[-tail:]


def build_episode_summary_prompt(lines, character_names=None) -> str:
    """The per-episode running-summary prompt -- one call over the
    WHOLE finished episode's English text, not a per-batch window (unlike
    build_consistency_prompt above), since the point is a fixed, once-per-
    episode artifact that the next episode's translation can afford to
    read. A very long episode is cut to its opening and ending (see above).
    character_names maps a speaker label to a name; a line with a known speaker
    starts with [Name], because without it the engine mixes up who did what."""
    names = character_names or {}
    rows = []
    for ln in lines:
        text = (ln.en or "").strip()
        if text:
            speaker = names.get(ln.speaker) if ln.speaker else None
            rows.append(f"[{speaker}] {text}" if speaker else text)
    body = _summary_source("\n".join(rows))
    return (
        "Below is the complete English translation of one finished episode from an "
        "ongoing series. Write a short running summary for continuity into the NEXT "
        "episode of the same series (a speaker's name in [brackets] starts a line when "
        "it is known): key events, any unresolved plot threads or "
        "questions, and each named character's state at the end of this episode "
        "(relationships, secrets revealed or still hidden, where they ended up). A "
        "few sentences of plain prose -- no preamble, no episode-by-episode recap of "
        "earlier episodes, just what a translator picking up the next episode cold "
        "would need to resolve a callback or an ambiguous reference correctly. Be "
        "concise: say each thing once and do not pad.\n\n"
        'Return ONLY a JSON object: {"summary": "..."}. No markdown fences, no other '
        "keys.\n\n" + body
    )


def build_episode_brief_prompt(source_text: str, source_language=None, fixed_names=None,
                               earlier_episodes: str = "") -> str:
    """The pre-read prompt: the whole untranslated episode in, one short brief out.
    fixed_names is [(source, English)] from the series glossary: the model is told to keep
    them, so the brief can't contradict the glossary every batch is also held to.
    earlier_episodes is the series note, background for who is who."""
    names = "".join(f"- {src} = {en}\n" for src, en in fixed_names or [])
    fixed = ("Fixed names (use exactly these English spellings in the brief, never another):\n"
             + names + "\n") if names else ""
    earlier = ("Earlier episodes of this series (background only, do not repeat it):\n"
               + earlier_episodes.strip() + "\n\n") if earlier_episodes.strip() else ""
    return (
        f"Below is the complete text of one {language_name(source_language, 'source-language')} "
        "episode (a speaker's name in [brackets] starts a line when it is known). Write a "
        "brief for the translator who will translate it in batches without seeing the "
        "rest: who is who and how they address each other, the register of the speech, "
        "recurring names and terms with the English to use for each, and any lines "
        "whose meaning or speaker is ambiguous. Use only what the text says. Keep it "
        "under 200 words.\n\n" + fixed + earlier + source_text + "\n\n"
        'Return ONLY a JSON object: {"brief": "<the brief in English>"}. No preamble, '
        "no markdown fences.")


def glossary_term_forms(term: dict) -> list:
    """The source texts a glossary entry is looked for as: the term, then its aliases."""
    aliases = [a.strip() for a in re.split(r"[|,，、]", term.get("aliases") or "") if a.strip()]
    return [term.get("term_original", "")] + aliases


@functools.lru_cache(maxsize=4096)
def _script_spellings(form: str) -> tuple:
    """form as written, in Simplified and in Traditional characters. The term is converted,
    never the line: folding a line merges characters (後 and 后 both become 后), so a term
    such as 天后 would match inside an ordinary 三天後. One character stays exact: alone,
    it is too ambiguous to convert. Without OpenCC, form only."""
    if len(form) < 2:
        return (form,)
    try:
        import segment
        converted = (segment.opencc_t2s().convert(form), segment.opencc_s2t().convert(form))
    except ImportError:
        return (form,)
    return tuple(dict.fromkeys((form, *converted)))


def source_spellings(term: dict, cross_script: bool = True) -> list:
    """The texts a glossary entry is looked for as in a source line: its forms
    (glossary_term_forms), each also in the other Chinese script unless cross_script is off."""
    forms = [f for f in glossary_term_forms(term) if f]
    if not cross_script:
        return forms
    return list(dict.fromkeys(s for f in forms for s in _script_spellings(f)))


# What OCR of comic lettering gets wrong in kana: size, long-vowel strokes, spacing, and the two
# syllabaries are folded together. Voicing marks are kept: they tell different names apart.
_SMALL_KANA = "ぁぃぅぇぉっゃゅょゎゕゖァィゥェォッャュョヮヵヶㇰㇱㇲㇳㇴㇵㇶㇷㇸㇹㇺㇻㇼㇽㇾㇿ"
_LARGE_KANA = "あいうえおつやゆよわかけアイウエオツヤユヨワカケクシストヌハヒフヘホムラリルレロ"
_ENLARGE_KANA = str.maketrans(_SMALL_KANA, _LARGE_KANA)
_TO_HIRAGANA = {c: c - 0x60 for c in range(ord("ァ"), ord("ヶ") + 1)}
_LENGTH_STROKES = re.compile(r"[ー～〜~\-‐―—−\s]+")


@functools.lru_cache(maxsize=4096)
def _ocr_fold(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).translate(_ENLARGE_KANA).translate(_TO_HIRAGANA)
    return _LENGTH_STROKES.sub("", folded)


def term_in_text(text: str, term: dict, cross_script: bool = True, ocr_tolerant: bool = False) -> bool:
    """Whether text holds the term or one of its aliases, in either Chinese script.
    ocr_tolerant also matches through the slips OCR makes, for text read off a picture."""
    spellings = source_spellings(term, cross_script)
    if any(s in text for s in spellings):
        return True
    if not ocr_tolerant:
        return False
    folded = _ocr_fold(text)
    # A spelling that folds to one character would match almost anywhere.
    return any(len(f) >= 2 and f in folded for f in map(_ocr_fold, spellings))


def matching_glossary_terms(zh: str, glossary_terms, cross_script: bool = True,
                            ocr_tolerant: bool = False) -> list:
    """Glossary entries whose source term (or a recorded alias)
    appears in zh -- the same "in play for this line" heuristic
    line_tools.explain_translation already used, factored out so the
    "what happened here?" view can show the same real, non-fabricated
    match set instead of re-deriving it differently."""
    return [t for t in (glossary_terms or []) if term_in_text(zh, t, cross_script, ocr_tolerant)]


def build_flag_prompt(batch: list, id_fn=lambda ln: ln.idx, source_language=None) -> str:
    """The review-queue prompt for one batch of already-translated lines,
    each numbered by id_fn(ln) (its position by default, matching what
    flag_uncertain_lines' own by_idx lookup expects back). bulk_translate.py's
    bulk submission passes id_fn=lambda ln: ln.id instead --
    results can come back hours later, by which point a position-based id
    could point at an entirely different line if the drama was edited in
    the meantime, where the permanent line id can't."""
    reasons_desc = "\n".join(f"  - {k}: {v}" for k, v in FLAG_REASONS.items())
    pairs = "\n".join(f"[{id_fn(ln)}] {ln.zh} -> {ln.en}" for ln in batch)
    return (
        f"Below are {language_name(source_language, 'source-language')} source lines paired with "
        "their English translations. Flag ONLY "
        "the lines that genuinely need a second look -- most lines need none at all, and "
        "over-flagging defeats the point (the person reviewing this can't tell a real issue "
        "from noise). Reasons worth flagging:\n\n"
        f"{reasons_desc}\n\n"
        'Return ONLY a JSON array: [{"line_idx": 0, "reason": "uncertain_translation", '
        '"note": "brief reason"}]. Empty array if nothing needs flagging (the common case). '
        "No preamble, no markdown fences.\n\n" + pairs
    )


def flaggable_lines(lines) -> list:
    """Translated lines without a system flag, which the model must not replace."""
    return [ln for ln in lines if (ln.en or "").strip() and ln.flag not in SYSTEM_FLAG_REASONS]
