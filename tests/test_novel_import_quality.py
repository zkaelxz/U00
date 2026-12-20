"""
tests/test_novel_import_quality.py -- how well a novel comes in: every saved case in
tests/fixtures/novel_import/ (site pages, TXT and EPUB uploads, chapter OCR) run
through the app's own import and scored by tools/novel_import_quality.py, plus the
shared cleanup rules in novel_text.py. A site change that breaks an adapter, or a
change that lets site junk or a wrong encoding back in, fails the case's own test.
"""
import pytest

from novel import novel_text
from tools import novel_import_quality as quality

# Per case: the lowest acceptable score for each measure, and the most chapters
# missing / duplicated / left-over lines allowed. Raise a floor when a case improves;
# never lower one to get green.
PERFECT = {"scores": dict.fromkeys(quality.SCORE_KEYS, 1.0), "missing": 0, "duplicates": 0,
           "junk_lines": 0, "extra": 0}
# A TXT file's title and blurb before chapter 1 are listed as a block of their own.
WITH_FRONT_MATTER = {**PERFECT, "extra": 1}
FLOORS = {
    "52shuku": PERFECT,
    "epub_ja": PERFECT,
    "epub_zh": PERFECT,
    "generic_en": PERFECT,
    "generic_zh": PERFECT,
    "generic_zh_paged": PERFECT,
    "lightnovel_fun": PERFECT,
    "ocr_zh": PERFECT,
    "piaotian_gbk": PERFECT,
    "syosetu_ruby": PERFECT,
    "txt_big5": WITH_FRONT_MATTER,
    "txt_gbk": WITH_FRONT_MATTER,
    "txt_sjis": WITH_FRONT_MATTER,
    "xbanxia": PERFECT,
}


def test_every_saved_case_has_a_floor():
    assert sorted(FLOORS) == quality.case_names()


@pytest.mark.usefixtures("isolated_db")
@pytest.mark.parametrize("case", sorted(FLOORS))
def test_case_meets_its_floor(case):
    floor = FLOORS[case]
    result = quality.run_case(case)
    low = {k: v for k, v in result["scores"].items() if v < floor["scores"][k]}
    assert not low, f"{case}: {low} (leftover lines: {result['junk_examples']})"
    for key in ("missing", "duplicates", "extra"):
        got = result[key] if isinstance(result[key], int) else len(result[key])
        assert got <= floor[key], f"{case}: {key} {result[key]}"
    assert result["junk_lines"] <= floor["junk_lines"], result["junk_examples"]


# -- the scorer can fail ------------------------------------------------------------

EXPECTED = [{"title": "第一章 甲", "paragraphs": ["一段。", "二段。"]},
            {"title": "第二章 乙", "paragraphs": ["三段。", "四段。"]}]


def _ch(title, *lines):
    return {"title": title, "text": "\n".join((title,) + lines)}


def test_score_counts_missing_duplicate_and_out_of_order_chapters():
    got = quality.score(EXPECTED, [_ch("第二章 乙", "三段。", "四段。"),
                                   _ch("第二章 乙", "三段。", "四段。")])
    assert got["missing"] == ["第一章 甲"] and got["duplicates"] == 1
    got = quality.score(EXPECTED, [_ch("第二章 乙", "三段。", "四段。"),
                                   _ch("第一章 甲", "一段。", "二段。")])
    assert got["scores"]["order"] == 0.5


def test_score_counts_junk_lost_paragraphs_and_wrong_encoding():
    got = quality.score(EXPECTED, [_ch("第一章 甲", "一段。", "记住本站"),
                                   _ch("第二章 乙", "三段。", "å››æ®µã€‚")])
    assert got["junk_lines"] == 2 and got["scores"]["paragraphs"] == 0.5
    assert got["damaged_chars"] > 0 and got["scores"]["encoding"] < 1


