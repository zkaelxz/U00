"""
tests/test_export_formats.py -- Step 6b: VTT and ASS export with real
styling, long-line wrapping, overlap clamping, reading-speed checks, and
hardsub styling (ASS burned directly, no force_style).
"""

import pytest

import subtitle_ass
import subtitle_formats as sf
import subtitle_parse
from core import Line, lines_to_srt, lines_to_bilingual_srt


def _lines():
    return [Line(idx=0, start=0.0, end=2.5, zh="你好", en="Hello there.", speaker="SPEAKER_00"),
            Line(idx=1, start=3.0, end=5.25, zh="再见", en="Goodbye.", speaker="SPEAKER_01")]


GOLDEN_SRT = ("1\n00:00:00,000 --> 00:00:02,500\nHello there.\n\n"
              "2\n00:00:03,000 --> 00:00:05,250\nGoodbye.\n")


class TestSrtUnchanged:
    def test_default_srt_export_is_byte_identical(self):
        """What the export panel produces with the new controls untouched
        (no wrapping, no overlaps) is exactly the old SRT."""
        lines = _lines()
        export_lines, overlaps = sf.clamp_overlaps(lines)
        assert overlaps == []
        assert lines_to_srt(sf.wrap_lines(export_lines, None), "en") == lines_to_srt(lines, "en") == GOLDEN_SRT
        assert (lines_to_bilingual_srt(sf.wrap_lines(export_lines, None))
                == lines_to_bilingual_srt(lines))


class TestVtt:
    def test_header_and_timestamps(self):
        vtt = sf.lines_to_vtt(_lines())
        assert vtt.startswith("WEBVTT\n\n")
        assert "00:00:00.000 --> 00:00:02.500\nHello there." in vtt
        assert "00:00:03.000 --> 00:00:05.250" in vtt

    def test_bilingual_and_arrow_safety(self):
        lines = _lines()
        lines[0].en = "a --> b"
        vtt = sf.lines_to_vtt(lines, "bilingual")
        # ">" is escaped, so the arrow can't end the cue and still reads "a --> b".
        assert "a --&gt; b\n你好" in vtt

    @staticmethod
    def _cue_bodies(vtt):
        """Each cue's text as a WebVTT parser reads it: the lines after the
        timing line, up to the first blank line."""
        bodies = []
        for block in vtt.split("\n\n")[1:]:
            rows = block.split("\n")
            timing = next(i for i, r in enumerate(rows) if " --> " in r)
            bodies.append("\n".join(rows[timing + 1:]).rstrip("\n"))
        return bodies

    def test_markup_characters_are_escaped_not_lost(self):
        import html
        lines = _lines()
        lines[0].en = "I <3 you & him > her"
        body = self._cue_bodies(sf.lines_to_vtt(lines, "en"))[0]
        assert body == "I &lt;3 you &amp; him &gt; her"
        assert html.unescape(body) == "I <3 you & him > her"

    def test_every_arrow_is_neutralised(self):
        import html
        lines = _lines()
        lines[0].en = "a ---> b ----> c --> d"
        vtt = sf.lines_to_vtt(lines, "en")
        cue_lines = vtt.split("\n")
        assert sum("-->" in row for row in cue_lines) == 2   # only the two timing lines
        body = self._cue_bodies(vtt)[0]
        assert html.unescape(body) == "a ---> b ----> c --> d"

    def test_blank_lines_inside_a_cue_are_collapsed(self):
        lines = _lines()
        lines[0].en = "first\n\n\nsecond\n \nthird"
        vtt = sf.lines_to_vtt(lines, "en")
        assert self._cue_bodies(vtt) == ["first\nsecond\nthird", "Goodbye."]
        lines = _lines()
        lines[0].en = "only English\n\n"
        lines[0].zh = "\n你好"
        assert self._cue_bodies(sf.lines_to_vtt(lines, "bilingual"))[0] == "only English\n你好"

    def test_sfx_italics_survive_escaping(self):
        lines = [Line(idx=0, start=0.0, end=1.0, zh="砰", en="glass <shatters> & falls", sfx=True)]
        body = self._cue_bodies(sf.lines_to_vtt(lines, "en"))[0]
        assert body == "<i>[glass &lt;shatters&gt; &amp; falls]</i>"
        bi = self._cue_bodies(sf.lines_to_vtt(lines, "bilingual"))[0]
        assert bi == "<i>[glass &lt;shatters&gt; &amp; falls]</i>\n<i>[砰]</i>"

    def test_ordinary_text_is_unchanged(self):
        vtt = sf.lines_to_vtt(_lines(), "bilingual")
        assert self._cue_bodies(vtt) == ["Hello there.\n你好", "Goodbye.\n再见"]
        notes = {0: [{"term": "Qijutang", "note": "lit. 'Hall of Sitting Together'"}]}
        body = self._cue_bodies(sf.lines_to_vtt(_lines(), "en", notes_by_idx=notes))[0]
        assert body == "Hello there.\n[Qijutang: lit. 'Hall of Sitting Together']"

    def test_a_bare_carriage_return_does_not_end_the_cue(self):
        lines = _lines()
        lines[0].en = "one\r\rtwo\rthree"
        body = self._cue_bodies(sf.lines_to_vtt(lines, "en"))[0]
        assert body == "one\ntwo\nthree"

    def test_srt_and_ass_are_not_entity_escaped(self):
        lines = _lines()
        lines[0].en = "I <3 you & --> her"
        assert "\nI <3 you & --> her\n" in lines_to_srt(lines, "en")
        assert "\nI <3 you & --> her\n" in lines_to_bilingual_srt(lines)
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], "en")
        assert "I <3 you & --> her" in ass and "&lt;" not in ass and "&amp;" not in ass


