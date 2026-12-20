"""
novel_text.py -- the raw source novel as text: chunking it into narration-sized
lines, finding paragraph ends, using it as transcription context, and the
cleanup rules every novel import shares (site chrome lines, ruby readings,
OCR line joins, chapter headings, legacy encodings).
"""

import bisect
import json
import os
import re
import tempfile
from typing import NamedTuple, Optional

from lib.safe_paths import plain_file_in


# A line that's a chapter heading of its own: 第十二章 / 第3回 / 第二卷 /
# 第5話 / 제3화 / 12화 / 序章 / プロローグ / 프롤로그 / "Chapter 12: Title" /
# "Prologue". Kept short and without sentence-ending punctuation, so an
# ordinary sentence that merely starts the same way (第一回合他就输了。 /
# "Chapter and verse, ...") isn't one. Markers that also start everyday
# words (第一部电影, 1화를, 프롤로그가, 番外的, 闲话少说) must be followed by a
# space, a separator, a closing bracket or the end of the line. Downloaded
# TXT files often put 正文, a bracket or a decoration symbol in front
# (正文 第一章 / 【第一章】 / ☆第3章).
_HEADING_END = r"(?=\s|[:：.\-–—】\]］〕]|$)"
_CJK_NUMBER = r"[0-9０-９零〇一二三四五六七八九十百千两兩]+"
_CHAPTER_HEADING_RE = re.compile(
    r"^\s*(?:[☆★◆◇●○■□※◎♦]+\s*)?(?:正文\s*)?(?:卷\s*" + _CJK_NUMBER + r"\s+)?[【\[［〔]?\s*"
    r"(第\s*" + _CJK_NUMBER + r"\s*[章回节節卷]|"
    r"(?:第\s*" + _CJK_NUMBER + r"\s*[話话部篇集幕]|"
    r"제\s*[0-9０-９]+\s*[장화권부]|[0-9０-９]+\s*화|"
    r"番外篇?\s*" + _CJK_NUMBER + r"|最[終终][話话章回]|"
    r"终章|終章|プロローグ|エピローグ|幕間|閑話|闲话|間章|间章|後日談|后日谈|"
    r"프롤로그|에필로그|외전|서장|종장|"
    r"序章|序言|楔子|引子|尾声|尾聲|后记|後記|番外篇?)" + _HEADING_END + "|"
    # Afterword words open ordinary Korean sentences too ("후기 좋았어요"): only alone on the
    # line, or before a separator or bracket.
    r"(?:후기|작가의\s*말)(?=\s*(?:[:：.\-–—】\]］〕]|$))|"
    r"(?P<english>(chapter\s+\S+|episode\s+\S+|ep\.?\s*\d+|ch\.\s*\d+|prologue|epilogue)"
    r"\s*(?:[:：.\-–—\]]|$)))", re.IGNORECASE)
_CHAPTER_HEADING_MAX_CHARS = 60
_SENTENCE_END = tuple("。！？!?…」』”\"")


# A numbered marker followed by a space and a title ("第2章 第二章 被人咬死是什麽感覺？…"): web novels
# end such a title with "？", "！", "?", "!" or a trailing "…" when the title is cut short.
_TITLED_HEADING_RE = re.compile(
    r"^\s*第\s*[0-9０-９零〇一二三四五六七八九十百千两兩]+\s*[章回节節話话]\s+\S")
_TITLE_ENDS_OK = tuple("！？…!?")
# Clause marks and sentence marks inside the text mean a spoken or written sentence that merely
# starts with a chapter number; text alone can't tell the two apart, so a title with a comma stays
# unrecognised. Korean titles are left out because Korean prose ends sentences with "?" and "!".
_NOT_IN_A_TITLE = re.compile(r"[，,、。.!?;；]")


# The marker written twice, in digits and in numerals ("第3章 第三章 ..."): no sentence starts
# like that, so whatever follows is a title, even a quoted line with commas and a long ellipsis.
_DOUBLED_MARKER_RE = re.compile(
    r"^\s*第\s*[0-9０-９]+\s*[章回节節話话]\s+第\s*[零〇一二三四五六七八九十百千两兩]+\s*[章回节節話话]")


