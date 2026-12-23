"""Post-checks on a translated batch for the ways an id-keyed reply can be
complete and still wrong: two lines merged into one reply, text shifted onto a
neighbouring id, or source script left in the English. Pure functions; the
retry and flagging live in translate_pipeline."""

import functools
import json
import math
import re
import unicodedata

from en_cleanup import drop_em_dashes

# Thresholds are deliberately generous: a false alarm costs a paid re-ask, a
# miss only leaves today's behaviour.
WORDS_PER_CJK_CHAR = 0.5       # subtitle English runs about half a word per CJK character
LONG_FACTOR = 2.5              # a reply this many times the expected words is probably two lines merged
LONG_SLACK_WORDS = 6           # compact source lines legitimately expand a lot in absolute terms
SHORT_FACTOR = 0.25            # a reply this small against a long source probably lost its text to a neighbour
SHORT_MIN_EXPECTED = 6         # short sources ("嗯") have no meaningful minimum length
SOFT_LONG_FACTOR = 1.8         # looser bounds, used only beside a line that already looks wrong
SOFT_SHORT_FACTOR = 0.4
SOFT_MIN_EXPECTED = 4
DUPLICATE_MIN_WORDS = 5        # "There was no gun." is a legitimate reply to near-identical sources (measured: 4 words flagged 26% of ja batches)
CONTAINED_MIN_WORDS = 6        # a short reply inside a longer one ("He's Red John." in a question about him) is normal dialogue
SWAP_MIN_EXPECTED = 6          # swap-fit needs lines long enough for length to tell them apart
SWAP_IMPROVEMENT = 0.5         # swapped replies must fit at least twice as well to count as shifted

FLAG_NOTE = "check: may be merged or shifted"

# Far past "merged": a reply this long for its source is reasoning or
# commentary written into the line, not a translation of it.
ABSURD_LONG_FACTOR = 5
ABSURD_SLACK_WORDS = 15
_REASONING_MARKER = re.compile(r"</?(?:think|thinking|reasoning)>|<\|?channel\|?>", re.IGNORECASE)

