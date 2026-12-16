"""
segment.py -- word segmentation + pronunciation annotation, per source
language. This is what powers the Reader's ruby-text (pinyin/furigana)
display and click-to-define word boundaries.

  zh: jieba (segmentation) + pypinyin (pinyin) -- `pip install jieba pypinyin`.
      jieba's dictionary is built for Simplified Chinese and segments
      Traditional text poorly (many words go unrecognized). For
      chinese_script="traditional", OpenCC (`pip install
      opencc-python-reimplemented`) converts to Simplified just to find
      word BOUNDARIES, then the original Traditional text is sliced using
      those same lengths -- pypinyin's own dictionary covers Traditional
      characters natively, so only the segmentation step needs this detour.
  ja: sudachipy (segmentation, pure-Python, bundles its own dictionary,
      no external MeCab binary needed) + pykakasi (kanji -> hiragana
      reading, for furigana) -- `pip install sudachipy sudachidict_core pykakasi`
  ko: kiwipiepy (segmentation, pure-Python, no external Java dependency
      unlike konlpy) -- `pip install kiwipiepy`. Hangul is already
      phonetic, so no reading annotation is generated for Korean by
      default (nothing to add above the text itself).

Each function returns a list of (word, reading_or_none) tuples in
reading order, ready to render as ruby text. segment_words() is the same
segmentation without the readings (word boundaries only).
"""
import re
from typing import Any

from subtitle_formats import NO_LINE_START

_jieba = None
_sudachi_tokenizer = None
_kakasi = None
_kiwi = None
_budoux_ja = None
_opencc_t2s = None

# jieba's cut time grows with the square of an unbroken run (40k chars took
# 6 s, 500k never finished) and sudachi refuses input over ~49 KB. Cutting
# at sentence ends keeps words whole; the hard cut only applies to text with
# no punctuation at all, where a word split at the seam is the lesser evil.
MAX_SEGMENT_CHARS = 2000
_SENTENCE_END = "。！？!?；;\n.，,、 "