class TestAss:
    def test_style_and_one_colour_per_speaker(self):
        style = dict(subtitle_ass.ASS_PRESETS["Streamer clip"], font="Meiryo", size=33, outline_width=5)
        colors = {"SPEAKER_00": "#FF0000", "SPEAKER_01": "#00FF00"}
        ass = subtitle_ass.lines_to_ass(_lines(), style, speaker_colors=colors,
                              speaker_names={"SPEAKER_00": "Xiaoling"})
        styles = {l.split(",")[0][7:]: l.split(",") for l in ass.splitlines() if l.startswith("Style: ")}
        assert styles["Speaker 1"][1:3] == ["Meiryo", "33"]
        assert styles["Speaker 1"][3] == "&H000000FF"   # red, in ASS's BGR order
        assert styles["Speaker 2"][3] == "&H0000FF00"
        assert styles["Speaker 1"][16] == "5"           # outline width
        dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
        assert dialogue[0].split(",")[3:5] == ["Speaker 1", "Xiaoling"]
        assert dialogue[1].split(",")[3:5] == ["Speaker 2", "Default"]   # an unnamed speaker is never written as its raw label
        assert "0:00:00.00,0:00:02.50" in dialogue[0]

    def test_text_is_escaped(self):
        lines = _lines()
        lines[0].en = "a {\\b1} trick\nsecond line"
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"])
        assert "a \\{\\b1\\} trick\\Nsecond line" in ass

    def test_a_backslash_is_drawn_once_and_never_starts_a_break(self):
        # libass has no backslash escape: a doubled one is drawn twice.
        lines = _lines()
        lines[0].en = "\u00af\\_(\u30c4)_/\u00af C:\\new \\h \\"
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"])
        dialogue = next(l for l in ass.splitlines() if l.startswith("Dialogue:"))
        assert "\u00af\\_(\u30c4)_/\u00af" in dialogue
        assert "C:\\\u2060new \\\u2060h \\" in dialogue
        assert "\\\\" not in dialogue

    def test_a_backslash_survives_a_round_trip_through_import(self):
        import subtitle_parse
        lines = _lines()
        lines[0].en = "C:\\new and \\h"
        cues = subtitle_parse.parse_ass(subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"]))
        assert cues[0].text == "C:\\new and \\h"

    def test_line_breaks_other_than_newline_cannot_start_a_new_dialogue_line(self):
        lines = _lines()
        lines[0].en = "a\r\nb\rc\u2028d\u2029e\x85f"
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"])
        assert "a\\Nb\\Nc\\Nd\\Ne\\Nf" in ass
        assert len(ass.splitlines()) == len(subtitle_ass.lines_to_ass(_lines(), subtitle_ass.ASS_PRESETS["Clean"]).splitlines())

    def test_other_control_characters_become_spaces(self):
        lines = _lines()
        lines[0].en = "a\x0bb\x0cc\x1cd\x1ee\x00f\x7fg\th"
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"])
        assert "a b c d e f g\th" in ass
        assert not any(ch in ass for ch in "\x0b\x0c\x1c\x1d\x1e\x00\x7f")

    LONG_ZH = "他说：「这件事我们明天再谈吧，今天太晚了。」然后转身离开了房间。"

    def _rows(self, ass):
        dialogue = next(l for l in ass.splitlines() if l.startswith("Dialogue:"))
        return dialogue.split(",", 9)[9].split("\\N")

    @pytest.mark.parametrize("preset", ["Clean", "Streamer clip"])
    def test_long_cjk_rows_are_broken_to_fit_the_frame(self, preset):
        # libass only breaks at spaces, so an unbroken sentence ran off both edges.
        style = subtitle_ass.ASS_PRESETS[preset]
        limit = subtitle_ass.ass_cjk_row_limit(style)
        lines = [Line(idx=0, start=0, end=5, zh=self.LONG_ZH, en="He said so.")]
        for field in ("zh", "bilingual"):
            rows = self._rows(subtitle_ass.lines_to_ass(lines, style, field))
            zh_rows = rows[1:] if field == "bilingual" else rows
            assert "".join(zh_rows) == self.LONG_ZH
            assert len(zh_rows) > 1 and all(len(r) <= limit for r in zh_rows)
        assert self._rows(subtitle_ass.lines_to_ass(lines, style, "bilingual"))[0] == "He said so."

    def test_row_limit_follows_the_size_and_outline(self):
        clean = subtitle_ass.ass_cjk_row_limit(subtitle_ass.ASS_PRESETS["Clean"])
        assert clean == 15
        assert subtitle_ass.ass_cjk_row_limit(dict(subtitle_ass.ASS_PRESETS["Clean"], size=60)) < clean
        assert subtitle_ass.ass_cjk_row_limit(dict(subtitle_ass.ASS_PRESETS["Clean"], outline_width=10)) < clean

    def test_a_tighter_wrap_wins_and_latin_and_short_rows_are_left_to_libass(self):
        lines = [Line(idx=0, start=0, end=5, zh=self.LONG_ZH, en="word " * 30)]
        tight = self._rows(subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], "zh", wrap_chars={"zh": 8}))
        assert all(len(r) <= 8 for r in tight)
        assert self._rows(subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], "en")) == ["word " * 30]
        lines[0].zh = "你好"
        assert self._rows(subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], "zh")) == ["你好"]

    def test_a_long_cjk_note_on_its_own_line_is_broken_too(self):
        lines = [Line(idx=0, start=0, end=5, zh="你好", en="Hi")]
        notes = {0: [{"term": "说法", "note": self.LONG_ZH}]}
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], "en", notes,
                              notes_as_separate_line=True)
        note = next(l for l in ass.splitlines() if ",Notes," in l).split(",", 9)[9]
        # The note is drawn at 70% size, so more of it fits on a row.
        note_limit = subtitle_ass.ass_cjk_row_limit(dict(subtitle_ass.ASS_PRESETS["Clean"], size=17))
        assert note_limit > subtitle_ass.ass_cjk_row_limit(subtitle_ass.ASS_PRESETS["Clean"])
        rows = note.split("\\N")
        assert len(rows) > 1 and all(len(r) <= note_limit for r in rows)

    def test_portrait_video_gets_shorter_rows(self):
        clean = subtitle_ass.ASS_PRESETS["Clean"]
        portrait = subtitle_ass.ass_cjk_row_limit(clean, 9 / 16)
        assert portrait < subtitle_ass.ass_cjk_row_limit(clean) == subtitle_ass.ass_cjk_row_limit(clean, 16 / 9)
        assert subtitle_ass.ass_cjk_row_limit(clean, float("nan")) == subtitle_ass.ass_cjk_row_limit(clean)
        lines = [Line(idx=0, start=0, end=5, zh=self.LONG_ZH, en="")]
        rows = self._rows(subtitle_ass.lines_to_ass(lines, clean, "zh", frame_aspect=9 / 16))
        assert "".join(rows) == self.LONG_ZH and all(len(r) <= portrait for r in rows)

    def test_portrait_rows_use_the_margins_libass_draws(self):
        # libass stretches the side margins to the frame's width but sizes
        # glyphs by its height. Rendered with libass 0.17 on 1080x1920, six
        # full-width glyphs at the Clean size fit inside the margins and seven
        # run off the picture; counting the margins at glyph scale gave five.
        clean = subtitle_ass.ASS_PRESETS["Clean"]
        assert subtitle_ass.ass_cjk_row_limit(clean, 9 / 16) == 6
        assert subtitle_ass.ass_cjk_row_limit(clean, 3 / 4) == 8
        assert subtitle_ass.ass_cjk_row_limit(subtitle_ass.ASS_PRESETS["Streamer clip"], 9 / 16) == 4
        assert subtitle_ass.ass_cjk_row_limit(clean, 4 / 3) == 15

    def test_presets_differ_and_clean_is_the_old_hardsub_look(self):
        assert subtitle_ass.ASS_PRESETS["Clean"]["size"] == 24 and subtitle_ass.ASS_PRESETS["Clean"]["outline_width"] == 2
        assert subtitle_ass.ASS_PRESETS["Streamer clip"]["bold"] is True
        assert subtitle_ass.ASS_PRESETS["Streamer clip"]["outline_width"] > subtitle_ass.ASS_PRESETS["Clean"]["outline_width"]

    def test_colors_by_label_reads_names_and_labels(self):
        names = {"SPEAKER_00": "Wei", "SPEAKER_01": "Wei", "SPEAKER_02": "Lin"}
        assert subtitle_ass.colors_by_label({"wei": "#111111", "SPEAKER_00": "#222222", "Nobody": "#333333"}, names) == {
            "SPEAKER_00": "#222222", "SPEAKER_01": "#111111", "Nobody": "#333333"}
        # A character named like another speaker's label leaves that label typed as itself; a blank name matches nothing.
        assert subtitle_ass.colors_by_label({"SPEAKER_01": "#444444", "": "#555555"},
                                            {"SPEAKER_00": "SPEAKER_01", "SPEAKER_01": "Lin", "SPEAKER_02": "  "}) == {
            "SPEAKER_00": "#444444", "SPEAKER_01": "#444444", "": "#555555"}

    def test_speaker_colours_are_distinct_by_default(self):
        colors = subtitle_ass.default_speaker_colors(["A", "B", "C", None])
        assert len(set(colors.values())) == 3 and None not in colors