_CJK_ONLY = re.compile("[぀-ヿ㐀-䶿一-鿿가-힯ᄀ-ᇿ]")
# Thai is source script too: left in an English reply it is a leak like any CJK.
_CJK = re.compile("[぀-ヿ㐀-䶿一-鿿가-힯ᄀ-ᇿ\u0e01-\u0e5b]")
_CJK_RUN = re.compile("[぀-ヿ㐀-䶿一-鿿가-힯ᄀ-ᇿ\u0e01-\u0e5b]+")
# Thai spells a word in several letters (about four, not counting the vowel and tone
# marks, which take no width), so it earns English words at a lower rate than CJK.
_THAI_LETTER = re.compile("[\u0e01-\u0e30\u0e32\u0e33\u0e3f-\u0e46\u0e4f-\u0e5b]")
WORDS_PER_THAI_LETTER = 0.25
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”|「[^」]*」|『[^』]*』')
_WORD = re.compile(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?")
_SOURCE_SPOKEN = re.compile(r'“[^”]*[぀-ヿ㐀-䶿一-鿿가-힯][^”]*”|「[^」]*」|『[^』]*』')
_ENGLISH_QUOTE = re.compile(r'["“”]')
# 道/说/问... right before the colon that opens a quote, or right after one that closes it.
_SOURCE_TAG = re.compile(r'[道說说问問叫喊答][：:]\s*[“「"『]|[”」"』][，,]?[^“”「」『』，。！？]{1,8}[道說说问問叫喊答]')
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
# A refusal written in place of the line. An apology alone is ordinary dialogue
# ("I'm sorry, but I can't stay.", "Sorry, Your Majesty, I cannot comply."), so the
# same sentence must also speak of the task.
_TASK_REFUSAL = re.compile(
    r"^(?:i'?m sorry|i am sorry|sorry|i apologi[sz]e)\b[^.!?]*?\b(?:can'?t|cannot|can not|won'?t|unable|not able)\b"
    r"[^.!?]*\b(?:translat\w*|assist (?:you )?with|help (?:you )?with (?:this|that)|this request|this content)\b",
    re.IGNORECASE)


def _english_words(text: str) -> int:
    return len(_WORD.findall(text))


def _expected_words(source: str) -> float:
    """English words a source line should come to: CJK characters at a fixed
    rate plus any Latin words already in the source (names, numbers)."""
    return (len(_CJK_ONLY.findall(source)) * WORDS_PER_CJK_CHAR
            + len(_THAI_LETTER.findall(source)) * WORDS_PER_THAI_LETTER
            + len(_WORD.findall(_CJK.sub(" ", source))))


# A generation stuck on one phrase. Real repetition ("thank you" four times) is as long
# as its source asks for, so only a run longer than the whole line needs counts.
LOOP_MAX_PHRASE_WORDS = 12
LOOP_MIN_REPEATS = 4
LOOP_REASON = "repeats one phrase over and over"


def runaway_loop(source: str, reply: str) -> bool:
    """A phrase repeated back to back, far past what the source line can account for."""
    words = [w.lower() for w in _WORD.findall(reply.replace("’", "'"))]
    needed = _expected_words(source) + LONG_SLACK_WORDS
    for size in range(1, LOOP_MAX_PHRASE_WORDS + 1):
        same = 0  # words in a row that equal the word one phrase earlier
        for i in range(size, len(words)):
            same = same + 1 if words[i] == words[i - size] else 0
            repeats = (same + size) // size
            if repeats >= LOOP_MIN_REPEATS and repeats * size > needed:
                return True
    return False


def _norm(text: str) -> str:
    return " ".join(_PUNCT.sub(" ", text.casefold()).split())


@functools.lru_cache(maxsize=1)
def _app_guidance_texts() -> tuple:
    # Imported here: translation_guide imports engine_backends.shared, which imports this module.
    from translate import translation_guide as tguide
    from glossary.glossary_io import TERM_POLICIES
    texts = [p["guidance"] for p in tguide.STYLE_PRESETS.values()]
    texts += [tguide.BASE_TRANSLATION_PRINCIPLES, tguide.BAIHE_SPECIFIC_GUIDANCE,
              tguide.FEMALE_PRONOUN_DEFAULT_GUIDANCE]
    texts += [p["guidance"] for p in TERM_POLICIES.values()]
    return tuple(sorted({t for t in texts if t}, key=len, reverse=True))


def allowed_source_runs(glossary_terms=None, style_guidelines: str = "") -> set:
    """Source-script runs the title deliberately keeps in the English: any run
    in a glossary term or in the title's own part of the style guidelines
    (which carry the glossary). The app's fixed guidance is left out: it names
    她 and 姐姐 as examples, which would otherwise pass a reply that kept them."""
    text = style_guidelines or ""
    for block in _app_guidance_texts():
        text = text.replace(block, " ")
    runs = set(_CJK_RUN.findall(text))
    for term in glossary_terms or []:
        for key in ("term_original", "term_translation"):
            runs.update(_CJK_RUN.findall(term.get(key) or ""))
    return runs


def leftover_source_script(reply: str, allowed_runs=()) -> bool:
    """Source-script text left in the English, outside quotes and kept terms."""
    text = _QUOTED.sub(" ", reply)
    for run in sorted(allowed_runs, key=len, reverse=True):
        text = text.replace(run, " ")
    return bool(_CJK.search(text))


def source_script_share(reply: str) -> float:
    """The part of the reply's non-space characters in CJK script."""
    letters = len(re.sub(r"\s+", "", reply))
    return sum(map(len, _CJK_RUN.findall(reply))) / letters if letters else 0.0


def _parses_as_json(text: str) -> bool:
    # A line may open with a stage direction ("[Sighs] Fine."); only a JSON
    # array written as the line is a malformed reply.
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


# unusable_reply's reason for source script in the reply; Live asks again without the guard on it.
LEFTOVER_SOURCE = "source text left in it"


def unusable_reply(source: str, reply: str, allowed_runs=()):
    """Why this reply can't be written as the English for source at all
    (None when it can): empty, JSON, reasoning markers, a refusal, source
    script left in it, or absurdly long. Stricter checks that only make a line suspect
    live in line_problems."""
    text = reply.strip()
    if not text:
        return "empty"
    if text[0] == "{" or (text[0] == "[" and _parses_as_json(text)):
        return "JSON instead of a line"
    if _REASONING_MARKER.search(text):
        return "reasoning text"
    if _TASK_REFUSAL.match(text.replace("’", "'")):
        return "a refusal"
    if runaway_loop(source, text):
        return LOOP_REASON
    if leftover_source_script(text, allowed_runs):
        return LEFTOVER_SOURCE
    if _english_words(text) > ABSURD_LONG_FACTOR * _expected_words(source) + ABSURD_SLACK_WORDS:
        return "far too long for the line"
    return None


REJECTED_REPLY_NOTE_CHARS = 160


class RejectedReason(str):
    """A rejection reason that also carries the reply it rejected. It stays a plain str for
    every comparison (Live matches LEFTOVER_SOURCE), so the engines' {id: reason} maps need
    no new plumbing to keep the text for the flag note."""

    reply: str

    def __new__(cls, reason: str, reply: str):
        obj = super().__new__(cls, reason)
        obj.reply = reply
        return obj


def flag_unusable_replies(lines, rejected) -> None:
    """Flags lines left untranslated because every reply for them was
    unusable. rejected: {line id: reason} from an engine that checks each
    value (OllamaEngine.last_rejected); anything else flags nothing."""
    if not isinstance(rejected, dict):
        return
    for ln in lines:
        reason = rejected.get(getattr(ln, "id", None))
        if reason and not ln.flag:
            ln.flag = "uncertain_translation"
            ln.flag_note = f"check: the model's reply for this line was unusable ({reason})"
            reply = " ".join(str(getattr(reason, "reply", "")).split())
            if reply:
                shown = reply[:REJECTED_REPLY_NOTE_CHARS] + ("..." if len(reply) > REJECTED_REPLY_NOTE_CHARS else "")
                # The line stays blank, so the rejected text is the only way to tell a good reply from a bad one.
                ln.flag_note += f": {shown}"


def length_issue(source: str, reply: str, soft: bool = False):
    """'long' or 'short' when the reply's length is implausible for the source."""
    expected = _expected_words(source)
    words = _english_words(reply)
    if soft:
        long_factor, short_factor, min_expected = SOFT_LONG_FACTOR, SOFT_SHORT_FACTOR, SOFT_MIN_EXPECTED
    else:
        long_factor, short_factor, min_expected = LONG_FACTOR, SHORT_FACTOR, SHORT_MIN_EXPECTED
    if expected >= min_expected and words > long_factor * expected + LONG_SLACK_WORDS:
        return "long"
    if expected >= min_expected and words < short_factor * expected:
        return "short"
    return None


def _fit_error(source: str, reply: str) -> float:
    return abs(math.log((_english_words(reply) + 1) / (_expected_words(source) + 1)))


def duplicate_positions(sources: list, replies: list) -> set:
    """Positions whose reply is identical to, or contained in, the reply of a
    line with a different source. Both sides are reported: either may be the
    one that took the other's text."""
    norm = [_norm(r) for r in replies]
    found = set()
    for i in range(len(replies)):
        if len(norm[i].split()) < DUPLICATE_MIN_WORDS:
            continue
        for j in range(len(replies)):
            if i == j or sources[i] == sources[j] or not norm[j]:
                continue
            # A source that contains the other legitimately yields a reply that does.
            if sources[i] in sources[j] or sources[j] in sources[i]:
                continue
            contained = (len(norm[j]) > len(norm[i]) and len(norm[i].split()) >= CONTAINED_MIN_WORDS
                         and f" {norm[i]} " in f" {norm[j]} ")
            if norm[i] == norm[j] or contained:
                found.update((i, j))
    return found


def dialogue_lost(source: str, reply: str) -> bool:
    """A novel reply that dropped what its source line has: quotation marks
    around spoken words, or the speaker tag beside them. The tag is judged by
    the words left outside the quotes, so a bare quote with no "he said" fails."""
    if not _SOURCE_SPOKEN.search(source):
        return False
    if not _ENGLISH_QUOTE.search(reply):
        return True
    if not _SOURCE_TAG.search(source):
        return False
    outside = re.sub(r'"[^"]*"|“[^”]*”', " ", reply)
    return _english_words(outside) < 2


def novel_script_leak(reply: str) -> bool:
    """Any CJK character in a novel's English, quotes and kept terms included.
    The general check exempts what a glossary or style profile mentions, but a
    profile that says "keep 凹 as written" made a model leave it in the prose."""
    return bool(_CJK.search(reply or ""))


def line_problems(source: str, reply: str, allowed_runs=(), novel: bool = False) -> list:
    """Problems visible from one line alone. novel: also check that spoken
    words keep their quotation marks and speaker tag, and that no source
    script is left (strictly: see novel_script_leak)."""
    problems = []
    if not reply.strip():
        return problems
    if novel and dialogue_lost(source, reply):
        problems.append("dialogue")
    issue = length_issue(source, reply)
    if issue:
        problems.append(issue)
    if (novel_script_leak(reply) if novel else leftover_source_script(reply, allowed_runs)):
        problems.append("leftover")
    return problems


def suspect_positions(sources: list, replies: list, allowed_runs=(), novel: bool = False) -> dict:
    """{position: reason} for replies in this batch that look merged, shifted or
    untranslated. Positions are indexes into the two parallel lists; an empty
    reply is never suspect here (a missing translation is reported elsewhere)."""
    suspects = {}
    for i, (src, rep) in enumerate(zip(sources, replies)):
        problems = line_problems(src, rep, allowed_runs, novel)
        if problems:
            suspects[i] = problems[0]
    for i in duplicate_positions(sources, [r if r.strip() else "" for r in replies]):
        suspects.setdefault(i, "duplicate")

    # Shift pattern: a line that is only mildly off, next to one that is clearly
    # off, is the other half of the same displaced text.
    # A lost quote says nothing about neighbouring lines, so it is not a shift signal.
    hard = {i for i, reason in suspects.items() if reason != "dialogue"}
    for i in range(len(replies)):
        if i in suspects or not replies[i].strip():
            continue
        beside = (i - 1 in hard) or (i + 1 in hard)
        if beside and length_issue(sources[i], replies[i], soft=True):
            suspects[i] = "shift"

    # Neighbours whose replies fit each other's sources better than their own.
    for i in range(len(replies) - 1):
        a, b = i, i + 1
        if not (replies[a].strip() and replies[b].strip()):
            continue
        if min(_expected_words(sources[a]), _expected_words(sources[b])) < SWAP_MIN_EXPECTED:
            continue
        own = _fit_error(sources[a], replies[a]) + _fit_error(sources[b], replies[b])
        swapped = _fit_error(sources[a], replies[b]) + _fit_error(sources[b], replies[a])
        if own > 0.8 and swapped < own * SWAP_IMPROVEMENT:
            suspects.setdefault(a, "shift")
            suspects.setdefault(b, "shift")
    return suspects


def guard_batch(chunk: list, redo, stop, allowed_runs=(), novel: bool = False) -> list:
    """Checks a translated batch (Lines whose .en is set) and re-asks only the
    suspect ones, in chunks of at most half the batch, so one batch costs at
    most two extra requests and the re-ask is never itself re-checked or looped.

    redo(lines) -> one translation per line in the same order (the engine
    matches them to the lines by id), or None if the request failed; stop() ->
    True when the cost cap, a cancel or an earlier failure says no more
    requests. A re-ask replaces a reply only when it fails fewer checks.

    Returns [(line, reason)] for lines still suspect afterwards; the caller
    flags them."""
    live = [ln for ln in chunk if (ln.en or "").strip()]
    sources = [ln.zh for ln in live]
    replies = [ln.en for ln in live]
    suspects = suspect_positions(sources, replies, allowed_runs, novel)
    if not suspects:
        return []
    half = max(1, math.ceil(len(chunk) / 2))
    positions = sorted(suspects)
    for start in range(0, len(positions), half):
        if stop():
            break
        part = positions[start:start + half]
        redone = redo([live[p] for p in part])
        if redone is None:
            break
        if len(redone) != len(part):
            continue
        # Judged together: a swapped pair only reads as fixed once both halves are in.
        candidate = list(replies)
        for p, new in zip(part, redone):
            if (new or "").strip():
                candidate[p] = new
        still = suspect_positions(sources, candidate, allowed_runs, novel)
        for p in part:
            if candidate[p] is replies[p]:
                continue
            if p not in still or len(line_problems(sources[p], candidate[p], allowed_runs, novel)) < len(
                    line_problems(sources[p], replies[p], allowed_runs, novel)):
                replies[p] = candidate[p]
                live[p].en = drop_em_dashes(candidate[p], sources[p])
    return [(live[p], reason)
            for p, reason in suspect_positions(sources, replies, allowed_runs, novel).items()]


# Imperial words in the English only count when the source carries a measurement
# of its own (metric or Chinese) and none of the imperial kind: 英尺 and 磅 in the
# source make feet and pounds correct, and a line with no measurement has nothing
# to convert ("a mile of road" in a figure of speech would be the model's choice).
_IMPERIAL_IN_ENGLISH = re.compile(
    r"\b(?:feet|foot|inch(?:es)?|miles?|pounds?|lbs?|ounces?|yards?|fahrenheit)\b|\d\s?°\s?F\b",
    re.IGNORECASE)
_MEASURE_IN_SOURCE = re.compile(r"[0-9零一二三四五六七八九十百千两半]\s?(?:米|公里|千米|厘米|公斤|千克|克|度|升|里|丈|尺|寸|斤)")
_IMPERIAL_IN_SOURCE = re.compile(r"英尺|英寸|英里|英吋|磅|盎司|码|华氏|フィート|インチ|マイル|ポンド|피트|인치|마일|파운드|°F")

IMPERIAL_NOTE = "check: metric measurement in the source reads as imperial here"


def converted_to_imperial(source: str, english: str) -> bool:
    """Novel mode keeps the source's units; a line that turns a measurement of
    the source into feet, miles, pounds or Fahrenheit is flagged."""
    return bool(_IMPERIAL_IN_ENGLISH.search(english or "") and _MEASURE_IN_SOURCE.search(source or "")
                and not _IMPERIAL_IN_SOURCE.search(source or ""))


# A model that has seen the prompt's "[Name]" speaker rule sometimes invents the
# prefix itself on a source line that has none; only such a prefix is removed, so
# a source that really opens with a bracketed label keeps its own.
_INVENTED_TAG = re.compile(r"^\s*\[[^\[\]\n]{1,40}\]\s+(?=\S)")


def strip_invented_speaker_tag(source: str, english: str) -> str:
    if (source or "").lstrip().startswith(("[", "【", "［")):
        return english
    return _INVENTED_TAG.sub("", english or "", count=1)



SCRIPT_LEAK_NOTE = "check: Chinese, Japanese or Korean characters left in the English"
NUMBER_NOTE = "check: a number in the source is different or missing in the English"
HEADER_NOTE = "check: a chapter heading was added to this line"

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# "Chapter 1 1:" and similar: a heading the model carried over from the
# batch's chapter marker onto an ordinary paragraph.
_ENGLISH_HEADER = re.compile(r"^\s*(?:chapter|ch\.?)\s*\d+[\s\d]*[:.\-–—]", re.IGNORECASE)
_SOURCE_HEADER = re.compile(r"第.{1,9}[章回话話節节]|^\s*(?:chapter|ch\.?)\s*\d|[0-9０-９]+\s*화", re.IGNORECASE)


def _numbers(text: str) -> set:
    return {n.replace(",", "") for n in _NUMBER.findall(unicodedata.normalize("NFKC", text or ""))}


def changed_number(source: str, english: str) -> bool:
    """A number of two or more digits in the source that the English leaves out
    while writing other numbers (35 degrees turned into 95). English that
    spells the number out has no digits and is not judged: that is the model's
    ordinary choice, and a false alarm costs the reader a look."""
    wanted = {n for n in _numbers(source) if len(n.replace(".", "")) >= 2}
    got = _numbers(english)
    return bool(wanted and got and not wanted <= got)


def added_chapter_header(source: str, english: str) -> bool:
    return bool(_ENGLISH_HEADER.match(english or "") and not _SOURCE_HEADER.search(source or ""))