def split_long_text(text: str, limit: int = MAX_SEGMENT_CHARS):
    chunks = []
    while len(text) > limit:
        cut = max(text.rfind(c, limit // 2, limit) for c in _SENTENCE_END) + 1 or limit
        chunks.append(text[:cut])
        text = text[cut:]
    if text:
        chunks.append(text)
    return chunks


def _per_chunk(fn):
    def run(text, *args, **kwargs):
        if len(text) <= MAX_SEGMENT_CHARS:
            return fn(text, *args, **kwargs)
        out = []
        for chunk in split_long_text(text):
            out.extend(fn(chunk, *args, **kwargs))
        return out
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


def opencc_t2s():
    """The shared OpenCC Traditional-to-Simplified converter; ImportError
    when opencc-python-reimplemented isn't installed."""
    global _opencc_t2s
    if _opencc_t2s is None:
        import opencc
        _opencc_t2s = opencc.OpenCC("t2s")
    return _opencc_t2s


_opencc_s2t = None


def opencc_s2t():
    """The shared OpenCC Simplified-to-Traditional converter (characters only, no regional
    phrasing); ImportError when opencc-python-reimplemented isn't installed."""
    global _opencc_s2t
    if _opencc_s2t is None:
        import opencc
        _opencc_s2t = opencc.OpenCC("s2t")
    return _opencc_s2t


def _cut_traditional(text: str):
    """Word-boundary lengths come from segmenting the Simplified conversion
    (jieba's own dictionary); the actual words returned are sliced from the
    ORIGINAL Traditional text, not the converted one -- so the reading
    order's characters are always exactly what was in the source."""
    jieba = _load_jieba()
    simplified = opencc_t2s().convert(text)
    if len(simplified) != len(text):
        # OpenCC's t2s is character-count-preserving for the overwhelming
        # majority of real text; on the rare input where it isn't, slicing
        # the original by the converted text's word lengths would misalign
        # -- fall back to segmenting the original directly rather than risk
        # a bad slice. Still degraded (jieba doesn't know these words), but
        # not actively wrong.
        return list(jieba.cut(text))
    lengths = [len(w) for w in jieba.cut(simplified)]
    words, pos = [], 0
    for length in lengths:
        words.append(text[pos:pos + length])
        pos += length
    return words


def missing_word_segmenters(language: str) -> list:
    """Every package a language's word cuts need but which isn't installed.
    Korean words are space-delimited and need none."""
    import importlib.util
    needs = {"zh": ("jieba",), "ja": ("sudachipy", "sudachidict_core")}.get(language, ())
    return [name for name in needs if importlib.util.find_spec(name) is None]


_READER_PACKAGES = {"zh": ("jieba", "pypinyin"), "ja": ("sudachipy", "sudachidict_core", "pykakasi"),
                    "ko": ("kiwipiepy",)}


def missing_reader_packages(language: str) -> list:
    """Every package the Reader's word readings need for a language that isn't
    installed, so one note can name them all rather than one per failed run."""
    import importlib.util
    return [name for name in _READER_PACKAGES.get(language, ())
            if importlib.util.find_spec(name) is None]


def missing_word_segmenter(language: str):
    """The first package missing_word_segmenters names, else None."""
    return next(iter(missing_word_segmenters(language)), None)


def missing_line_word_segmenter(lines, title_language: str):
    """missing_word_segmenter over the title's language and every language the
    lines are tagged with: a zh/ja line inside a title of another language is
    cut by the same word rules."""
    languages = {title_language, *(getattr(ln, "lang", None) for ln in lines)} - {None, ""}
    return next(filter(None, map(missing_word_segmenter, sorted(languages))), None)


# Japanese negation/conditional endings Sudachi cuts off their stem
# (食べ|ない, それ|なら); a line starting with one reads as broken.
_JA_NO_LINE_START_WORDS = ("ない", "なら", "なく", "なか", "なけ")


def _usable_breaks(text: str, offsets, language: str) -> set:
    out = set()
    for off in offsets:
        if not 0 < off < len(text) or text[off] in NO_LINE_START or text[off].isspace():
            continue
        if language == "ja" and text[off:].startswith(_JA_NO_LINE_START_WORDS):
            continue
        out.add(off)
    return out


def _word_ends(words) -> list:
    pos, ends = 0, []
    for w in words:
        pos += len(w)
        ends.append(pos)
    return ends


def line_break_tiers(text: str, language: str, chinese_script: str = "simplified"):
    """Offsets where a subtitle line may break, best source first (callers
    take the last offset of the first tier that has one in their window), or
    None when no segmenter for the language is installed. Japanese: BudouX
    phrase ends, then Sudachi word ends. Chinese: jieba words. Korean: None,
    since its spaces are handled by the caller."""
    if language not in ("ja", "zh"):
        return None
    tiers = []
    if language == "ja":
        try:
            import budoux
            global _budoux_ja
            if _budoux_ja is None:
                _budoux_ja = budoux.load_default_japanese_parser()
            chunks = _budoux_ja.parse(text)
            if "".join(chunks) == text:
                tiers.append(_usable_breaks(text, _word_ends(chunks), language))
        except ImportError:
            pass
    try:
        words = segment_words(text, language, chinese_script)
        if "".join(words) == text:
            tiers.append(_usable_breaks(text, _word_ends(words), language))
    except ImportError:
        pass
    return tiers or None


def _load_jieba() -> Any:
    global _jieba
    if _jieba is None:
        import jieba
        _jieba = jieba
    return _jieba


def _load_sudachi() -> Any:
    global _sudachi_tokenizer
    if _sudachi_tokenizer is None:
        from sudachipy import tokenizer, dictionary
        _sudachi_tokenizer = dictionary.Dictionary().create()
        globals()["_sudachi_mode"] = tokenizer.Tokenizer.SplitMode.B
    return _sudachi_tokenizer


# Korean and Indonesian write spaces between words. Thai writes them between phrases
# only, which is still the safest break without a Thai word segmenter installed;
# jieba would cut Thai into single letters.
_SPACE_SPLIT_LANGUAGES = ("ko", "id", "th")


@_per_chunk
def segment_words(text: str, language: str, chinese_script: str = "simplified"):
    """Just the words, in order, with no reading annotation -- for callers
    that only need where words start and end (resegment.py), so they don't
    also need pypinyin/pykakasi installed. The words always reassemble into
    exactly `text` for zh/ja. Korean is space-delimited already, so its
    words are simply the space-separated runs (spaces kept as their own
    items) -- no kiwipiepy needed for that."""
    if language in _SPACE_SPLIT_LANGUAGES:
        return [w for w in re.split(r"(\s+)", text) if w]
    if language == "ja":
        sudachi = _load_sudachi()
        return [m.surface() for m in sudachi.tokenize(text, globals()["_sudachi_mode"])]
    jieba = _load_jieba()
    return _cut_traditional(text) if chinese_script == "traditional" else list(jieba.cut(text))


@_per_chunk
def segment_zh(text: str, chinese_script: str = "simplified"):
    jieba = _load_jieba()
    from pypinyin import pinyin, Style
    words = _cut_traditional(text) if chinese_script == "traditional" else list(jieba.cut(text))
    out = []
    for w in words:
        if not w.strip():
            out.append((w, None))
            continue
        py = " ".join(p[0] for p in pinyin(w, style=Style.TONE))
        out.append((w, py))
    return out


@_per_chunk
def segment_ja(text: str):
    global _kakasi
    sudachi = _load_sudachi()
    if _kakasi is None:
        import pykakasi
        _kakasi = pykakasi.kakasi()

    out = []
    for m in sudachi.tokenize(text, globals()["_sudachi_mode"]):
        surface = m.surface()
        if not surface.strip():
            out.append((surface, None))
            continue
        conv = _kakasi.convert(surface)
        reading = "".join(c["hira"] for c in conv)
        # Only show a reading if it differs from the surface text
        # (skip furigana on words that are already kana-only).
        out.append((surface, reading if reading != surface else None))
    return out


@_per_chunk
def segment_ko(text: str):
    global _kiwi
    if _kiwi is None:
        from kiwipiepy import Kiwi
        _kiwi = Kiwi()
    tokens = _kiwi.tokenize(text)
    out = []
    last_end = 0
    for tok in tokens:
        # Kiwi splits contracted forms (갔 -> 가+었) into morphemes sharing one
        # surface span; emit that span once, as written, not the normalised form.
        if tok.start < last_end:
            continue
        if tok.start > last_end:
            out.append((text[last_end:tok.start], None))
        out.append((text[tok.start:tok.end], None))  # Hangul is phonetic; no reading needed
        last_end = tok.end
    if last_end < len(text):
        out.append((text[last_end:], None))
    return out


def segment_and_annotate(text: str, language: str, chinese_script: str = "simplified"):
    if language in ("id", "th"):
        return [(w, None) for w in segment_words(text, language)]
    if language == "ja":
        return segment_ja(text)
    if language == "ko":
        return segment_ko(text)
    return segment_zh(text, chinese_script=chinese_script)


# Pinyin words are spaced, but punctuation sits against the word it belongs to, as in English.
_SPACE_BEFORE_PUNCT = re.compile(r"\s+(?=[，。！？、；：,.!?;:）」』》”’)\]])")
_SPACE_AFTER_PUNCT = re.compile(r"(?<=[（「『《“‘(\[])\s+")
_KANJI = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々]")


def reading_text(text: str, language: str, chinese_script: str = "simplified") -> str:
    """A line's sound as one row: spaced pinyin for Chinese, kana for
    Japanese. "" for other languages, and when the row would only repeat
    the text (a line already all in kana)."""
    if language not in ("zh", "ja") or not (text or "").strip():
        return ""
    import importlib.util
    # Traditional text is cut into words through opencc, an optional extra; pypinyin
    # reads Traditional characters itself, so without it the words are cut as Simplified.
    if chinese_script == "traditional" and importlib.util.find_spec("opencc") is None:
        chinese_script = "simplified"
    pieces = segment_and_annotate(text, language, chinese_script=chinese_script)
    if language == "ja":
        # Kana already spells its sound; only words with kanji are rewritten.
        row = "".join(reading if reading and _KANJI.search(word) else word for word, reading in pieces)
    else:
        row = " ".join((reading or word).strip() for word, reading in pieces if word.strip())
        row = _SPACE_AFTER_PUNCT.sub("", _SPACE_BEFORE_PUNCT.sub("", row))
    return "" if row == text else row