class TestAssShadow:
    """Step 6i: _style_line used to hardcode ASS's own Shadow field to
    the literal "1", ignoring anything in the style dict -- a shadow
    slider now threads a real value through instead."""

    def test_shadow_value_reaches_the_style_line(self):
        style = dict(subtitle_ass.ASS_PRESETS["Clean"], shadow=4)
        ass = subtitle_ass.lines_to_ass(_lines(), style)
        default_style = [l for l in ass.splitlines() if l.startswith("Style: Default,")][0]
        assert default_style.split(",")[17] == "4"  # Shadow field

    def test_missing_shadow_key_falls_back_to_1(self):
        style = {k: v for k, v in subtitle_ass.ASS_PRESETS["Clean"].items() if k != "shadow"}
        ass = subtitle_ass.lines_to_ass(_lines(), style)
        default_style = [l for l in ass.splitlines() if l.startswith("Style: Default,")][0]
        assert default_style.split(",")[17] == "1"

    def test_both_presets_default_to_shadow_1(self):
        assert subtitle_ass.ASS_PRESETS["Clean"]["shadow"] == 1
        assert subtitle_ass.ASS_PRESETS["Streamer clip"]["shadow"] == 1


class TestAssNotesAsSeparateLine:
    """Step 6i: an opt-in toggle so a translation note renders as its own
    smaller second Dialogue line instead of being appended inline to the
    same cue -- off by default (today's behavior), and SRT/VTT have no
    such toggle at all (they always append inline)."""

    def _lines_with_note(self):
        lines = _lines()
        notes_by_idx = {0: [{"term": "Qijutang", "note": "lit. 'Hall of Sitting Together'"}]}
        return lines, notes_by_idx

    def test_off_by_default_keeps_the_inline_suffix(self):
        lines, notes_by_idx = self._lines_with_note()
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], notes_by_idx=notes_by_idx)
        dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
        assert len(dialogue) == 2  # no extra note line
        assert "Qijutang" in dialogue[0]

    def test_on_produces_a_second_smaller_dialogue_line(self):
        lines, notes_by_idx = self._lines_with_note()
        style = subtitle_ass.ASS_PRESETS["Clean"]
        ass = subtitle_ass.lines_to_ass(lines, style, notes_by_idx=notes_by_idx, notes_as_separate_line=True)
        dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
        assert len(dialogue) == 3  # line 0's main + its note, then line 1's main
        assert "Qijutang" not in dialogue[0]  # main cue stays clean
        assert dialogue[1].split(",")[3] == "Notes"
        assert "Qijutang" in dialogue[1]
        note_style = [l for l in ass.splitlines() if l.startswith("Style: Notes,")][0]
        assert note_style.split(",")[2] == str(round(style["size"] * 0.7))  # Fontsize

    def test_a_line_with_no_note_gets_no_extra_dialogue_line(self):
        lines, notes_by_idx = self._lines_with_note()
        ass = subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], notes_by_idx=notes_by_idx,
                              notes_as_separate_line=True)
        dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
        assert len(dialogue) == 3  # line 0's note, but nothing extra for line 1

    def test_srt_and_vtt_have_no_such_toggle_and_always_stay_inline(self):
        lines, notes_by_idx = self._lines_with_note()
        srt = lines_to_srt(lines, "en", notes_by_idx=notes_by_idx)
        vtt = sf.lines_to_vtt(lines, "en", notes_by_idx=notes_by_idx)
        assert "Qijutang" in srt and "Qijutang" in vtt