def test_score_reads_an_unsplit_book_as_one_chapter():
    got = quality.score(EXPECTED, [_ch("Unsplit text", "第一章 甲", "一段。", "二段。",
                                       "第二章 乙", "三段。", "四段。")])
    assert got["scores"]["completeness"] == 0.5 and got["scores"]["titles"] == 0


# -- the shared cleanup rules --------------------------------------------------------

@pytest.mark.parametrize("line", [
    "天才一秒记住本站地址：www.example-shuge.com",
    "请记住本书首发域名：example.com。书阁手机版阅读网址：m.example.com",
    "上一章 ← 章节目录 → 下一章 加入书签",
    "Previous Chapter | Table of Contents | Next Chapter",
    "|",
    "本章未完，点击下一页继续阅读》》",
    "example-site.com",
])
def test_site_chrome_lines_are_dropped(line):
    assert novel_text.is_site_chrome_line(line)


@pytest.mark.parametrize("line", [
    "他打开手机，搜索信封上那个旧网址 www.example.com 的记录，却什么也没有找到。",
    "“下一章写什么？”他对着空白的稿纸发呆。",
    "\"Next!\" the keeper shouted over the wind.",
    "I visited example.com yesterday and it was fun.",
    "She added it to her bookmark at fanfic.net before bed.",
    "＊　＊　＊",
    "——",
    "Next",
    "Contents:",
    "目录",
])
def test_prose_that_mentions_a_site_or_the_next_chapter_is_kept(line):
    assert not novel_text.is_site_chrome_line(line)


def test_ocr_text_loses_cjk_spaces_and_rejoins_wrapped_lines_across_pages():
    pages = "第 三 章 旧 信\n雨 停 之 后 ， 他\n发 现 了 信 。\n\n她 说 ： “ 等\n我 回 来 。 ”"
    assert novel_text.tidy_ocr_text(pages).split("\n") == [
        "第三章旧信", "雨停之后，他发现了信。", "她说：“等我回来。”"]


def test_ocr_text_drops_page_numbers_and_ends_a_paragraph_at_a_dash():
    assert novel_text.tidy_ocr_text("他 说\n— 12 —\n好 。\n她 转 身 走 了 ——\n雨 停 了 。").split("\n") == [
        "他说好。", "她转身走了——", "雨停了。"]


def test_ocr_text_keeps_latin_word_spaces():
    assert novel_text.tidy_ocr_text("The ferry left\nthe harbour late.") == \
        "The ferry left the harbour late."


def test_chapter_starts_skips_a_contents_page_and_needs_two_chapters():
    book = "目录\n第一章 甲\n第二章 乙\n\n第一章 甲\n一段。\n第二章 乙\n二段。\n"
    starts = novel_text.chapter_starts(book)
    assert [t for _o, t in starts] == ["第一章 甲", "第二章 乙"]
    assert book[starts[0][0]:].startswith("第一章 甲\n一段。")
    assert novel_text.chapter_starts("第一章 甲\n一段。\n") == []


def test_chapter_starts_keeps_a_volume_heading_with_its_first_chapter():
    book = "第一卷 风起\n第一章 开始\n一段。\n第二章 空\n第三章 后来\n二段。\n"
    starts = novel_text.chapter_starts(book)
    assert [t for _o, t in starts] == ["第一章 开始", "第三章 后来"]
    assert book[starts[0][0]:].startswith("第一卷 风起\n第一章")
    assert book[starts[1][0]:].startswith("第二章 空\n第三章")
    # A bare 卷N is only a volume heading, and still opens the chapter under it.
    book = "第一章 开始\n一段。\n卷二\n第二章 后来\n二段。\n"
    starts = novel_text.chapter_starts(book)
    assert [t for _o, t in starts] == ["第一章 开始", "第二章 后来"]
    assert book[starts[1][0]:].startswith("卷二\n第二章")


