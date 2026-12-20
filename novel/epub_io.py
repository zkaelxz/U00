"""
epub_io.py -- EPUB import/export for novel-narration mode. Read
chapter text out of an .epub you already own, and export a finished
translation back as a proper .epub for e-reader apps.

Requires `pip install ebooklib beautifulsoup4`.
"""

import html
import mimetypes
import os
import posixpath
import re

from core import SOURCE_LANGUAGES
from lib.safe_paths import plain_file_in
from novel.novel_text import RUBY_READING_TAGS, is_chapter_heading

IMG_TOKEN_RE = re.compile(r"\[\[IMG:([^\]]+)\]\]")


def import_epub_text(epub_path: str, chapter_range: tuple | None = None, images_dir: str | None = None) -> str:
    """Extracts plain text from an EPUB's chapters, in reading order,
    joined with blank lines between chapters. chapter_range: optional
    (start, end) 0-indexed chapter slice, for importing just part of a
    long book instead of the whole thing at once.

    images_dir: when given, any image an in-range
    chapter's HTML references is extracted there (its own filename,
    de-duplicated across chapters by that filename) and its position in
    the returned text is marked with a [[IMG:filename]] placeholder, so
    export_epub can put the same image back in the same spot later.
    Without images_dir (the default), behavior is unchanged from before
    this: images are silently dropped, same as a bare .get_text() always
    did."""
    import ebooklib
    from ebooklib import epub
    from bs4 import BeautifulSoup

    book = epub.read_epub(epub_path)
    chapters = [item for item in book.get_items() if item.get_type() == ebooklib.ITEM_DOCUMENT]

    if chapter_range:
        start, end = chapter_range
        chapters = chapters[start:end]

    texts = []
    for ch in chapters:
        soup = BeautifulSoup(ch.get_content(), "html.parser")
        for tag in soup(["script", "style", *RUBY_READING_TAGS]):
            tag.decompose()
        if images_dir:
            chapter_dir = posixpath.dirname(ch.get_name())
            for img_tag in soup.find_all("img"):
                src = img_tag.get("src")
                if not src:
                    img_tag.decompose()
                    continue
                if not isinstance(src, str):
                    raise TypeError("an <img> src is a single-valued attribute")
                resolved_href = posixpath.normpath(posixpath.join(chapter_dir, src))
                image_item = book.get_item_with_href(resolved_href)
                if image_item is None:
                    img_tag.decompose()
                    continue
                fname = posixpath.basename(resolved_href)
                os.makedirs(images_dir, exist_ok=True)
                # The book names the file: a "\\" or ":" in it is a path on Windows.
                dest = plain_file_in(images_dir, fname)
                if dest is None:
                    img_tag.decompose()
                    continue
                with open(dest, "wb") as f:
                    f.write(image_item.get_content())
                img_tag.replace_with(f"\n[[IMG:{fname}]]\n")
        text = soup.get_text(separator="\n").strip()
        if text:
            texts.append(text)
    return "\n\n".join(texts)


def _chapter_groups(lines, field: str, lines_per_chapter: int):
    """[(heading line or None, body lines, part)] for the book's chapters. A novel
    that has its own chapter headings (novel_text.is_chapter_heading) is
    split at them, each chapter named by its heading; text before the first
    heading is a chapter of its own. No chapter holds more than
    lines_per_chapter lines: a longer one continues as part 2, 3, ... and
    without headings the book is fixed runs of that many lines. The heading
    line itself is the chapter's title, not part of its body."""
    starts = [i for i, ln in enumerate(lines)
              if getattr(ln, field, "").strip() and is_chapter_heading(ln)]
    if not starts:
        return [(None, lines[i:i + lines_per_chapter], 1)
                for i in range(0, len(lines), lines_per_chapter)]
    groups = []
    if any(getattr(ln, field, "").strip() for ln in lines[:starts[0]]):
        groups.append((None, lines[:starts[0]]))
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        groups.append((lines[start], lines[start + 1:end]))
    # One heading (a lone 序章, or a false match) must not turn the rest of a
    # long book into a single chapter: an over-long chapter continues in parts.
    capped = []
    for heading, chunk in groups:
        for i in range(0, max(len(chunk), 1), lines_per_chapter):
            part = i // lines_per_chapter + 1
            capped.append((heading, chunk[i:i + lines_per_chapter], part))
    return capped


def _chapter_title(heading, part: int, chapter_num: int, field: str) -> str:
    fallback = f"Chapter {chapter_num}"
    if heading is None:
        return fallback
    fields = ("en", "zh") if field == "bilingual" else (field,)
    title = next((t for t in (" ".join(getattr(heading, f, "").split()) for f in fields) if t), fallback)
    return title if part == 1 else f"{title} ({part})"


def _line_html(text, paragraph, image_item):
    """One line's text as HTML fragments -- plain text as paragraph(text),
    an [[IMG:filename]] placeholder as an <img> tag referencing the
    embedded image (once image_item resolves it; no image_item drops it),
    everything in its original left-to-right order within the line."""
    parts = []
    pos = 0
    for m in IMG_TOKEN_RE.finditer(text):
        before = text[pos:m.start()].strip()
        if before:
            parts.append(paragraph(before))
        item = image_item(m.group(1)) if image_item else None
        if item:
            parts.append(f'<img src="{html.escape(item.file_name)}" alt=""/>')
        pos = m.end()
    tail = text[pos:].strip()
    if tail:
        parts.append(paragraph(tail))
    return parts