class TestLongLines:
    def test_splits_at_a_clause_boundary(self):
        text = "I told you already, you should never go back there alone."
        wrapped = sf.wrap_text(text, 30)
        assert wrapped.split("\n")[0] == "I told you already,"

    def test_never_splits_mid_word(self):
        text = "The extraordinarily complicated circumstances surrounding everything"
        for line in sf.wrap_text(text, 20).split("\n"):
            assert line in text and all(w in text.split() for w in line.split())
        assert sf.wrap_text("Supercalifragilisticexpialidocious", 10) == "Supercalifragilisticexpialidocious"

    def test_cjk_splits_at_punctuation(self):
        wrapped = sf.wrap_text("今天天气很好，我们一起去公园散步吧。然后再去吃饭好不好", 16)
        assert wrapped.split("\n")[0] == "今天天气很好，"
        assert all(len(l) <= 16 for l in wrapped.split("\n"))

    def test_tighter_limit_for_cjk(self):
        assert sf.line_char_limit("zh") < sf.line_char_limit("en")

    def test_wrapping_applies_to_every_format(self):
        lines = [Line(idx=0, start=0, end=5, zh="你好", en="I told you already, you should never go back.")]
        wrap = {"en": 25, "zh": 16}
        assert "already,\nyou" in lines_to_srt(sf.wrap_lines(lines, wrap), "en")
        assert "already,\nyou" in sf.lines_to_vtt(lines, "en", wrap_chars=wrap)
        assert "already,\\Nyou" in subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], wrap_chars=wrap)