def _ends_like_a_title(text: str) -> bool:
    """A Chinese chapter heading with a title may end in ？ ！ ? ! or …, when the rest of the title
    holds no clause or sentence mark, or when the marker is written twice."""
    if _DOUBLED_MARKER_RE.match(text):
        return True
    return (bool(_TITLED_HEADING_RE.match(text)) and text.endswith(_TITLE_ENDS_OK)
            and not _NOT_IN_A_TITLE.search(text[:-1]))


def is_heading_text(text: str) -> bool:
    text = (text or "").strip()
    if not text or len(text) > _CHAPTER_HEADING_MAX_CHARS:
        return False
    if text.endswith(_SENTENCE_END) and not _ends_like_a_title(text):
        return False
    match = _CHAPTER_HEADING_RE.match(text)
    # Korean prose ends its sentences with "."; an English "Chapter 3." stays a heading.
    return bool(match and (match.group("english") or not text.endswith(".")))


# A volume heading groups chapters (第二卷, 제2권, "Volume 2: Title"); the same
# length and punctuation limits keep an ordinary sentence from matching.
_VOLUME_HEADING_RE = re.compile(
    r"^\s*(第\s*[0-9０-９零〇一二三四五六七八九十百千两兩]+\s*[卷部篇]|卷\s*" + _CJK_NUMBER + r"|"
    r"제\s*[0-9０-９]+\s*[권부]|"
    r"(?:volume|vol\.?|book|part)\s+[0-9ivxIVX]+)" + _HEADING_END, re.IGNORECASE)


def is_volume_heading_text(text: str) -> bool:
    text = (text or "").strip()
    if not text or len(text) > _CHAPTER_HEADING_MAX_CHARS or text.endswith(_SENTENCE_END):
        return False
    return bool(_VOLUME_HEADING_RE.match(text))


def heading_title(text: str):
    """What a line that opens with chapter labels says after them, letters and digits
    only ("第1章 第一章 “若是我早些……" -> "若是我早些"), or None when it opens with none."""
    rest, found = (text or "").strip(), False
    while (match := _CHAPTER_HEADING_RE.match(rest)) is not None and match.end():
        rest, found = rest[match.end():].lstrip(" \t:：.-–—"), True
    return re.sub(r"[\W_]+", "", rest).lower() if found else None


def is_chapter_heading(ln) -> bool:
    return is_heading_text(ln.zh) or is_heading_text(ln.en)


_HEADING_RUN = 2


def chapter_starts(text: str) -> list:
    """[(char offset, title)] of the lines that start a chapter in a whole-book
    text (an uploaded .txt or an EPUB's text), or [] when fewer than two do, so
    a text without headings stays one block. A heading only starts a chapter
    when prose follows it before the next heading: a contents page lists every
    title in a row, and those lines must not each become an empty chapter."""
    starts, run, offset = [], [], 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped:
            if is_heading_text(stripped) or is_volume_heading_text(stripped):
                run.append((offset, stripped))
            elif run:
                # A volume heading over a chapter heading (or a chapter with no
                # text) starts where the run starts; a longer run is a contents page.
                first = run[0] if len(run) <= _HEADING_RUN else run[-1]
                starts.append((first[0], run[-1][1]))
                run = []
        offset += len(line)
    return starts if len(starts) >= 2 else []


def chapter_count(text: str) -> int:
    """How many chapters a whole-book text lists: one per heading, plus the front
    matter before the first heading (it gets its own entry in the saved list), and
    one for a non-empty text without headings."""
    if not text.strip():
        return 0
    starts = chapter_starts(text)
    if not starts:
        return 1
    return len(starts) + (1 if text[:starts[0][0]].strip() else 0)


def chapter_spans(text: str) -> list:
    """[(start, end)] char ranges of the chapters of a whole-book text, numbered the way
    chapter_count counts them: text before the first heading is chapter 1, and a text
    without headings is one chapter. Empty for blank text."""
    if not text.strip():
        return []
    starts = [offset for offset, _title in chapter_starts(text)]
    if not starts:
        return [(0, len(text))]
    bounds = ([0] if text[:starts[0]].strip() else []) + starts
    return [(bounds[n], bounds[n + 1] if n + 1 < len(bounds) else len(text))
            for n in range(len(bounds))]