HEADING_SHAPES = [
    "正文 第一章 重生", "正文第一章 重生", "【第一章】重生", "【番外】", "☆第3章 夜行", "★第十章",
    "最終話", "最终话", "最终章", "最終章 別れ", "番外一 夏天", "番外1", "番外篇2 夏天",
    "閑話 休日", "间章", "間章", "後日談", "后日谈", "卷一 第一章",
    "Episode 3", "Episode 3: The Bridge", "EP.1", "Ep 12 - Rain", "Ch. 5", "Ch.5: Home",
    "[Chapter 2]", "후기", "후기: 감사합니다", "【후기】", "작가의 말",
]


@pytest.mark.parametrize("text", HEADING_SHAPES)
def test_common_heading_shapes_are_headings(text):
    assert novel_text.is_heading_text(text)


# Ordinary sentences that open with the same words as a heading marker.
_SENTENCE_OPENERS = ["第一部电影", "番外的故事", "番外篇的故事", "正文开始", "最终话题", "闲话少说",
                     "閑話休題", "卷起袖子", "卷一卷", "后日谈起", "최종화를", "후기를", "작가의 말을",
                     "Episode 3 was boring", "Episode three was", "EP.1 was the pilot",
                     "Ch. 5 was the best part", "Ep is short for", "Chapter and verse",
                     "最終章まで", "후기 좋았어요", "작가의 말 듣고 왔어요"]
# Half end without a sentence mark (a line cut by a hard wrap), so the marker's own boundary
# rule is what keeps them out, not the end-of-sentence check.
_SENTENCE_TAILS = ["，他说完就走了。", "，我们走吧。", "真的很好看。", "は面白かった！", ", and it was fine.",
                   "，他说完就走了", "真的很好看", "だった", "남겨 주세요", " and then"]
ORDINARY_SENTENCES = [head + tail for head in _SENTENCE_OPENERS for tail in _SENTENCE_TAILS]


def test_ordinary_sentences_that_start_like_a_heading_are_not_headings():
    assert len(ORDINARY_SENTENCES) == 220
    assert [s for s in ORDINARY_SENTENCES if novel_text.is_heading_text(s)] == []


def test_a_bare_juan_number_is_a_volume_heading_not_a_chapter():
    assert novel_text.is_volume_heading_text("卷三") and novel_text.is_volume_heading_text("卷一 风起")
    assert not novel_text.is_heading_text("卷三")
    assert not novel_text.is_volume_heading_text("卷起袖子干活")


def test_chapter_starts_finds_every_chapter_of_a_txt_with_mixed_heading_shapes():
    book = "".join(f"{title}\n这一章的正文。\n他们说了很多话。\n\n" for title in HEADING_SHAPES)
    assert [t for _o, t in novel_text.chapter_starts(book)] == HEADING_SHAPES


def test_best_decoding_keeps_gbk_full_of_decoration_symbols():
    data = ("★☆★第一章★☆★\n①他说②她说③※※■■□□\n" * 3 + "他。").encode("gbk")
    assert novel_text.best_decoding(data, ("gb18030", "big5"))[1] == "gb18030"


def test_epub_text_drops_ruby_readings_even_when_their_end_tag_is_left_out():
    from services.novel_attach_service import _html_to_text
    raw = "<p>他<ruby>漢<rt>かん</ruby>字。后面的正文。</p><p>第二段。</p>".encode()
    assert _html_to_text(raw) == "他漢字。后面的正文。\n第二段。"


def test_epub_contents_page_is_dropped_but_a_page_with_some_links_is_kept():
    from services.novel_attach_service import _html_to_text
    toc = "".join(f'<p><a href="c{i}.xhtml">第{i}章</a></p>' for i in range(1, 4))
    assert _html_to_text(f"<h1>目录</h1>{toc}".encode()) == ""
    notes = ('<h2><a href="c1.xhtml">后记</a></h2><p><a href="a">注一</a> 作者的话写在这里，'
             '比链接长。</p><p><a href="b">注二</a></p>')
    assert "作者的话" in _html_to_text(notes.encode())