class TestOverlapClamp:
    def test_overlap_is_trimmed_in_the_export_copy_only(self):
        lines = _lines()
        lines[0].end = 3.4  # a manual edit made it run into the next line
        export_lines, overlaps = sf.clamp_overlaps(lines)
        assert overlaps == [0]
        assert export_lines[0].end == 3.0
        assert lines[0].end == 3.4  # the saved line itself isn't silently changed
        assert "00:00:03,000" in lines_to_srt(export_lines).split("\n\n")[0]

    @pytest.mark.parametrize("tidy", [False, True])
    def test_lines_starting_together_both_keep_a_cue(self, tidy):
        """Clamping the first of two same-start lines to the second's start
        gave it no length, and players drop such a cue with its text."""
        lines = [Line(idx=0, start=1.0, end=3.0, zh="a", en="First."),
                 Line(idx=1, start=1.0, end=2.0, zh="b", en="Second.")]
        export_lines, _ = sf.clamp_overlaps(lines)
        if tidy:
            export_lines, _ = sf.tidy_cue_timing(sorted(export_lines, key=lambda ln: ln.start), 24)
        cues = [c.split("\n") for c in lines_to_srt(export_lines).strip().split("\n\n")]
        assert [c[2] for c in cues] == ["First.", "Second."]
        for c in cues:
            start, end = (sum(float(x) * m for x, m in zip(t.replace(",", ".").split(":"), (3600, 60, 1)))
                          for t in c[1].split(" --> "))
            assert end - start >= sf.MIN_CLAMPED_CUE_S - 0.001  # a sub-frame cue is dropped too
        stamps = [row[:10] for row in sf.lines_to_lrc(export_lines).splitlines()
                  if row.endswith((".", "!"))]
        assert len(stamps) == 2 and stamps[0] < stamps[1]
        assert lines[0].start == lines[1].start == 1.0  # saved lines untouched

    @pytest.mark.parametrize("saved, exported", [
        ([(1, 3), (1, 2)], [(1, 2), (2, 3)]),
        ([(1, 3), (1.05, 6)], [(1, 3), (3, 6)]),  # the first keeps no more than its own length
        ([(1, 3), (1, 2), (2.5, 4)], [(1, 1.75), (1.75, 2.5), (2.5, 4)]),  # the next line keeps its start
        ([(1, 4), (1, 4), (1, 4)], [(1, 2), (2, 3), (3, 4)]),
        ([(1, 2), (1, 2), (1, 2), (1.2, 3)], [(1, 1.1), (1.1, 1.2), (1.2, 1.3), (1.3, 3)]),
    ])
    def test_lines_starting_together_share_the_time_they_cover(self, saved, exported):
        """The first of two people talking at once was on screen for 0.1 s."""
        lines = [Line(idx=i, start=a, end=b, zh="a", en="Hi.") for i, (a, b) in enumerate(saved)]
        out, _ = sf.clamp_overlaps(lines)
        assert [t for ln in out for t in (ln.start, ln.end)] == pytest.approx(
            [t for cue in exported for t in cue])