def chapter_line_ranges(line_texts: list) -> list:
    """[(first, last)] positions in `line_texts` of each chapter's lines, numbered like chapter_spans
    (the lines are one per paragraph or chunk, so a chapter always starts on a line)."""
    offsets, total = [], 0
    for text in line_texts:
        offsets.append(total)
        total += len(text) + 1
    spans = chapter_spans("\n".join(line_texts))
    firsts = [bisect.bisect_left(offsets, start) for start, _end in spans]
    return [(first, (firsts[n + 1] if n + 1 < len(firsts) else len(line_texts)) - 1)
            for n, first in enumerate(firsts)]


_CLOSERS = r"[」』”’）)\]】\"']*"
# A "." between digits is a decimal point, not a sentence end.
_ANY_SENTENCE = re.compile(rf".+?(?:[。！？…～]+{_CLOSERS}|[.!?]+(?!\d){_CLOSERS}|$)", re.S)
_SPACED_SENTENCE = re.compile(rf".+?(?:[。！？…～]+{_CLOSERS}|[.!?]+{_CLOSERS}(?=\s|$)|$)", re.S)


def split_sentences(text: str, latin_end_needs_space: bool = True) -> list:
    """Cuts after each sentence end, keeping closing quotes and brackets with the
    sentence they close. Latin ".!?" end a sentence only before whitespace (novel
    prose) or, when latin_end_needs_space is False (spoken-transcript text), anywhere
    except inside a number such as 3.5."""
    pattern = _SPACED_SENTENCE if latin_end_needs_space else _ANY_SENTENCE
    return pattern.findall(text)


def chunk_novel_text(raw_text: str, max_chars: int = 200):
    """Splits novel prose into narration-sized chunks: paragraph-aware,
    falling back to sentence splits for long paragraphs. Used for the
    'novel narration' content mode where there's no source audio to
    align to -- these chunks become the Lines directly."""
    raw_text = raw_text.strip()
    paragraphs = [p.strip() for p in re.split(r"\n+", raw_text) if p.strip()]
    chunks = []
    for para in paragraphs:
        if len(para) <= max_chars:
            chunks.append(para)
        else:
            # ASCII . ! ? only end a sentence before whitespace, so "3.5" and "e.g." stay whole.
            sentences = split_sentences(para)
            buf = ""
            for s in sentences:
                if len(buf) + len(s) > max_chars and buf:
                    chunks.append(buf)
                    buf = s
                else:
                    buf += s
                # No sentence end to split on: wrap at the limit rather than emit an oversized line.
                while len(buf) > max_chars:
                    chunks.append(buf[:max_chars])
                    buf = buf[max_chars:]
            if buf:
                chunks.append(buf)
    return [c.strip() for c in chunks if c.strip()]


def novel_paragraph_ends(lines, source_text: str):
    """Set of line idx whose line ends a paragraph of `source_text` -- the
    novel text the lines were chunked from (chunk_novel_text only ever
    splits a paragraph into pieces that join back into it). None when the
    lines no longer match the source (edited, merged or re-split since),
    rather than a guess that would put breaks in the wrong places."""
    paragraphs = [re.sub(r"\s+", "", p) for p in re.split(r"\n+", source_text or "") if p.strip()]
    ends, buf, p = set(), "", 0
    for ln in lines:
        piece = re.sub(r"\s+", "", ln.zh or "")
        if not piece:
            continue
        if p >= len(paragraphs):
            return None
        buf += piece
        if buf == paragraphs[p]:
            ends.add(ln.idx)
            buf, p = "", p + 1
        elif not paragraphs[p].startswith(buf):
            return None
    return ends if p == len(paragraphs) and not buf else None


# ---------------------------------------------------------------------------
# Using the raw source novel as transcription context
# ---------------------------------------------------------------------------

