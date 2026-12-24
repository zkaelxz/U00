"""
tests/test_subtitle_parse.py -- the SRT/VTT/ASS/LRC parsers, encoding
detection, validation, bilingual split, time-overlap matching, sidecar naming,
language-from-characters and LRC export. Pure functions: no database.
"""

import pytest

import subtitle_ass
import subtitle_formats
import subtitle_parse as sp
import subtitle_sidecar as sc
from core import Line


def _texts(parsed):
    return [(c.start, c.end, c.text) for c in parsed.cues]


class TestSrt:
    def test_bom_crlf_tags_and_multiline(self):
        data = ("﻿1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>Hello</i>\r\n{\\an8}world\r\n\r\n"
                "2\r\n00:00:03,000 --> 00:00:04,000\r\nBye\r\n").encode("utf-8")
        parsed = sp.parse_subtitle(data, "a.srt")
        assert parsed.format == "srt" and parsed.encoding == "utf-8-sig"
        assert _texts(parsed) == [(1.0, 2.5, "Hello\nworld"), (3.0, 4.0, "Bye")]
        assert parsed.problems == []

    def test_dot_milliseconds_and_missing_index_are_accepted(self):
        parsed = sp.parse_subtitle(b"00:00:01.5 --> 00:00:02.25\nx\n", "a.srt")
        assert _texts(parsed) == [(1.5, 2.25, "x")]

    def test_unreadable_time_range_is_an_error_with_its_line(self):
        with pytest.raises(sp.SubtitleParseError, match="Line 2"):
            sp.parse_subtitle(b"1\n00:00:01,000 --> oops\nx\n", "a.srt")

    def test_cues_without_blank_lines_between_them_stay_apart(self):
        data = (b"1\n00:00:01,000 --> 00:00:02,000\nHello\nthere\n"
                b"2\n00:00:03,000 --> 00:00:04,000\nAgain\n"
                b"00:00:05,000 --> 00:00:06,000\nBye\n")
        parsed = sp.parse_subtitle(data, "a.srt")
        assert _texts(parsed) == [(1.0, 2.0, "Hello\nthere"), (3.0, 4.0, "Again"), (5.0, 6.0, "Bye")]


class TestVtt:
    def test_cue_settings_notes_style_identifier_and_entities(self):
        data = (b"WEBVTT - title\n\nNOTE a comment\nover two lines\n\nSTYLE\n::cue { color: red }\n\n"
                b"intro\n00:01.000 --> 00:02.000 align:start position:10%\n<v Bob>Hi &amp; bye</v>\nline2\n\n"
                b"00:00:03.000 --> 00:00:04.000\nX\n")
        parsed = sp.parse_subtitle(data)
        assert parsed.format == "vtt"
        assert _texts(parsed) == [(1.0, 2.0, "Hi & bye\nline2"), (3.0, 4.0, "X")]

    def test_blank_lines_before_the_header_are_skipped(self):
        parsed = sp.parse_subtitle(b"\r\n\nWEBVTT\n\n00:01.000 --> 00:02.000\nHi\n", "a.vtt")
        assert parsed.format == "vtt" and _texts(parsed) == [(1.0, 2.0, "Hi")]

    def test_requires_the_header(self):
        with pytest.raises(sp.SubtitleParseError, match="WEBVTT"):
            sp.parse_vtt("00:01.000 --> 00:02.000\nx\n")