class TestReadingSpeed:
    def test_too_dense_is_flagged_normal_is_not(self):
        dense = Line(idx=0, start=0, end=2.0, zh="a", en="This translation is far too long to read in two seconds.")
        normal = Line(idx=1, start=1, end=4.0, zh="b", en="Nice to meet you.")
        assert [ln.idx for ln, _, _ in sf.dense_lines([dense, normal])] == [0]
        assert sf.flag_dense_lines([dense, normal]) == 1
        assert dense.flag == sf.READING_SPEED_FLAG and normal.flag is None

    def test_limits_follow_the_script(self):
        assert sf.script_of("你好世界") == "cjk" and sf.script_of("Hello") == "latin"
        assert sf.SCRIPT_CPS["cjk"] < sf.SCRIPT_CPS["latin"]
        # 15 CJK characters in 1.5s is 10/s: fine for English, too dense for CJK
        cjk = Line(idx=0, start=0, end=1.5, zh="", en="我们一起去公园散步吧好吗啊啦呀")
        assert sf.dense_lines([cjk])

    def test_an_existing_flag_is_never_replaced(self):
        ln = Line(idx=0, start=0, end=2, zh="a", en="Way too much text for a single second.",
                  flag="uncertain_translation")
        assert sf.flag_dense_lines([ln]) == 0 and ln.flag == "uncertain_translation"
    @staticmethod
    def _en(text, seconds):
        return Line(idx=0, start=0, end=seconds, zh="", en=text)

    def test_a_cue_shorter_than_the_duration_floor_is_never_flagged(self):
        text = "x" * 40  # 40 chars in 1.4 s is far over the limit
        assert not sf.dense_lines([self._en(text, sf.MIN_DENSE_DURATION_S - 0.1)])
        assert sf.dense_lines([self._en(text, sf.MIN_DENSE_DURATION_S)])  # exactly at the floor counts

    def test_each_mode_uses_its_own_limits(self):
        text = "word " * 20          # 99 chars after strip
        ln = self._en(text, 5.0)     # 19.8 cps: over normal (17), under relaxed (20)
        assert sf.dense_lines([ln], mode="normal")
        assert not sf.dense_lines([ln], mode="relaxed")
        assert not sf.dense_lines([ln], mode="off")
        fast = self._en(text, 3.0)   # 33 cps: over relaxed too
        assert sf.dense_lines([fast], mode="relaxed")[0][2] == sf.cps_limit("latin", "relaxed")
        assert not sf.dense_lines([fast], mode="off")

    def test_off_flags_nothing_and_an_unknown_stored_mode_is_normal(self):
        ln = self._en("word " * 60, 3.0)
        assert sf.flag_dense_lines([ln], mode="off") == 0 and ln.flag is None
        assert sf.reading_speed_mode_of({"reading_speed_mode": "bogus"}) == "normal"
        assert sf.reading_speed_mode_of({"reading_speed_mode": None}) == "normal"
        assert sf.reading_speed_mode_of({"reading_speed_mode": "relaxed"}) == "relaxed"

    def test_the_note_says_what_the_speech_allows(self):
        ln = self._en("word " * 60, 3.0)
        sf.flag_dense_lines([ln])
        assert "The speech is this fast: shorten the text" in ln.flag_note

    def test_translation_finishing_never_flags_reading_speed_in_any_mode(self, isolated_db):
        from translate import translation_finish
        text = "word " * 20  # 19.8 cps over 5 s: dense in normal mode
        for mode, expected in (("normal", None), ("relaxed", None), ("off", None)):
            did = isolated_db.create_drama(title_en=mode)
            isolated_db.update_drama(did, reading_speed_mode=mode)
            isolated_db.save_lines(did, [Line(idx=0, start=0, end=5, zh="你好", en=text)])
            lines = isolated_db.load_line_objects(did)
            translation_finish.finish_translation_run(did, lines, object(), "claude", "", [], [],
                                                  enforce_ids={ln.id for ln in lines})
            assert isolated_db.load_lines(did)[0]["flag"] == expected, mode

    def test_translate_job_leaves_dense_lines_out_of_the_review_queue(self, isolated_db, monkeypatch):
        from jobs import job_table
        from engine_backends import translate_pipeline
        from services.workspace_job_service import run_translate_job
        did = isolated_db.create_drama(title_en="D")
        isolated_db.save_lines(did, [Line(idx=0, start=0, end=2, zh="你好"),
                                     Line(idx=1, start=2, end=6, zh="再见")])
        lines = isolated_db.load_line_objects(did)

        def fake_translate(lines, engine, **kw):
            lines[0].en = "An extremely long translation that nobody could read in a second."
            lines[1].en = "Bye."
            kw["save_cb"](lines)
            return lines, []
        monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_translate)
        job_id = "test_cps_translate"
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                          "error": None, "cancel_requested": False, "result": None}
        run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                          None, "", "claude", "audio_drama")
        job_table._jobs.pop(job_id, None)
        rows = isolated_db.load_lines(did)
        assert rows[0]["flag"] is None and rows[1]["flag"] is None
        assert sf.dense_lines(isolated_db.load_line_objects(did))  # the first line is still too dense


class TestLinesForClip:
    """Step 6e: vertical/shorts export trims the VIDEO to [start, end), so
    the burned subtitles need the same window, timeshifted to start at 0 --
    otherwise a subtitle at absolute time 10:30 would never appear (or
    appear at the wrong moment) in a clip that now starts at 0:00."""

    def _lines(self):
        return [Line(idx=0, start=0.0, end=2.0, zh="A", en="A"),
                Line(idx=1, start=10.0, end=12.0, zh="B", en="B"),
                Line(idx=2, start=20.0, end=22.0, zh="C", en="C")]

    def test_only_overlapping_lines_are_kept(self):
        out = sf.lines_for_clip(self._lines(), 5.0, 15.0)
        assert [l.en for l in out] == ["B"]

    def test_kept_lines_are_timeshifted_to_start_at_zero(self):
        out = sf.lines_for_clip(self._lines(), 10.0, 22.0)
        assert (out[0].start, out[0].end) == (0.0, 2.0)
        assert (out[1].start, out[1].end) == (10.0, 12.0)

    def test_a_partially_overlapping_line_is_clamped_to_the_window(self):
        lines = [Line(idx=0, start=8.0, end=13.0, zh="X", en="X")]
        out = sf.lines_for_clip(lines, 10.0, 20.0)
        assert (out[0].start, out[0].end) == (0.0, 3.0)  # clamped at the clip's own start

    def test_idx_is_renumbered_and_original_lines_untouched(self):
        lines = self._lines()
        out = sf.lines_for_clip(lines, 10.0, 22.0)
        assert [l.idx for l in out] == [0, 1]
        assert lines[1].start == 10.0  # the source line is a copy, not mutated

    def test_stored_word_times_move_with_the_line(self):
        from segment_splitting import encode_line_words, line_words
        words = [{"word": "你好", "start": 10.2, "end": 10.6}, {"word": "世界", "start": 10.6, "end": 11.0}]
        lines = [Line(idx=0, start=10.0, end=12.0, zh="你好世界", en="",
                      word_timings=encode_line_words("你好世界", words))]
        out = sf.lines_for_clip(lines, 9.0, 20.0)
        assert [(w["start"], w["end"]) for w in line_words(out[0])] == [(1.2, 1.6), (1.6, 2.0)]
        assert line_words(lines[0])[0]["start"] == 10.2

    def test_a_word_past_the_clip_end_is_held_inside_it(self):
        from segment_splitting import encode_line_words, line_words
        words = [{"word": "你好", "start": 10.2, "end": 10.6}, {"word": "世界", "start": 10.6, "end": 12.0}]
        lines = [Line(idx=0, start=10.0, end=12.0, zh="你好世界", en="",
                      word_timings=encode_line_words("你好世界", words))]
        out = sf.lines_for_clip(lines, 10.0, 11.0)
        assert all(0.0 <= w["start"] <= w["end"] <= 1.0 for w in line_words(out[0]))