def extract_novel_excerpt_for_prompt(novel_text: str, max_chars: int = 800) -> str:
    """
    Pulls a usable excerpt from the raw novel for Whisper's initial_prompt.

    Whisper's initial_prompt has a real, hard limit -- only roughly the
    last ~224 tokens actually influence decoding, and anything before that
    is silently wasted. So this deliberately does NOT hand over a whole
    novel; it takes a bounded excerpt from early in the text, which is
    normally where the drama's episode 1 audio corresponds to.

    Kept separate from build_initial_prompt() (which lists proper nouns)
    so a caller can combine both: names first as the highest-value part,
    then a slice of real prose for phrasing and rhythm, trimmed to fit.
    """
    text = re.sub(r"\s+", " ", (novel_text or "").strip())
    if not text:
        return ""
    return text[:max_chars]


def combine_initial_prompt(name_prompt: str, novel_excerpt: str, max_chars: int = 900) -> str:
    """
    Merges the name-list prompt with a novel excerpt, names first since
    they're the highest-value part and must not get truncated away.
    """
    parts = [p for p in (name_prompt.strip(), novel_excerpt.strip()) if p]
    combined = "".join(parts)
    return combined[:max_chars]


_NOVEL_FALLBACK_ENCODINGS = ("utf-8-sig", "gb18030", "cp949", "big5", "cp932")
_KANA = re.compile(r"[\u3040-\u30ff]")