def _english_html(text: str) -> str:
    return f'<p class="en" lang="en">{html.escape(text)}</p>'


def _paragraph_html(text: str, reading_language, chinese_script: str) -> str:
    if reading_language:
        return f"<p>{_ruby_html(text, reading_language, chinese_script)}</p>"
    return f"<p>{html.escape(text)}</p>"


def _heading_html(heading, title: str, field: str, original) -> str:
    """The chapter's <h1>; a two-language book titles it in English and
    keeps the original heading under it."""
    source = " ".join((getattr(heading, "zh", "") or "").split()) if heading is not None else ""
    english = " ".join((getattr(heading, "en", "") or "").split()) if heading is not None else ""
    if field != "bilingual" or not source or not english or english == source:
        return f"<h1>{html.escape(title)}</h1>"
    return f'<h1 lang="en">{html.escape(title)}</h1>\n{original(source)}'


_KANJI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々]")


def _ruby_html(text: str, language: str, chinese_script: str) -> str:
    import segment

    out = []
    for word, reading in segment.segment_and_annotate(text, language, chinese_script=chinese_script):
        # pypinyin hands back punctuation and Latin text as their own "reading",
        # and katakana needs no hiragana over it.
        if (reading and word.strip() and reading != word
                and (language != "ja" or _KANJI_RE.search(word))):
            # <rp> shows the reading in brackets on a reader without ruby support.
            out.append(f"<ruby>{html.escape(word)}<rp>(</rp><rt>{html.escape(reading)}</rt>"
                       "<rp>)</rp></ruby>")
        else:
            out.append(html.escape(word))
    return "".join(out)


def export_epub(lines, title: str, author: str, out_path: str, field: str = "en",
                 lines_per_chapter: int = 200, images_dir: str | None = None,
                 source_language: str | None = None, readings: bool = False,
                 chinese_script: str = "simplified"):
    """Exports translated (or original) lines as a proper .epub, split
    into chapters at the novel's own chapter headings, or into chapters of
    `lines_per_chapter` lines each when it has none (_chapter_groups). field: 'en' for the
    translation, 'zh' for the raw text, 'bilingual' for each original
    paragraph followed by its English.

    readings: with 'zh' or 'bilingual', pinyin or furigana over the
    original as <ruby> (segment.segment_and_annotate); its ImportError
    reaches the caller.

    images_dir: a directory (e.g. import_epub_text's
    own images_dir, or a drama's Scanlate page images) to resolve
    [[IMG:filename]] placeholders in a line's text against, embedding
    the matching file inline at that exact position instead of as plain
    text. A placeholder with no images_dir given, or naming a file that
    isn't actually there, is dropped rather than left as visible
    [[IMG:...]] text in the reader's output. Each distinct filename is
    embedded once even if it's referenced from more than one chapter.

    source_language: the drama's source language ('zh', 'ja', 'ko'), used
    as the book language when field is not 'en'; unknown falls back to 'zh'.

    The file is written to a temp file beside out_path and moved into
    place on success, so a crash never truncates an existing export."""
    from ebooklib import epub

    source_lang = source_language if source_language in SOURCE_LANGUAGES else "zh"
    lang = "en" if field == "en" else source_lang
    text_field = "zh" if field == "bilingual" else field

    book = epub.EpubBook()
    book.set_identifier(f"baihe-subtitler-{title}")
    book.set_title(title)
    book.set_language(lang)
    if author:
        book.add_author(author)

    added_images = {}  # filename -> EpubImage already added to the book

    def _image_item(fname):
        if fname in added_images:
            return added_images[fname]
        if not images_dir:
            return None
        path = plain_file_in(images_dir, fname)  # line text names it: nothing outside images_dir
        if not path or not os.path.isfile(path):
            return None
        media_type = mimetypes.guess_type(fname)[0] or "image/jpeg"
        with open(path, "rb") as f:
            item = epub.EpubImage(uid=f"img_{len(added_images)}", file_name=f"images/{fname}",
                                   media_type=media_type, content=f.read())
        book.add_item(item)
        added_images[fname] = item
        return item

    reading_language = source_lang if readings and field != "en" else None

    def original(text):
        return _paragraph_html(text, reading_language, chinese_script)

    chapters = []
    for chapter_num, (heading, chunk, part) in enumerate(
            _chapter_groups(lines, text_field, lines_per_chapter), 1):
        title = _chapter_title(heading, part, chapter_num, field)
        html_parts = []
        for ln in chunk:
            text = getattr(ln, text_field, "")
            if text:
                html_parts.extend(_line_html(text, original, _image_item))
            english = ln.en if field == "bilingual" else ""
            if english:
                # A translation usually keeps the [[IMG]] placeholder; the picture is shown once, with the original.
                html_parts.extend(_line_html(english, _english_html,
                                             None if IMG_TOKEN_RE.search(text or "") else _image_item))
        html_paragraphs = "\n".join(html_parts)
        c = epub.EpubHtml(title=title, file_name=f"chap_{chapter_num:03d}.xhtml", lang=lang)
        c.content = f"{_heading_html(heading, title, field, original)}\n{html_paragraphs}"
        book.add_item(c)
        chapters.append(c)

    book.toc = chapters
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + chapters

    tmp_path = f"{out_path}.{os.getpid()}.tmp"
    try:
        epub.write_epub(tmp_path, book)
        os.replace(tmp_path, out_path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    return out_path