class TestCjkWordAwareWrap:
    """wrap_text breaks CJK between words when a segmenter offers offsets."""

    TEXT = "あいうえおかきくけこさしすせそたちつてと"  # 20 chars, no punctuation

    @staticmethod
    def _tiers(*tiers):
        return lambda text, language, script="simplified": [set(t) for t in tiers]

    def test_cut_is_the_allowed_offset_nearest_an_even_split(self, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", self._tiers({4, 8, 15}))
        assert sf.wrap_text(self.TEXT, 16, "ja").split("\n") == [self.TEXT[:8], self.TEXT[8:]]

    def test_equally_near_offsets_put_the_shorter_row_on_top(self, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", self._tiers({8, 12}))
        assert sf.wrap_text(self.TEXT, 16, "ja").split("\n")[0] == self.TEXT[:8]

    def test_first_tier_wins_over_a_later_offset_in_a_lower_tier(self, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", self._tiers({10}, {14}))
        assert sf.wrap_text(self.TEXT, 16, "ja").split("\n")[0] == self.TEXT[:10]

    def test_no_allowed_offset_in_the_window_cuts_at_the_even_split(self, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", self._tiers({2}))  # below the floor
        assert sf.wrap_text(self.TEXT, 16, "ja").split("\n")[0] == self.TEXT[:10]

    def test_language_not_given_uses_no_segmenter(self, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", self._tiers({8}))
        assert sf.wrap_text(self.TEXT, 16).split("\n")[0] == self.TEXT[:10]

    def test_segmenter_not_installed_cuts_at_the_even_split(self, monkeypatch):
        import segment

        def missing(*_a, **_k):
            raise ImportError
        monkeypatch.setattr(segment, "line_break_tiers", missing)
        assert sf.wrap_text(self.TEXT, 16, "ja").split("\n")[0] == self.TEXT[:10]
        monkeypatch.setattr(segment, "line_break_tiers", lambda *a, **k: None)
        assert sf.wrap_text(self.TEXT, 16, "ja").split("\n")[0] == self.TEXT[:10]

    def test_fallback_cut_never_leaves_a_lone_full_stop_or_small_kana(self):
        text = "あいうえおかきくけこゃさしすせそたちつてと"  # the even split would start row two with ゃ
        first, second = sf.wrap_text(text, 16).split("\n")
        assert first == text[:9] and second[0] not in sf.NO_LINE_START
        # 17 characters, the last a full stop: it stays on the second row with its word.
        assert sf.wrap_text("あいうえおかきくけこさしすせそた。", 16).split("\n")[1].endswith("た。")

    @pytest.mark.parametrize("text", [
        "彼は何も食べないでそのまま寝てしまったので、朝になってもまだ眠かったのです。そうですね",
        "あいうえおかきくけこさしすせそたちつてとなにぬねのっぺぺゃゅょ、。ー",
    ])
    def test_no_cut_lands_before_punctuation_or_small_kana(self, text, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers",
                            lambda t, lang, script="simplified": [set(range(1, len(t)))])
        lines = sf.wrap_text(text, 16, "ja").split("\n")
        assert "".join(lines) == text.replace("\n", "")
        assert all(ln and ln[0] not in sf.NO_LINE_START for ln in lines)

    def test_language_reaches_every_format(self, monkeypatch):
        import segment
        calls = []

        def tiers(text, language, script="simplified"):
            calls.append((language, script))
            return [{10}]
        monkeypatch.setattr(segment, "line_break_tiers", tiers)
        lines = [Line(idx=0, start=0, end=5, zh=self.TEXT, en="Hi")]
        wrap = {"en": 42, "zh": 16}
        kw = {"language": "ja", "chinese_script": "traditional"}
        first = self.TEXT[:10]
        assert first + "\nさし" in sf.lines_to_vtt(lines, "zh", wrap_chars=wrap, **kw)
        assert first + " " in sf.lines_to_lrc(lines, "zh", wrap_chars=wrap, **kw)
        assert first + "\\N" in subtitle_ass.lines_to_ass(lines, subtitle_ass.ASS_PRESETS["Clean"], "zh", wrap_chars=wrap, **kw)
        assert sf.wrap_lines(lines, wrap, **kw)[0].zh.split("\n")[0] == first
        assert set(calls) == {("ja", "traditional")}

    def test_translation_text_is_not_broken_with_the_source_language(self, monkeypatch):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", self._tiers({8}))
        lines = [Line(idx=0, start=0, end=5, zh="x", en=self.TEXT)]
        out = sf.lines_to_vtt(lines, "en", wrap_chars={"en": 16, "zh": 16}, language="ja")
        assert self.TEXT[:10] + "\n" in out and self.TEXT[:8] + "\n" not in out


class TestBalancedRows:
    """Rows come out even instead of a full row plus a stub; made-up text."""

    @pytest.mark.parametrize("text,limit,language", [
        ("我们明天早上一起去学校门口等他回来吧", 15, "zh"),
        ("昨日の夜はとても遅くまで友達と話していたので今朝は眠いです", 16, "ja"),
        ("She said that tomorrow morning we should all meet at the school gate and wait for him", 42, "en"),
        ("She said that tomorrow morning we should all meet at the school gate and wait for him to come back home", 42, "en"),
    ])
    def test_no_stub_row_and_rows_stay_within_one_and_a_half_of_each_other(self, monkeypatch, text, limit, language):
        import segment
        monkeypatch.setattr(segment, "line_break_tiers", lambda *a, **k: None)
        rows = sf.wrap_text(text, limit, language).split("\n")
        assert len(rows) > 1 and all(len(r) > 3 for r in rows)
        assert max(map(len, rows)) <= limit
        assert max(map(len, rows)) / min(map(len, rows)) <= 1.5

    def test_a_long_word_still_stays_whole(self):
        assert sf.wrap_text("a " + "x" * 50 + " b", 16) == "a " + "x" * 50 + "\nb"


class TestSrtFileText:
    def test_non_ascii_text_gets_one_bom(self):
        assert sf.srt_file_text("1\n你好\n") == "\ufeff1\n你好\n"
        assert sf.srt_file_text("\ufeff1\n你好\n") == "\ufeff1\n你好\n"
        assert sf.srt_file_text("1\ncafé\n").startswith("\ufeff")

    def test_ascii_text_is_unchanged(self):
        assert sf.srt_file_text("1\nhi\n") == "1\nhi\n"
        assert sf.srt_file_text("") == ""


# ---- imported ASS header ---------------------------------------------------

_HEADER = {"styles": [{"name": "Default", "fontname": "Arial", "fontsize": "60"}],
           "script_info": {"playresx": "1920", "playresy": "1080"}}


def _with_events(lines):
    for ln in lines:
        ln.ass_event = '{"style": "Default"}'
    return lines


def test_ass_without_a_header_is_baihes_384x288_output():
    out = subtitle_ass.lines_to_ass(_lines(), subtitle_ass.ASS_PRESETS["Clean"])
    assert "PlayResX: 384" in out and "PlayResY: 288" in out and "Baihe Default" not in out


def test_imported_default_style_wins_its_name_and_baihes_moves_aside():
    out = subtitle_ass.lines_to_ass(_with_events(_lines()), subtitle_ass.ASS_PRESETS["Clean"], ass_header=_HEADER).splitlines()
    assert "PlayResX: 1920" in out and "PlayResY: 1080" in out
    styles = [r.split(",")[0] for r in out if r.startswith("Style:")]
    assert styles.count("Style: Default") == 1 and "Style: Baihe Default" in styles
    # Missing columns take libass defaults rather than leaving a short row
    imported = next(r for r in out if r.startswith("Style: Default,"))
    assert len(imported.split(",")) == len(subtitle_parse.ASS_STYLE_COLUMNS)


def test_header_is_ignored_when_no_line_carries_an_event():
    out = subtitle_ass.lines_to_ass(_lines(), subtitle_ass.ASS_PRESETS["Clean"], ass_header=_HEADER)
    assert "PlayResX: 384" in out and "Baihe Default" not in out


def test_a_playres_with_one_side_fills_the_other_like_libass():
    assert subtitle_ass.imported_play_res({"playresx": "1920"}) == (1920, 1440)
    assert subtitle_ass.imported_play_res({"playresy": "1080"}) == (1440, 1080)
    assert subtitle_ass.imported_play_res({}) is None
    assert subtitle_ass.imported_play_res({"playresx": "abc", "playresy": "1e999"}) is None


def test_decode_ass_json_rejects_anything_but_an_object():
    assert subtitle_ass.decode_ass_json('{"a": 1}') == {"a": 1}
    for bad in (None, "", "{x", "[1]", "5", "null"):
        assert subtitle_ass.decode_ass_json(bad) is None


def test_line_with_a_hostile_event_stays_one_dialogue_record():
    ln = Line(idx=0, start=0.0, end=1.0, zh="a", en="b",
              ass_event='{"style": "X\\nDialogue: 0", "effect": "a,b\\r\\nStyle: Evil", "lead": "{\\\\an8}\\nx"}')
    out = subtitle_ass.lines_to_ass([ln], subtitle_ass.ASS_PRESETS["Clean"], ass_header=_HEADER)
    assert len([r for r in out.splitlines() if r.startswith("Dialogue:")]) == 1
    assert not [r for r in out.splitlines() if r.startswith("Style: Evil")]