class TestAss:
    ASS = ("[Script Info]\nTitle: t\n\n[Events]\n"
           "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
           "Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\i1}Hello, {\\b1}world\\Nline2\n"
           "Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}\n"
           "Comment: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,not shown\n"
           "Dialogue: 0,0:00:07.00,0:00:08.00,Default,,0,0,0,,soft\\nbreak\\hhere\n")

    def test_tags_stripped_breaks_and_drawings_and_comments_ignored(self):
        parsed = sp.parse_subtitle(self.ASS.encode("utf-8"))
        assert parsed.format == "ass"
        assert _texts(parsed) == [(1.0, 2.5, "Hello, world\nline2"), (7.0, 8.0, "soft break here")]

    def test_escaped_braces_are_text_as_libass_draws_them(self):
        ass = ("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
               "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\i1}a \\{curly\\} \\{\\an8\\}b\n")
        assert _texts(sp.parse_subtitle(ass.encode())) == [(1.0, 2.0, "a {curly} {\\an8}b")]

    def test_braces_survive_a_round_trip_through_the_export(self):
        lines = [Line(idx=0, start=1.0, end=2.0, zh="", en="{\\an8}top {aside} \\{x}")]
        cues = sp.parse_ass(subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"]))
        assert cues[0].text == "{\\an8}top {aside} \\{x}"

    def test_ssa_without_a_format_line_uses_the_default_layout(self):
        ssa = "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,hi, there\n"
        assert _texts(sp.parse_subtitle(ssa.encode(), "a.ssa")) == [(1.0, 2.0, "hi, there")]

    def test_format_line_without_text_column_is_refused(self):
        bad = "[Events]\nFormat: Start, End, Style\nDialogue: 0:00:01.00,0:00:02.00,x\n"
        with pytest.raises(sp.SubtitleParseError, match="Start, End and Text"):
            sp.parse_subtitle(bad.encode())


class TestLrc:
    def test_multiple_stamps_offset_word_stamps_and_ends(self):
        data = ("[ti:Song]\n[offset:+500]\n[00:01.00][00:10.00]a <00:01.50>b\n[00:03.00]\n"
                "[00:05.00]c\n").encode("utf-8")
        parsed = sp.parse_subtitle(data)
        assert parsed.format == "lrc"
        # +500 ms offset shows the line half a second earlier; an empty stamp ends the previous line;
        # the last line gets the default length.
        assert _texts(parsed) == [(0.5, 2.5, "a b"), (4.5, 9.5, "c"), (9.5, 9.5 + sp.LRC_LAST_LINE_SECONDS, "a b")]

    def test_two_languages_on_one_stamp_become_one_two_line_cue(self):
        parsed = sp.parse_subtitle(b"[00:01.00]hello\n[00:01.00]bonjour\n[00:03.00]\n")
        assert _texts(parsed) == [(1.0, 3.0, "hello\nbonjour")]

    def test_colon_fraction_and_long_minutes(self):
        assert _texts(sp.parse_subtitle(b"[75:02:50]x\n")) == [(4502.5, 4506.5, "x")]


class TestEncodings:
    def test_utf16_with_and_without_bom(self):
        text = "WEBVTT\n\n00:01.000 --> 00:02.000\n你好\n"
        assert sp.parse_subtitle(text.encode("utf-16")).encoding == "utf-16"
        plain = "1\n00:00:01,000 --> 00:00:02,000\nabc\n"
        parsed = sp.parse_subtitle(plain.encode("utf-16-le"))
        assert parsed.encoding == "utf-16-le" and parsed.cues[0].text == "abc"

    @pytest.mark.parametrize("language,codec,sample", [
        ("ja", "cp932", "こんにちは世界"), ("zh", "gb18030", "你好,世界"), ("ko", "cp949", "안녕하세요")])
    def test_legacy_cjk_is_read_with_the_titles_language_and_reported_as_a_guess(self, language, codec, sample):
        parsed = sp.parse_subtitle(f"[00:01.00]{sample}\n".encode(codec), language=language)
        assert parsed.encoding == codec and parsed.encoding_guessed
        assert parsed.cues[0].text == sample
        assert any(p.code == "encoding_guess" for p in parsed.problems)

    def test_forced_encoding_and_unknown_encoding(self):
        data = "[00:01.00]你好\n".encode("gb18030")
        assert sp.parse_subtitle(data, encoding="gb18030").cues[0].text == "你好"
        with pytest.raises(sp.SubtitleParseError, match="Unsupported"):
            sp.parse_subtitle(data, encoding="nope")
        with pytest.raises(sp.SubtitleParseError, match="not valid"):
            sp.parse_subtitle(data, encoding="utf-8")

    @pytest.mark.parametrize("name", ["ascii", "rot13", "hex", "base64", "idna", "punycode",
                                      "unicode_escape", "latin-1"])
    def test_encoding_outside_the_ui_allowlist_is_refused(self, name):
        with pytest.raises(sp.SubtitleParseError, match="Unsupported"):
            sp.parse_subtitle(b"[00:01.00]hi\n", encoding=name)

    def test_allowed_encoding_aliases_are_normalised(self):
        parsed = sp.parse_subtitle("[00:01.00]你好\n".encode("utf-8"), encoding="UTF8")
        assert parsed.encoding == "utf-8" and parsed.cues[0].text == "你好"


class TestValidation:
    def test_overlap_order_zero_empty_and_absurd_are_reported_not_repaired(self):
        data = ("1\n00:00:05,000 --> 00:00:06,000\nlate\n\n"
                "2\n00:00:01,000 --> 00:00:03,000\nearly\n\n"
                "3\n00:00:02,000 --> 00:00:04,000\noverlaps\n\n"
                "4\n00:00:10,000 --> 00:00:10,000\nzero\n\n"
                "5\n00:00:11,000 --> 00:00:12,000\n\n\n"
                "6\n00:00:20,000 --> 00:40:00,000\nlong\n").encode()
        parsed = sp.parse_subtitle(data, "a.srt")
        codes = {p.code: p for p in parsed.problems}
        assert set(codes) == {"out_of_order", "overlap", "zero_length", "empty_text", "absurd_duration"}
        assert all(p.severity == "warning" for p in codes.values()) and not parsed.blocking
        assert "first at cue 2" in codes["out_of_order"].message
        # sorted by start, the empty cue dropped, times untouched
        assert [c.text for c in parsed.cues] == ["early", "overlaps", "late", "zero", "long"]
        assert parsed.cues[0].end == 3.0

    def test_negative_length_and_overlong_text_block_the_import(self):
        parsed = sp.parse_subtitle(b"1\n00:00:05,000 --> 00:00:04,000\nx\n", "a.srt")
        assert parsed.blocking and parsed.problems[0].code == "negative_length"
        long_text = "x" * (sp.MAX_CUE_TEXT_CHARS + 1)
        parsed = sp.parse_subtitle(f"1\n00:00:01,000 --> 00:00:02,000\n{long_text}\n".encode(), "a.srt")
        assert parsed.blocking and parsed.problems[0].code == "text_too_long"

    def test_limits_and_unusable_files(self):
        with pytest.raises(sp.SubtitleParseError, match="too large"):
            sp.parse_subtitle(b"x" * (sp.MAX_FILE_BYTES + 1))
        with pytest.raises(sp.SubtitleParseError, match="empty"):
            sp.parse_subtitle(b"  \n")
        with pytest.raises(sp.SubtitleParseError, match="look like"):
            sp.parse_subtitle(b"just words\n")
        rows = "".join("1\n00:00:00,000 --> 00:00:01,000\nx\n\n" for _ in range(sp.MAX_CUES + 1))
        with pytest.raises(sp.SubtitleParseError, match="cues"):
            sp.parse_subtitle(rows.encode(), "a.srt")

    def test_format_is_read_from_content_before_extension(self):
        assert sp.parse_subtitle(b"WEBVTT\n\n00:01.000 --> 00:02.000\nx\n", "misnamed.srt").format == "vtt"


class TestBilingualAndMatching:
    def _cues(self):
        return sp.parse_subtitle(
            b"1\n00:00:01,000 --> 00:00:02,000\n\xe4\xbd\xa0\xe5\xa5\xbd\nHello\n\n"
            b"2\n00:00:03,000 --> 00:00:04,000\nsolo\n\n", "a.srt").cues

    def test_split_order_and_unsplit_cues(self):
        source, translation, unsplit = sp.split_bilingual(self._cues())
        assert [c.text for c in source] == ["你好", "solo"]
        assert [c.text for c in translation] == ["Hello", ""] and unsplit == 1
        source, translation, _ = sp.split_bilingual(self._cues(), translation_first=True)
        assert source[0].text == "Hello" and translation[0].text == "你好"

    def test_looks_bilingual_needs_most_cues_to_have_two_lines(self):
        two = [sp.Cue(0, 1, "a\nb"), sp.Cue(1, 2, "c\nd")]
        assert sp.looks_bilingual(two) and not sp.looks_bilingual(self._cues())

    def test_match_by_time_overlap_over_half_not_by_position(self):
        lines = [Line(idx=0, start=0, end=4, zh="a"), Line(idx=1, start=4, end=8, zh="b"),
                 Line(idx=2, start=8, end=12, zh="c")]
        cues = [sp.Cue(0.5, 1.5, "in a"), sp.Cue(2.0, 3.5, "also a"),
                sp.Cue(2.0, 6.0, "half and half"),       # exactly 50% in each line: matches neither
                sp.Cue(8.5, 11.5, "in c"), sp.Cue(20, 21, "after everything"),
                sp.Cue(5.0, 5.0, "zero length inside b")]
        matched = sp.match_cues_to_lines(cues, lines)
        assert {k: [c.text for c in v] for k, v in matched.items()} == {
            0: ["in a", "also a"], 1: ["zero length inside b"], 2: ["in c"]}


class TestDetectLanguage:
    @pytest.mark.parametrize("text,expected", [
        ("你好世界", "zh"), ("こんにちは、世界の皆さん", "ja"), ("안녕하세요", "ko"),
        ("hello there friends", "latin"), ("12 !!", None), ("日本語のテキスト and some english", "ja")])
    def test_language_from_characters(self, text, expected):
        assert sc.detect_language(text) == expected


class TestLrcExport:
    def _lines(self):
        return [Line(idx=0, start=1.0, end=2.0, zh="一", en="one\ntwo"),
                Line(idx=1, start=2.0, end=3.0, zh="二", en="three"),
                Line(idx=2, start=61.5, end=62.0, zh="三", en="")]

    def test_stamps_and_gap_markers(self):
        out = subtitle_formats.lines_to_lrc(self._lines(), "en")
        # contiguous cues need no end stamp; a gap or the last cue gets an empty one; empty text is skipped
        assert out == "[00:01.00]one two\n[00:02.00]three\n[00:03.00]\n"

    def test_bilingual_is_two_lines_under_one_stamp(self):
        out = subtitle_formats.lines_to_lrc(self._lines()[:1], "bilingual")
        assert out == "[00:01.00]one two\n[00:01.00]一\n[00:02.00]\n"

    def test_round_trip_through_the_parser(self):
        lines = [Line(idx=0, start=1.0, end=2.5, zh="", en="alpha"), Line(idx=1, start=4.0, end=5.0, zh="", en="beta")]
        parsed = sp.parse_subtitle(subtitle_formats.lines_to_lrc(lines, "en").encode())
        assert _texts(parsed) == [(1.0, 2.5, "alpha"), (4.0, 5.0, "beta")]

    def test_a_minute_boundary_carries(self):
        assert subtitle_formats._lrc_ts(59.999) == "[01:00.00]"

    def test_a_line_before_an_untranslated_one_ends_on_time(self):
        lines = [Line(idx=0, start=1.0, end=2.0, zh="一", en="one"),
                 Line(idx=1, start=2.0, end=4.0, zh="二", en=""),
                 Line(idx=2, start=4.0, end=5.0, zh="三", en="three")]
        out = subtitle_formats.lines_to_lrc(lines, "en")
        assert out == "[00:01.00]one\n[00:02.00]\n[00:04.00]three\n[00:05.00]\n"
        assert _texts(sp.parse_subtitle(out.encode())) == [(1.0, 2.0, "one"), (4.0, 5.0, "three")]


class _CountingPattern:
    """Stands in for a compiled regex and records every input it is handed, so a
    hostile-input test can bound the work done instead of timing it (a wall-clock
    limit is flaky on a loaded CI runner)."""

    def __init__(self, real):
        self._real = real
        self.inputs = []

    def __getattr__(self, name):
        method = getattr(self._real, name)

        def call(*args, **kwargs):
            # sub() takes the replacement first, so the subject is the longest string argument.
            self.inputs.append(max(len(a) for a in args if isinstance(a, str)))
            return method(*args, **kwargs)
        return call

    @property
    def longest(self):
        return max(self.inputs, default=0)


class TestHostileInput:
    """A 2 MB upload must be refused or parsed with bounded work; `re` holds the
    GIL, so an unbounded parse would stall every other request. Each pattern is
    written so one attempt cannot rescan a row, which makes "one call per row,
    never on more than one row" the whole cost."""
    ROWS = 250

    def _spy(self, monkeypatch, name):
        spy = _CountingPattern(getattr(sp, name))
        monkeypatch.setattr(sp, name, spy)
        return spy

    def test_sniffing_a_file_of_blank_lines_only_reads_the_head(self, monkeypatch):
        sniffed = self._spy(monkeypatch, "_SRT_LINE")
        split = []
        real_lines = sp._lines_of
        monkeypatch.setattr(sp, "_lines_of", lambda text: (split.append(1), real_lines(text))[1])
        data = (" \n" * (sp.MAX_FILE_BYTES // 2 - 1)).encode() + b"x"
        with pytest.raises(sp.SubtitleParseError):
            sp.parse_subtitle(data, "a.txt")
        assert sniffed.inputs and sniffed.longest <= sp.SNIFF_CHARS
        assert not split

    def test_sniffing_only_reads_the_head(self):
        late = b"x\n" * sp.SNIFF_CHARS + b"00:00:01,000 --> 00:00:02,000\nhi\n"
        with pytest.raises(sp.SubtitleParseError, match="doesn't look like"):
            sp.parse_subtitle(late, "a.txt")

    @pytest.mark.parametrize("body", ["<" * 7000, "{\\" * 3500, "<i " * 2300], ids=["angles", "braces", "open-tags"])
    def test_srt_and_vtt_tag_stripping_is_linear_on_one_row(self, body, monkeypatch):
        srt_tags, vtt_tags = self._spy(monkeypatch, "_SRT_TAGS"), self._spy(monkeypatch, "_VTT_TAGS")
        rows = "".join(f"{k}\n00:00:01,000 --> 00:00:02,000\n{body}\n\n" for k in range(self.ROWS))
        sp.parse_subtitle(rows.encode(), "a.srt")
        vtt = "WEBVTT\n\n" + "".join(f"00:01.000 --> 00:02.000\n{body}\n\n" for _ in range(self.ROWS))
        sp.parse_subtitle(vtt.encode())
        for spy in (srt_tags, vtt_tags):
            assert len(spy.inputs) == self.ROWS
            assert spy.longest == len(body)

    @pytest.mark.parametrize("body", ["{" * 7000, "{\\" * 3500], ids=["braces", "backslash-braces"])
    def test_ass_override_stripping_is_linear_on_one_row(self, body, monkeypatch):
        overrides = self._spy(monkeypatch, "_ASS_OVERRIDE")
        head = ("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
        rows = "".join(f"Dialogue: 0,0:00:01.00,0:00:02.00,D,,0,0,0,,{body}\n" for _ in range(self.ROWS))
        sp.parse_subtitle((head + rows).encode(), "a.ass")
        # One findall (drawing check) and one sub (strip) per row.
        assert len(overrides.inputs) == 2 * self.ROWS
        assert overrides.longest == len(body)

    def test_a_two_megabyte_single_row_is_refused_before_any_tag_stripping(self, monkeypatch):
        tags = self._spy(monkeypatch, "_SRT_TAGS")
        row = "<" * (sp.MAX_FILE_BYTES - 100)
        with pytest.raises(sp.SubtitleParseError):
            sp.parse_subtitle(f"1\n00:00:01,000 --> 00:00:02,000\n{row}\n".encode(), "a.srt")
        assert tags.inputs == []

    def test_a_row_past_the_limit_names_its_line(self):
        data = b"1\n00:00:01,000 --> 00:00:02,000\n" + b"a" * (sp.MAX_PHYSICAL_LINE_CHARS + 1) + b"\n"
        with pytest.raises(sp.SubtitleParseError, match="Line 3"):
            sp.parse_subtitle(data, "a.srt")

    def test_lrc_repeated_stamps_over_long_words_is_refused_without_joining(self, monkeypatch):
        stamp = self._spy(monkeypatch, "_LRC_STAMP")
        stamps = "[00:01.00]" * 700
        row = stamps + "w" * (sp.MAX_PHYSICAL_LINE_CHARS - len(stamps) - 10)
        with pytest.raises(sp.SubtitleParseError, match="one time stamp"):
            sp.parse_subtitle(f"{row}\n{row}\n".encode(), "a.lrc")
        # Two rows of 700 stamps, each scanned once plus the probe that ends it.
        assert len(stamp.inputs) <= 2 * (700 + 2)

    def test_lrc_many_short_rows_at_one_stamp_is_refused_before_joining(self):
        data = ("".join(f"[00:01.00]{'w' * 900}\n" for _ in range(5))).encode()
        with pytest.raises(sp.SubtitleParseError, match="one time stamp"):
            sp.parse_subtitle(data, "a.lrc")

    def test_lrc_stamp_count_is_capped_while_parsing(self, monkeypatch):
        stamp = self._spy(monkeypatch, "_LRC_STAMP")
        seen = []
        real = sp._check_cue_count
        monkeypatch.setattr(sp, "_check_cue_count", lambda count: (seen.append(count), real(count))[1])
        row = "[00:01.00]" * 700 + "x\n"
        with pytest.raises(sp.SubtitleParseError):
            sp.parse_subtitle((row * 40).encode(), "a.lrc")
        first_over = (sp.MAX_CUES // 700 + 1) * 700
        assert max(seen) == first_over
        # Parsing stopped at that row; the other rows were never scanned.
        assert len(stamp.inputs) <= (first_over // 700) * (700 + 2)

    def test_srt_cue_count_is_capped_while_parsing(self, monkeypatch):
        # Counted rather than timed: a wall-clock limit failed at 1.04 s on a loaded
        # CI runner. A parser that built every cue first would see the full count.
        data = ("1\n00:00:01,000 --> 00:00:02,000\nx\n\n" * (sp.MAX_CUES + 5)).encode()
        seen = []
        real = sp._check_cue_count
        monkeypatch.setattr(sp, "_check_cue_count", lambda count: (seen.append(count), real(count))[1])
        with pytest.raises(sp.SubtitleParseError):
            sp.parse_subtitle(data, "a.srt")
        assert max(seen) == sp.MAX_CUES + 1

    def test_numeric_entity_with_thousands_of_digits_is_not_a_server_error(self):
        data = ("1\n00:00:01,000 --> 00:00:02,000\n&#" + "9" * 5000 + "\n").encode()
        assert sp.parse_subtitle(data, "a.srt").cues[0].text.startswith("&#99")


class TestAbsurdTimes:
    def test_ass_hours_with_thousands_of_digits_is_a_parse_error(self):
        data = ("[Events]\nFormat: Start, End, Text\n"
                f"Dialogue: {'9' * 5000}:00:01.00,0:00:02.00,hi\n").encode()
        with pytest.raises(sp.SubtitleParseError):
            sp.parse_subtitle(data, "a.ass")

    def test_srt_and_ass_times_past_the_limit_are_refused(self):
        with pytest.raises(sp.SubtitleParseError, match="hours"):
            sp.parse_subtitle(b"1\n999:00:00,000 --> 999:00:01,000\nx\n", "a.srt")
        data = b"[Events]\nFormat: Start, End, Text\nDialogue: 500:00:01.00,500:00:02.00,hi\n"
        with pytest.raises(sp.SubtitleParseError, match="hours"):
            sp.parse_subtitle(data, "a.ass")

    @pytest.mark.parametrize("digits", ["9" * 5000, "9" * 40, "999999999", "-999999999"])
    def test_lrc_offset_out_of_range_is_a_parse_error(self, digits):
        with pytest.raises(sp.SubtitleParseError, match="offset"):
            sp.parse_subtitle(f"[offset:{digits}]\n[00:01.00]hi\n".encode(), "a.lrc")

    def test_ordinary_offset_still_applies(self):
        parsed = sp.parse_subtitle(b"[offset:500]\n[00:02.00]hi\n", "a.lrc")
        assert parsed.cues[0].start == 1.5


class _CountedLine:
    """Counts reads of start/end, so a scaling test measures work done instead of
    wall-clock time, which a loaded CI runner can stretch past any fixed bound."""

    def __init__(self, start, end, reads):
        self._start, self._end, self._reads = start, end, reads

    @property
    def start(self):
        self._reads[0] += 1
        return self._start

    @property
    def end(self):
        self._reads[0] += 1
        return self._end


class TestMatchingScales:
    N = 20000
    # A scan of every line per cue would read about N * N * 2 times (8e8). The
    # windowed search reads at most two attributes of MATCH_WINDOW lines per cue.
    MAX_READS = (2 * sp.MATCH_WINDOW + 20) * N

    def _lines(self, n, reads, first=None):
        spans = [(float(i), float(i) + 1.0) for i in range(n)]
        if first:
            spans[0] = first
        return [_CountedLine(a, b, reads) for a, b in spans]

    def test_many_cues_over_many_lines_is_fast(self):
        reads = [0]
        lines = self._lines(self.N, reads)
        cues = [sp.Cue(i + 0.1, i + 0.9, "x", i + 1) for i in range(self.N)]
        matched = sp.match_cues_to_lines(cues, lines)
        assert reads[0] < self.MAX_READS
        assert len(matched) == self.N and matched[1234][0].number == 1235

    def test_zero_length_cues_over_many_lines_are_bounded(self):
        reads = [0]
        lines = self._lines(self.N, reads)
        cues = [sp.Cue(i + 0.5, i + 0.5, "x", i + 1) for i in range(self.N)]
        matched = sp.match_cues_to_lines(cues, lines)
        assert reads[0] < self.MAX_READS
        assert len(matched) == self.N

    def test_nested_lines_do_not_make_every_cue_scan_everything(self):
        reads = [0]
        lines = self._lines(self.N, reads, first=(0.0, 1e6))
        cues = [sp.Cue(i + 0.1, i + 0.9, "x", i + 1) for i in range(self.N)]
        sp.match_cues_to_lines(cues, lines)
        assert reads[0] < self.MAX_READS

    def test_largest_overlap_wins_and_an_equal_one_goes_to_the_earlier_line(self):
        lines = [Line(idx=0, start=0.0, end=2.0, zh="", en=""),
                 Line(idx=1, start=2.0, end=4.0, zh="", en="")]
        assert list(sp.match_cues_to_lines([sp.Cue(1.0, 3.0, "tie", 1)], lines)) == []  # 1.0 is not over half of 2.0
        assert list(sp.match_cues_to_lines([sp.Cue(0.5, 2.9, "x", 1)], lines)) == [0]
        assert list(sp.match_cues_to_lines([sp.Cue(2.0, 2.0, "pt", 1)], lines)) == [1]

    def test_two_cues_at_the_same_time_go_to_the_two_lines_spoken_together(self):
        """Both went to the first line, so the second speaker's line stayed untranslated."""
        lines = [Line(idx=i, start=1.0, end=3.0, zh="", en="") for i in range(2)]
        cues = [sp.Cue(1.0, 3.0, text, n) for n, text in enumerate(("one", "two"), 1)]
        matched = sp.match_cues_to_lines(cues, lines)
        assert {k: [c.text for c in v] for k, v in matched.items()} == {0: ["one"], 1: ["two"]}
        # With one line for both cues (a file with one cue per language) both still land on it.
        assert [c.text for c in sp.match_cues_to_lines(cues, lines[:1])[0]] == ["one", "two"]


class TestEncodingAliases:
    @pytest.mark.parametrize("alias,canonical", [
        ("shift_jis", "cp932"), ("sjis", "cp932"), ("Shift-JIS", "cp932"),
        ("gbk", "gb18030"), ("GB2312", "gb18030")])
    def test_common_names_map_to_the_offered_codec(self, alias, canonical):
        sample = "こんにちは世界" if canonical == "cp932" else "你好,世界"
        text, used, guessed = sp.decode_subtitle_bytes(sample.encode(canonical), alias)
        assert (text, used, guessed) == (sample, canonical, False)

    def test_shift_jis_with_kana_is_not_read_as_gb18030_under_a_chinese_title(self):
        data = "[00:01.00]こんにちは世界、元気ですか。\n".encode("cp932")
        parsed = sp.parse_subtitle(data, language="zh")
        assert parsed.encoding == "cp932" and parsed.encoding_guessed
        assert parsed.cues[0].text == "こんにちは世界、元気ですか。"


# ---- ASS header and events kept for a round trip --------------------------

_ASS_WITH_STYLES = (
    "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 2\nYCbCr Matrix: TV.709\nFoo: bar\n\n"
    "[V4+ Styles]\nFormat: " + ", ".join(c.title() for c in sp.ASS_STYLE_COLUMNS) + "\n"
    "Style: Sign,Noto Sans,48,&H0000FFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,2,0,8,20,20,15,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 2,0:00:01.00,0:00:02.00,Sign,Bob,5,6,7,Banner,{\\an8}Hi, {\\i1}there{\\i0}\n")


def test_ass_cues_carry_their_event_and_the_file_its_header():
    cues, header = sp.parse_ass_with_header(_ASS_WITH_STYLES)
    assert cues[0].text == "Hi, there"
    assert cues[0].ass == {"layer": "2", "style": "Sign", "name": "Bob", "marginl": "5", "marginr": "6",
                           "marginv": "7", "effect": "Banner", "lead": "{\\an8}",
                           "raw": "{\\an8}Hi, {\\i1}there{\\i0}", "plain": "Hi, there"}
    assert header["script_info"] == {"playresx": "1920", "playresy": "1080", "wrapstyle": "2",
                                     "ycbcr matrix": "TV.709"}
    assert [(s["name"], s["fontsize"], s["alignment"]) for s in header["styles"]] == [("Sign", "48", "8")]


def test_only_ass_files_have_a_header():
    parsed = sp.parse_subtitle(_ASS_WITH_STYLES.encode(), "a.ass")
    assert parsed.ass_header and parsed.cues[0].ass
    srt = sp.parse_subtitle(b"1\n00:00:01,000 --> 00:00:02,000\nx\n", "a.srt")
    assert srt.ass_header is None and srt.cues[0].ass is None


def test_a_bilingual_split_keeps_the_event_on_the_source_cue_only():
    cue = sp.Cue(1.0, 2.0, "你好\nHello", 1, ass={"style": "Sign"})
    source, translated, _ = sp.split_bilingual([cue])
    assert source[0].ass == {"style": "Sign"} and translated[0].ass is None


def test_oversized_style_fields_are_capped():
    cues, header = sp.parse_ass_with_header(_ASS_WITH_STYLES.replace("Noto Sans", "N" * 5000))
    assert len(header["styles"][0]["fontname"]) == sp.MAX_ASS_FIELD_CHARS


class TestStrayBytesAndControls:
    def test_gbk_file_with_one_stray_byte_is_read_as_chinese_not_cp1252(self):
        body = "\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},500\n你好，世界今天天气不错" for i in range(1, 9))
        data = body.encode("gbk") + b"\xff"
        parsed = sp.parse_subtitle(data, "a.srt", language="zh")
        assert parsed.encoding == "gb18030"
        assert "你好" in parsed.cues[0].text

    def test_forcing_the_right_codec_survives_one_stray_byte(self):
        body = "1\n00:00:01,000 --> 00:00:02,000\n" + "你好世界今天天气不错" * 5 + "\n"
        parsed = sp.parse_subtitle(body.encode("gbk") + b"\xff", "a.srt", encoding="gb18030")
        assert "你好" in parsed.cues[0].text

    def test_control_characters_are_dropped_from_cue_text(self):
        data = b"1\n00:00:01,000 --> 00:00:02,000\nHel\x00lo\x07 there\n"
        assert sp.parse_subtitle(data, "a.srt").cues[0].text == "Hello there"

    def test_vtt_cue_identifier_starting_with_note_is_kept(self):
        data = (b"WEBVTT\n\nNOTE this is a comment\n\nNOTE1\n00:00:01.000 --> 00:00:02.000\nHi\n\n"
                b"STYLE\n::cue { color: red }\n")
        assert [c.text for c in sp.parse_subtitle(data, "a.vtt").cues] == ["Hi"]

    def test_lrc_rows_with_leading_whitespace_are_kept(self):
        data = b"[00:01.00]one\n  [00:02.00]two\n\t[00:03.00]three\n"
        assert [c.text for c in sp.parse_subtitle(data, "a.lrc").cues] == ["one", "two", "three"]