def decode_novel_bytes(data: bytes) -> str:
    """Novel text from a .txt/.md file in the encoding it was saved in. Chinese web
    novels are often GBK and Japanese ones Shift-JIS; decoding those as UTF-8 with
    errors ignored leaves a mostly empty text with no error."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # GB18030 accepts most Shift-JIS byte pairs and returns CJK noise, so text
    # that reads as Japanese kana under Shift-JIS is taken as Shift-JIS.
    try:
        japanese = data.decode("cp932")
    except UnicodeDecodeError:
        japanese = ""
    if japanese and len(_KANA.findall(japanese)) >= 0.1 * len(japanese):
        return japanese
    text, _encoding = best_decoding(data, _NOVEL_FALLBACK_ENCODINGS[1:])
    if text is not None:
        return text
    raise ValueError("This text file is not in a text encoding Baihe can read "
                     "(tried UTF-8, GBK, Shift-JIS, Korean and Big5). Save it as UTF-8 and try again.")


def load_novel_text_for_context(file_bytes: bytes, filename: str) -> str:
    """
    Extracts plain text from an uploaded novel file for use as
    transcription/alignment context. Supports .txt/.md directly and
    .epub via epub_io (falls back to a clear error rather than silently
    returning nothing if ebooklib isn't installed).
    """
    name = (filename or "").lower()
    if name.endswith(".epub"):
        import tempfile
        import os as _os
        try:
            from novel import epub_io
        except ImportError as exc:
            raise ImportError(
                "Reading .epub needs an extra package:\n    pip install ebooklib"
            ) from exc
        with tempfile.NamedTemporaryFile(prefix="baihe_tmp_", suffix=".epub", delete=False) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name
        try:
            return epub_io.import_epub_text(tmp_path)
        finally:
            _os.unlink(tmp_path)
    return decode_novel_bytes(file_bytes)


def best_decoding(data: bytes, encodings) -> tuple:
    """(text, encoding) for the first of `encodings` that decodes `data`, unless a
    later one that also decodes reads clearly more like real text. GB18030 decodes
    most Big5 bytes without an error into kana, Greek and box symbols, so "first
    that decodes" turned a traditional-Chinese novel into noise. (None, None) when
    none decode."""
    best: tuple[str, str, float] | None = None
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        score = _plausible_share(text)
        if best is None:
            best = (text, encoding, score)
        elif score >= best[2] + _CLEARLY_BETTER:
            best = (text, encoding, score)
    return (best[0], best[1]) if best else (None, None)


_CLEARLY_BETTER = 0.05
_PLAUSIBLE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\u3041-\u3096\u30a1-\u30fa\u30fc\uac00-\ud7a3"
                        r"\uff01-\uff5e\u2010-\u205e\u2460-\u24ff\u2500-\u257f\u25a0-\u25ff\u2600-\u26ff"
                        r"\u00b7\x21-\x7e]")


def _plausible_share(text: str) -> float:
    """Share of the visible characters that are common CJK, kana, Hangul, ASCII or
    everyday punctuation: near 1 for correctly decoded prose."""
    sample = re.sub(r"\s+", "", text[:200_000])
    if not sample:
        return 0.0
    return len(_PLAUSIBLE.findall(sample)) / len(sample)


# ---------------------------------------------------------------------------
# Cleaning imported chapter text
# ---------------------------------------------------------------------------
# One table for every way a chapter comes in (site adapters, the extractor for
# sites with no adapter, browser-extension captures), so a site's leftovers are
# added here once instead of in each adapter. A rule only ever drops a whole,
# short line: prose that mentions a website or "the next chapter" is kept.

RUBY_READING_TAGS = ("rt", "rp")   # furigana: keep the base text only

_NAV_TOKENS = re.compile(
    r"上一[章页頁话話节節]|下一[章页頁话話节節]|(?:返回)?(?:章[节節])?目[录錄]|返回(?:书页|書頁|首页|首頁)|"
    r"加入[书書]签|加入[书書]籤|投推[荐薦]票|回到[顶頂]部|[书書]架|前の話|次の話|前へ|次へ|目次|이전화|다음화|목록|"
    r"previous chapter|next chapter|table of contents|\bprev(?:ious)?\b|\bnext\b|\bcontents\b|"
    r"\bindex\b|\btoc\b", re.IGNORECASE)
# These also stand alone in prose ("Next", "目录"), so alone on a line they are
# kept; next to another nav word or a separator they are a nav row.
_AMBIGUOUS_NAV = re.compile(r"(?:目[录錄]|[书書]架|前へ|次へ|目次|목록|prev(?:ious)?|next|contents|index|toc)",
                            re.IGNORECASE)
_NAV_ARROWS = re.compile(r"[|｜/／·•←→«»<>‹›]")
_NAV_SEPARATORS = re.compile(r"[\s|｜]+")
_NAV_FILLER = re.compile(r"[\s|｜/／·•←→«»<>‹›【】\[\]()（）:：\-–—>]+")
_DOMAIN = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+(?:com|net|org|cc|cn|info|top|xyz|me|tw|la|vip|io|co|"
                     r"biz|pw|tv)\b", re.IGNORECASE)
_SITE_WORDS = re.compile(r"本站|本[书書]首[发發]|首[发發]域名|手[机機]版|[记記]住.{0,12}(?:地址|域名|[网網]址)|"
                         r"收藏本|[书書]友|最新章[节節]|更新最快|latest (?:chapters?|updates)",
                         re.IGNORECASE)
_PAGING = re.compile(r"本章未完|[点點]击下一[页頁]|[请請][点點]击下一|章[节節]错误|章[节節]錯誤|"
                     r"[点點]此[举舉][报報]")
_MAX_JUNK_LINE = 120
# Notices a reader site prints above or below the chapter. Their words also occur in prose
# ("please continue reading"), so they only count in the first and last lines of a long text.
_EDGE_NOTICE = re.compile(
    r"[关關][闭閉].{0,12}[阅閱][读讀]模式|[开開][启啟].{0,12}[阅閱][读讀]模式|[连連][续續][阅閱][读讀]模式|"
    r"[阅閱][读讀][体體][验驗]|[内內]容未完|[请請][继繼][续續][阅閱][读讀]下一[页頁]|"
    r"求(?:月票|推[荐薦]票|收藏|[订訂][阅閱])|"
    r"続きは次の(?:ページ|頁)|다음\s*페이지(?:에서)?\s*계속|"
    r"continue reading on the next page|continuous reading mode", re.IGNORECASE)
# What a reader page prints under the chapter before its comments and recommended-book list. The
# text from the first such line in the second half of the page on is not the chapter.
_TAIL_MARKER = re.compile(r"\s*(?:【(?:19|20)\d{6}】|提交(?:錯誤|错误)|每日推[薦荐書书]|更多\s*[>＞»》]+|下一[章篇]\s*[:：])")
_TAIL_STAMP = re.compile(r"\s*\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}\s*$")
_TAIL_NEIGHBOURS = 6   # one marker alone could be prose; a second one close by is a page's list
_EDGE_LINES = 3
_MIN_LINES_FOR_EDGE = 8   # a short capture or selection is left exactly as the person chose it


def is_site_chrome_line(line: str) -> bool:
    """True for a line that is the website, not the novel: a row of chapter
    navigation, a "remember our address" line, or a "continue on the next page"
    notice."""
    text = (line or "").strip()
    if not text or len(text) > _MAX_JUNK_LINE:
        return False
    if _NAV_TOKENS.search(text) and not _NAV_FILLER.sub("", _NAV_TOKENS.sub("", text)):
        tokens = _NAV_TOKENS.findall(text)
        if len(tokens) > 1 or _NAV_ARROWS.search(text) or not _AMBIGUOUS_NAV.fullmatch(tokens[0]):
            return True
    if _NAV_SEPARATORS.fullmatch(text):    # what is left of a nav row split into links
        return True
    if _DOMAIN.search(text) and (_SITE_WORDS.search(text) or not _DOMAIN.sub("", text).strip(" :：。.")):
        return True
    return len(text) <= 60 and bool(_PAGING.search(text))


def drop_site_chrome(text: str) -> str:
    return "\n".join(line for line in (text or "").split("\n") if not is_site_chrome_line(line))


def _is_edge_notice(line: str) -> bool:
    text = line.strip()
    return 0 < len(text) <= 60 and bool(_EDGE_NOTICE.search(text))


def drop_page_notices(text: str) -> str:
    """A captured page's text without the site's own lines. Short texts are returned
    as they are: a selection is exactly what the person chose."""
    text = text or ""
    if sum(1 for line in text.split("\n") if line.strip()) < _MIN_LINES_FOR_EDGE:
        return text
    return drop_edge_notices(drop_page_tail(drop_site_chrome(text)))


def drop_edge_notices(text: str) -> str:
    """`text` without reader-site notices in its first and last lines."""
    lines = (text or "").split("\n")
    filled = [i for i, line in enumerate(lines) if line.strip()]
    if len(filled) < _MIN_LINES_FOR_EDGE:
        return text or ""
    edges = set(filled[:_EDGE_LINES] + filled[-_EDGE_LINES:])
    return "\n".join(line for i, line in enumerate(lines) if not (i in edges and _is_edge_notice(line)))


def drop_page_tail(text: str) -> str:
    """`text` without the comments and recommended-book list a reader page prints
    under its chapter: from the first marker line in the second half of the text that
    has another marker or a timestamp line close after it."""
    lines = (text or "").split("\n")
    filled = [i for i, line in enumerate(lines) if line.strip()]
    if len(filled) < _MIN_LINES_FOR_EDGE:
        return text or ""
    for pos in range(len(filled) // 2, len(filled)):
        if not _TAIL_MARKER.match(lines[filled[pos]]):
            continue
        near = filled[pos + 1:pos + 1 + _TAIL_NEIGHBOURS]
        if any(_TAIL_MARKER.match(lines[i]) or _TAIL_STAMP.match(lines[i]) for i in near):
            return "\n".join(lines[:filled[pos]]).rstrip("\n")
    return text


def drop_repeated_heading(text: str) -> str:
    """`text` without a chapter heading printed twice in a row. Some sites repeat
    the title under itself; left in, each copy is a chapter start of its own, so
    EPUB export and narration get an empty chapter or a second marker."""
    kept: list[str] = []
    last = ""
    for line in (text or "").split("\n"):
        key = " ".join(line.split())
        if key:
            if key == last and is_heading_text(key):
                continue
            last = key
        kept.append(line)
    return "\n".join(kept)


# ---------------------------------------------------------------------------
# Chapter OCR output
# ---------------------------------------------------------------------------

_CJK = r"\u2014\u2026\u3000-\u303f\u3041-\u3096\u30a1-\u30fa\u30fc\u4e00-\u9fff\uff01-\uff5e“”‘’"
# Tesseract puts a space between Chinese and Japanese characters; Korean keeps its
# word spaces, so Hangul is not in the class.
_CJK_GAP = re.compile(rf"(?<=[{_CJK}])[ \t]+(?=[{_CJK}])")
_CJK_EDGE = re.compile(rf"[{_CJK}]")
_LINE_END = tuple("。！？!?…」』”\"：:）)—～~♪")
_PAGE_NUMBER = re.compile(r"[-—\s]*\d{1,4}[-—\s]*")


def tidy_ocr_text(text: str) -> str:
    """OCR of a chapter's page images, as paragraphs: the spaces OCR puts between
    CJK characters removed, and each screen line joined to the next until a line
    ends a sentence (so a paragraph that wraps over several lines, or over a page
    break, is one paragraph again). Headings stay lines of their own."""
    lines = [_CJK_GAP.sub("", ln.strip()) for ln in (text or "").splitlines()]
    paragraphs, buf = [], ""
    for line in lines:
        if not line or _PAGE_NUMBER.fullmatch(line):
            continue
        if is_heading_text(line):
            if buf:
                paragraphs.append(buf)
            paragraphs.append(line)
            buf = ""
            continue
        if buf:
            # Screen lines in CJK prose wrap anywhere, even inside a Latin word.
            glue = "" if len(_CJK_EDGE.findall(buf)) * 2 >= len(buf) else " "
            buf += glue + line
        else:
            buf = line
        if buf.endswith(_LINE_END):
            paragraphs.append(buf)
            buf = ""
    if buf:
        paragraphs.append(buf)
    return "\n".join(paragraphs)


# Where the novel's source text is saved beside its title: narration and the
# translate pipeline both read it, so it lives here and not with the dub code.
NOVEL_SOURCE_FILENAME = "novel_narration_source.txt"
# Narration is written as FLAC; a title narrated before that holds only the WAV
# and must keep playing, so every reader looks the file up by this list (newest first).
NARRATION_TRACK_NAMES = ("narration_track.flac", "narration_track.wav")


# A finished track that could not take the usual name (Windows refuses the replace while the
# Reader still streams the old track) waits under this one until a read can swap it in.
NARRATION_WAITING_NAME = "narration_track.next.flac"


def find_narration_track(drama_dir: str) -> Optional[str]:
    """File name of the title's narration track, or None. Symlinks are skipped
    so a link planted in the folder is never served. A newer track waiting
    under NARRATION_WAITING_NAME is swapped in first, and is the one named
    while the old track is still held open."""
    if _swap_in_waiting_track(drama_dir):
        return NARRATION_WAITING_NAME
    for name in NARRATION_TRACK_NAMES:
        path = os.path.join(drama_dir, name)
        if os.path.isfile(path) and not os.path.islink(path):
            return name
    return None


def _swap_in_waiting_track(drama_dir: str) -> bool:
    """Whether the waiting track is newer than the title's track and still could not replace it."""
    waiting = os.path.join(drama_dir, NARRATION_WAITING_NAME)
    if not os.path.isfile(waiting) or os.path.islink(waiting):
        return False
    current = os.path.join(drama_dir, NARRATION_TRACK_NAMES[0])
    try:
        # A track made after the waiting one took the usual name: the waiting one is stale.
        if os.path.isfile(current) and os.path.getmtime(current) > os.path.getmtime(waiting):
            os.remove(waiting)
            _log_waiting_track("was dropped: a newer track took the usual name")
            return False
        os.replace(waiting, current)
        _log_waiting_track("was swapped in now that the old track is free")
        return False
    except OSError:
        # Not logged: every read while the old track still plays lands here.
        return os.path.isfile(waiting)


def _log_waiting_track(outcome: str) -> None:
    import applog
    applog.get_logger().info(f"narration: the finished track that waited while the old one was in use {outcome}")
# Chapter-move bookkeeping in a title's folder. Title copies leave out both: a copied journal
# would have the copy's start-up recovery act on files that aren't the move's. Backups leave out
# only the lock; they keep the journal so a restore can finish or undo the move.
CHAPTER_MOVE_JOURNAL_FILENAME = ".chapter-move.json"
CHAPTER_MOVE_LOCK_FILENAME = ".chapter-move.lock"


# Text appended to the translation text that has no lines yet: {"chars": appended characters waiting,
# "length": the text's length when they were appended}. It lets a failed "add chapters" be finished
# without re-cutting the whole text (which would drop lines edited in Review).
PENDING_LINES_FILENAME = "novel_pending_lines.json"


class PendingLines(NamedTuple):
    chars: int
    length: int
    # Set while the lines are being appended: how many lines the title had and how many are being added. They
    # tell a retry whether a stop between saving the lines and clearing this marker left them already added.
    base: Optional[int] = None
    added: Optional[int] = None


def read_pending_lines(drama_dir: str) -> Optional[PendingLines]:
    """What is waiting for lines, or None when nothing is."""
    try:
        with open(os.path.join(drama_dir, PENDING_LINES_FILENAME), encoding="utf-8") as f:
            data = json.load(f)
        chars, length = int(data["chars"]), int(data["length"])
        base = int(data["base"]) if data.get("base") is not None else None
        added = int(data["added"]) if data.get("added") is not None else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return PendingLines(chars, length, base, added) if chars > 0 and length >= chars else None


def write_pending_lines(drama_dir: str, chars: int, length: int,
                        base: Optional[int] = None, added: Optional[int] = None) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".pending_", suffix=".part", dir=drama_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"chars": chars, "length": length, "base": base, "added": added}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(drama_dir, PENDING_LINES_FILENAME))
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def lines_hold_tail(line_texts: list, tail: str, added: int) -> bool:
    """True when the last `added` lines are exactly `tail` cut up (whitespace aside)."""
    if added <= 0 or len(line_texts) < added:
        return False
    squash = lambda t: "".join(t.split())
    return squash("".join(line_texts[-added:])) == squash(tail)