def test_best_decoding_reads_big5_that_gb18030_also_decodes():
    data = "「今天要去山裡嗎？」隔壁的王嬸探出頭來問。".encode("big5")
    assert novel_text.best_decoding(data, ("gb18030", "big5")) == \
        ("「今天要去山裡嗎？」隔壁的王嬸探出頭來問。", "big5")
    gbk = "隔壁的王婶探出头来问。".encode("gbk")
    assert novel_text.best_decoding(gbk, ("gb18030", "big5"))[1] == "gb18030"


_PROSE = ["她推开门，屋里很安静。", "窗外下着雨，他没有回头。", "桌上放着一封旧信。"] * 3


def test_reader_notices_at_the_edges_of_a_long_text_are_dropped():
    text = "\n".join(["“关闭小说连续阅读模式，阅读体验更佳”", "第四十一章 逛超市", *_PROSE,
                      "内容未完，请继续阅读下一页"])
    out = novel_text.drop_edge_notices(text).split("\n")
    assert out == ["第四十一章 逛超市", *_PROSE]


@pytest.mark.parametrize("notice", ["続きは次のページで", "다음 페이지에서 계속", "Continue reading on the next page."])
def test_japanese_korean_and_english_edge_notices_are_dropped(notice):
    assert notice not in novel_text.drop_edge_notices("\n".join([*_PROSE, notice]))


def test_notice_words_in_the_middle_or_in_a_short_text_are_kept():
    middle = [*_PROSE[:4], "他说：“请继续阅读下一页吧。”", *_PROSE[:4], *_PROSE[:4]]
    assert novel_text.drop_edge_notices("\n".join(middle)) == "\n".join(middle)
    short = "内容未完，请继续阅读下一页\n他说好。"
    assert novel_text.drop_edge_notices(short) == short


def test_a_long_edge_line_that_mentions_the_words_is_kept():
    line = "他想了很久，最后还是决定关闭手机里那个小说的连续阅读模式，因为那个提示总是打断他读下去的心情，后来他又换了一本书，再也没有打开过那个应用，也没有再想起它。"
    assert novel_text.drop_edge_notices("\n".join([line, *_PROSE])).split("\n")[0] == line


def test_prose_about_a_mode_or_dialogue_at_the_edges_is_kept():
    for line in ["他关闭了省电模式。", "“请继续阅读吧。”她笑着说。"]:
        text = "\n".join([line, *_PROSE])
        assert novel_text.drop_edge_notices(text).split("\n")[0] == line


def test_only_the_first_and_last_three_lines_are_checked_and_traditional_is_matched():
    notice = "內容未完，請繼續閱讀下一頁"
    deep = "\n".join([*_PROSE[:5], notice, *_PROSE[:4]])
    assert novel_text.drop_edge_notices(deep) == deep
    assert notice not in novel_text.drop_edge_notices("\n".join([*_PROSE, notice]))


def test_page_notices_leave_a_short_selection_alone():
    short = "上一章 目录 下一章\n他说好。"
    assert novel_text.drop_page_notices(short) == short


_CHAPTER = ["她推開門，屋裏很安靜。", "窗外下著雨，他沒有回頭。", "桌上放著一封舊信。"] * 4


def test_a_comment_and_recommendation_block_under_the_chapter_is_cut_off():
    tail = ["提交錯誤", "下一章：第二章", "每日推薦", "更多>>", "每次打開一本書，都是為自己開一扇小窗。",
            "【20260101】今日書單｜六本完結好書", "2026-01-01 12:00", "閱讀全文"]
    out = novel_text.drop_page_tail("\n".join([*_CHAPTER, *tail]))
    assert out == "\n".join(_CHAPTER)


def test_a_dated_recommendation_list_alone_is_cut_off_too():
    tail = ["【20260101】今日書單｜六本完結好書", "2026-01-01 12:00", "閱讀全文"]
    assert novel_text.drop_page_tail("\n".join([*_CHAPTER, *tail])) == "\n".join(_CHAPTER)


def test_a_tail_marker_in_the_first_half_is_prose_and_stays():
    text = "\n".join(["更多>>", *_CHAPTER])
    assert novel_text.drop_page_tail(text) == text


def test_a_single_dated_line_late_in_a_chapter_is_prose_and_stays():
    text = "\n".join([*_CHAPTER, "【20240102】今天又下雨了。", *_CHAPTER[:3]])
    assert novel_text.drop_page_tail(text) == text


def test_a_notice_just_above_the_tail_is_dropped_with_it():
    text = "\n".join([*_CHAPTER, "内容未完，请继续阅读下一页", "提交錯誤", "每日推薦"])
    assert novel_text.drop_page_notices(text) == "\n".join(_CHAPTER)


# --- EPUB metadata files that declare entities ------------------------------

def _epub_with(container_extra="", opf_extra="", ncx_extra=""):
    """A two-chapter EPUB whose spine lists b.xhtml before a.xhtml, with an NCX table of contents."""
    import io
    import zipfile
    dtd = '<!DOCTYPE x [<!ENTITY e "boom">]>'
    parts = {
        "META-INF/container.xml": (
            '<?xml version="1.0"?>' + (dtd if container_extra else "") +
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            '<rootfile full-path="OEBPS/c.opf"/></rootfiles></container>'),
        "OEBPS/c.opf": (
            '<?xml version="1.0"?>' + (dtd if opf_extra else "") +
            '<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>Real Title</dc:title><dc:creator>Real Author</dc:creator></metadata>'
            '<manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="n" href="t.ncx" media-type="application/x-dtbncx+xml"/></manifest>'
            '<spine toc="n"><itemref idref="b"/><itemref idref="a"/></spine></package>'),
        "OEBPS/t.ncx": (
            '<?xml version="1.0"?>' + (dtd if ncx_extra else "") +
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
            '<navPoint><navLabel><text>Second</text></navLabel><content src="b.xhtml"/></navPoint>'
            '<navPoint><navLabel><text>First</text></navLabel><content src="a.xhtml"/></navPoint>'
            '</navMap></ncx>'),
        "OEBPS/a.xhtml": "<html><body><p>Alpha text</p></body></html>",
        "OEBPS/b.xhtml": "<html><body><p>Beta text</p></body></html>",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in parts.items():
            zf.writestr(name, body)
    buf.seek(0)
    return buf


def _read(buf):
    from services import novel_attach_service as svc
    book = svc.read_epub(buf)
    return [(t, x) for t, x in book["chapters"]], book["meta"]


def test_a_clean_epub_follows_its_spine_and_names_its_chapters():
    chapters, meta = _read(_epub_with())
    assert [x for _t, x in chapters] == ["Beta text", "Alpha text"]
    assert [t for t, _x in chapters] == ["Second", "First"]
    assert meta["title"] == "Real Title"


def test_entities_in_the_container_file_fall_back_to_file_name_order_and_no_titles():
    chapters, meta = _read(_epub_with(container_extra="x"))
    assert [x for _t, x in chapters] == ["Alpha text", "Beta text"]
    assert meta["title"] == "" and all(t != "First" for t, _x in chapters)


def test_entities_in_the_package_file_fall_back_to_file_name_order_and_no_metadata():
    chapters, meta = _read(_epub_with(opf_extra="x"))
    assert [x for _t, x in chapters] == ["Alpha text", "Beta text"]
    assert meta["title"] == "" and meta["author"] == ""


def test_entities_in_the_contents_file_keep_the_spine_but_lose_the_titles():
    chapters, meta = _read(_epub_with(ncx_extra="x"))
    assert [x for _t, x in chapters] == ["Beta text", "Alpha text"]
    assert "Second" not in [t for t, _x in chapters]
    assert meta["title"] == "Real Title"