def clear_pending_lines(drama_dir: str) -> None:
    try:
        os.remove(os.path.join(drama_dir, PENDING_LINES_FILENAME))
    except FileNotFoundError:
        pass


# How many chapters the phone has saved to the title that are not yet in its translation text. The
# server keeps this count itself so a phone cannot name a bigger one and put back chapters the owner cut.
PHONE_ADDED_FILENAME = "novel_phone_added.json"


def read_phone_added(drama_dir: str) -> int:
    try:
        with open(os.path.join(drama_dir, PHONE_ADDED_FILENAME), encoding="utf-8") as f:
            return max(0, int(json.load(f)["count"]))
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def write_phone_added(drama_dir: str, count: int) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".phone_added_", suffix=".part", dir=drama_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"count": count}, f)
        os.replace(tmp, os.path.join(drama_dir, PHONE_ADDED_FILENAME))
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def clear_phone_added(drama_dir: str) -> None:
    try:
        os.remove(os.path.join(drama_dir, PHONE_ADDED_FILENAME))
    except FileNotFoundError:
        pass


def narration_paragraph_ends(lines, drama_dir: str):
    """Set of line idx that end a paragraph of the novel's saved source
    text (see novel_paragraph_ends), or None if there's no source
    text or the lines no longer match it."""
    path = os.path.join(drama_dir, NOVEL_SOURCE_FILENAME)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return novel_paragraph_ends(lines, f.read())


MAX_REFERENCE_BYTES = 32 * 1024 * 1024


def read_title_text_file(folder: str, filename, max_bytes: int | None = MAX_REFERENCE_BYTES) -> Optional[str]:
    """The UTF-8 text of a file stored under a title's folder, or None when the stored name is
    not a plain file in it, is missing, or is over max_bytes. A restored or imported row can
    hold any filename, and this text goes to the translation engine."""
    path = plain_file_in(folder, filename)
    if path is None or not os.path.isfile(path):
        return None
    if max_bytes is not None and os.path.getsize(path) > max_bytes:
        return None
    with open(path, "r", encoding="utf-8") as f:
        return f.read()
