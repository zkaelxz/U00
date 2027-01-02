"""
Tests for services/reader_service.py -- Migration Slice 4's Reader page
HTML, shared by the FastAPI /api/reader route and (later) the Streamlit
Reader tab. No Streamlit or FastAPI needed: this is the UI-independent
layer.

The real scope decision this file guards: the service must NEVER make a
live/paid dictionary lookup call, and NEVER write to the database --
both confirmed-real side effects of the Streamlit tab's own page-load
path that an HTTP GET must not silently inherit.

`reader.build_reader_html` splits each line into words with
`segment.segment_and_annotate`, which needs jieba/sudachipy/kiwipiepy
(optional, not installed in a core-only env); without them it shows each
line unsplit with a note. Most tests here mock `reader.build_reader_html`
itself (the same pattern `tests/test_dark_mode_step68.py` already uses)
to test this service's own pagination/caching/error logic. One test does
a real end-to-end render and `importorskip`s jieba, per this project's
own optional-dependency rule; another renders with the splitter missing.
"""

import pytest

from core import Line
from services import reader_service
from lib.errors import InvalidInputError, NotFoundError


def _drama(db, **fields):
    fields.setdefault("source_language", "zh")
    return db.create_drama(**fields)


def _lines(n, zh="你好"):
    return [Line(idx=i, start=float(i), end=float(i + 1), zh=zh, en=f"Hello {i}") for i in range(n)]


def _stub_render(monkeypatch):
    """Replaces the real renderer with one that echoes back exactly what
    it was called with, so a test can assert on inputs without needing
    jieba/sudachipy/kiwipiepy installed."""
    from novel import reader
    calls = []

    def fake(lines, source_language, definitions, **kw):
        calls.append({"lines": lines, "source_language": source_language,
                      "definitions": definitions, **kw})
        return f"<!DOCTYPE html><body>{len(lines)} lines, defs={sorted(definitions)}</body>"
    monkeypatch.setattr(reader, "build_reader_html", fake)
    return calls


class TestGetReaderPage:
    def test_renders_the_requested_page(self, isolated_db, monkeypatch):
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(5))
        result = reader_service.get_reader_page(did, page=1, chapter_size=40)
        assert result["page"] == 1
        assert result["page_count"] == 1
        assert result["total_lines"] == 5
        assert "<!DOCTYPE html>" in result["html"]
        assert len(calls) == 1 and len(calls[0]["lines"]) == 5

    def test_pagination_slices_lines_correctly(self, isolated_db, monkeypatch):
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(25))
        page1 = reader_service.get_reader_page(did, page=1, chapter_size=10)
        page2 = reader_service.get_reader_page(did, page=2, chapter_size=10)
        page3 = reader_service.get_reader_page(did, page=3, chapter_size=10)
        assert page1["page_count"] == 3
        assert [ln.idx for ln in calls[0]["lines"]] == list(range(0, 10))
        assert [ln.idx for ln in calls[1]["lines"]] == list(range(10, 20))
        assert [ln.idx for ln in calls[2]["lines"]] == list(range(20, 25))

    def test_page_turn_reads_only_that_page_of_a_long_title(self, isolated_db, monkeypatch):
        """Loading every line on each page turn took ~0.2 s on a 20 000-line
        title, twice per turn (counts, then the document)."""
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(1000))

        def boom(*a, **k):
            raise AssertionError("a page turn loaded the whole title")
        monkeypatch.setattr(isolated_db, "load_lines", boom)
        result = reader_service.get_reader_page(did, page=3, chapter_size=40)
        assert result["page_count"] == 25 and result["total_lines"] == 1000
        assert [ln.idx for ln in calls[0]["lines"]] == list(range(80, 120))
        assert [ln.en for ln in calls[0]["lines"]] == [f"Hello {i}" for i in range(80, 120)]
        assert all(ln.id is not None for ln in calls[0]["lines"])

    def test_a_narrated_novels_page_turn_reads_only_that_page(self, isolated_db, monkeypatch):
        """A narrated novel read every line, and the whole source text, on each page turn to
        find where its paragraphs end."""
        from novel import novel_text
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="N", content_mode="novel_narration")
        paragraphs = [f"第{i}段。" for i in range(60)]
        isolated_db.save_lines(did, [Line(idx=i, start=float(i), end=float(i + 1), zh=p, en=f"P{i}")
                                     for i, p in enumerate(paragraphs)])
        folder = isolated_db.drama_dir(did)
        with open(os.path.join(folder, novel_text.NOVEL_SOURCE_FILENAME), "w", encoding="utf-8") as f:
            f.write("\n".join(paragraphs))

        reader_service.get_reader_page(did, page=1, chapter_size=20)
        assert calls[-1]["paragraph_ends"] == set(range(60))
        reads = []
        real = novel_text.narration_paragraph_ends
        monkeypatch.setattr(novel_text, "narration_paragraph_ends", lambda *a: reads.append(1) or real(*a))

        def boom(*a, **k):
            raise AssertionError("a page turn loaded the whole title")
        monkeypatch.setattr(isolated_db, "load_lines", boom)
        reader_service.get_reader_page(did, page=2, chapter_size=20)
        assert reads == [] and calls[-1]["paragraph_ends"] == set(range(60))

        # Lines that change are matched again.
        monkeypatch.undo()
        calls = _stub_render(monkeypatch)
        isolated_db.save_lines(did, [*isolated_db.load_line_objects(did),
                                     Line(idx=60, start=60.0, end=61.0, zh="多余", en="")])
        reader_service.get_reader_page(did, page=1, chapter_size=20)
        assert calls[-1]["paragraph_ends"] is None

    def test_text_moved_from_one_line_to_the_next_is_matched_again(self, isolated_db, monkeypatch):
        """Same count, ids and total length: only where the text sits changed, and the old
        paragraph ends would join the wrong lines."""
        from novel import novel_text
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="N", content_mode="novel_narration")
        paragraphs = ["甲乙丙。", "丁戊。", "己庚。"]
        isolated_db.save_lines(did, [Line(idx=i, start=float(i), end=float(i + 1), zh=p, en=f"P{i}")
                                     for i, p in enumerate(paragraphs)])
        with open(os.path.join(isolated_db.drama_dir(did), novel_text.NOVEL_SOURCE_FILENAME), "w",
                  encoding="utf-8") as f:
            f.write("\n".join(paragraphs))
        reader_service.get_reader_page(did, page=1, chapter_size=20)
        assert calls[-1]["paragraph_ends"] == {0, 1, 2}
        lines = isolated_db.load_line_objects(did)
        lines[0].zh, lines[1].zh = "甲乙", "丙。丁戊。"
        isolated_db.save_lines(did, lines)
        reader_service.get_reader_page(did, page=1, chapter_size=20)
        assert calls[-1]["paragraph_ends"] is None   # read again: line 0 no longer ends a paragraph

    def test_unknown_drama_raises_not_found(self, isolated_db):
        with pytest.raises(NotFoundError):
            reader_service.get_reader_page(999999, page=1)

    def test_drama_with_no_lines_raises_not_found(self, isolated_db):
        did = _drama(isolated_db, title_en="Empty")
        with pytest.raises(NotFoundError, match="no lines yet. Add or import"):
            reader_service.get_reader_page(did, page=1)

    def test_page_past_the_end_is_rejected(self, isolated_db, monkeypatch):
        _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(5))
        with pytest.raises(InvalidInputError) as exc:
            reader_service.get_reader_page(did, page=99, chapter_size=40)
        assert exc.value.details["page_count"] == 1

    def test_invalid_drama_id_is_rejected(self, isolated_db):
        with pytest.raises(InvalidInputError):
            reader_service.get_reader_page(0, page=1)
        with pytest.raises(InvalidInputError):
            reader_service.get_reader_page(-1, page=1)

    def test_invalid_chapter_size_is_rejected(self, isolated_db, monkeypatch):
        _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(5))
        with pytest.raises(InvalidInputError):
            reader_service.get_reader_page(did, chapter_size=1)
        with pytest.raises(InvalidInputError):
            reader_service.get_reader_page(did, chapter_size=99999)

    def test_never_makes_a_live_dictionary_lookup(self, isolated_db, monkeypatch):
        """The core scope guarantee: no matter what, this service must
        never call out to a translation/dictionary engine."""
        _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(3))

        def boom(*a, **k):
            raise AssertionError("get_reader_page made a live dictionary lookup call")
        monkeypatch.setattr(reader_service, "_define_words_llm", boom)
        reader_service.get_reader_page(did, page=1)  # must not raise

    def test_never_writes_to_the_database(self, isolated_db, monkeypatch):
        _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(3))

        def boom(*a, **k):
            raise AssertionError("get_reader_page wrote to the database")
        monkeypatch.setattr(isolated_db, "save_vocab_lookup", boom)
        reader_service.get_reader_page(did, page=1)  # must not raise

    def test_uses_only_already_cached_definitions_matching_the_drama_language(
            self, isolated_db, monkeypatch):
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D", source_language="ja")
        isolated_db.save_lines(did, _lines(2, zh="こんにちは"))
        isolated_db.save_vocab_lookup(did, "こんにちは", "konnichiwa", ["hello"], "ja")
        # A cached lookup from a different language must not leak in.
        isolated_db.save_vocab_lookup(did, "你好", "nihao", ["hello (zh)"], "zh")
        reader_service.get_reader_page(did, page=1)
        defs = calls[0]["definitions"]
        assert "こんにちは" in defs and defs["こんにちは"]["reading"] == "konnichiwa"
        assert "你好" not in defs

    def test_no_cached_definitions_passes_an_empty_dict(self, isolated_db, monkeypatch):
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(3))
        reader_service.get_reader_page(did, page=1)
        assert calls[0]["definitions"] == {}

    def test_appearance_options_pass_through(self, isolated_db, monkeypatch):
        calls = _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(2))
        reader_service.get_reader_page(did, page=1, theme="dark", font_size=30,
                                       line_height=3.0, max_width=900, font="serif")
        assert calls[0]["theme"] == "dark"
        assert calls[0]["font_size"] == 30
        assert calls[0]["line_height"] == 3.0
        assert calls[0]["max_width"] == 900
        assert calls[0]["font"] == "serif"
        assert calls[0]["audio_data_uri"] is None


class TestGetReaderPageRealRender:
    """One true end-to-end check against the real renderer -- skips
    cleanly if jieba isn't installed, per this project's own
    optional-dependency test rule."""

    def test_renders_real_html_with_translation_text(self, isolated_db):
        pytest.importorskip("jieba")
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, _lines(3))
        result = reader_service.get_reader_page(did, page=1)
        assert "<!DOCTYPE html>" in result["html"]
        assert "Hello 0" in result["html"]

    def test_renders_without_the_word_splitter(self, isolated_db, monkeypatch):
        # CI installs requirements-core only (no jieba/pypinyin): the page
        # must still show every line, unsplit, with a note saying why.
        import segment

        def missing(*a, **k):
            raise ImportError("No module named 'jieba'", name="jieba")
        monkeypatch.setattr(segment, "segment_and_annotate", missing)
        did = _drama(isolated_db, title_en="D")
        lines = _lines(3)
        lines[0].zh = "<b>x</b>"
        isolated_db.save_lines(did, lines)
        html_str = reader_service.get_reader_page(did, page=1)["html"]
        assert html_str.count('class="line-row"') == 3
        assert "Hello 0" in html_str
        assert "&lt;b&gt;x&lt;/b&gt;" in html_str and "<b>x</b>" not in html_str
        assert 'class="segmenter-note"' in html_str and "jieba" in html_str
        assert 'class="word"' not in html_str


# ---------------------------------------------------------------------------
# M4: the rest of the Reader tab's logic, moved here
# ---------------------------------------------------------------------------

import os  # noqa: E402

from lib.errors import (DependencyUnavailableError,  # noqa: E402
                                      ServiceError)


class TestCaptionTracks:
    """Moved from tests/test_reader_tab.py with the function (assertions
    unchanged): CC tracks only for languages that actually have text."""

    def test_both_sides_filled_gives_three_tracks(self):
        lines = [Line(idx=0, start=0.0, end=1.0, zh="你好", en="Hello")]
        tracks = reader_service.caption_tracks(lines)
        assert list(tracks) == ["Source", "English", "Bilingual"]
        assert "你好" in tracks["Source"] and "Hello" not in tracks["Source"]
        assert "Hello" in tracks["English"]
        assert "Hello\n你好" in tracks["Bilingual"]

    def test_untranslated_drama_gets_source_only(self):
        lines = [Line(idx=0, start=0.0, end=1.0, zh="你好", en=""),
                 Line(idx=1, start=1.0, end=2.0, zh="再见", en="   ")]
        assert list(reader_service.caption_tracks(lines)) == ["Source"]

    def test_no_text_at_all_gives_no_tracks(self):
        assert reader_service.caption_tracks([Line(idx=0, start=0.0, end=1.0, zh=" ", en="")]) == {}

    def test_get_caption_tracks_by_drama(self, isolated_db):
        did = _drama(isolated_db)
        isolated_db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="你好", en="")])
        assert list(reader_service.get_caption_tracks(did)["tracks"]) == ["Source"]


class TestOwnership:
    """Every public function 404s on an unknown drama."""

    @pytest.mark.parametrize("call", [
        lambda: reader_service.get_caption_tracks(999),
        lambda: reader_service.get_media_availability(999),
        lambda: reader_service.get_reading_overview(999),
        lambda: reader_service.save_reading_position(999, 1),
        lambda: reader_service.get_notes(999),
        lambda: reader_service.save_notes(999, "x"),
        lambda: reader_service.lookup_page_definitions(999, 1),
        lambda: reader_service.list_vocab(999),
        lambda: reader_service.set_rich_export(999, ["x"]),
        lambda: reader_service.export_vocab_csv(999),
        lambda: reader_service.export_vocab_apkg(999),
        lambda: reader_service.who_is_character(999, "A"),
        lambda: reader_service.explain_reference(999, "A"),
        lambda: reader_service.recap(999, 1),
        lambda: reader_service.relationship_map(999),
        lambda: reader_service.list_wiki(999),
        lambda: reader_service.update_wiki(999),
        lambda: reader_service.clear_wiki(999),
        lambda: reader_service.export_wiki_markdown(999),
        lambda: reader_service.ask_about_drama(999, "Q?"),
    ])
    def test_unknown_drama_is_not_found(self, isolated_db, call):
        with pytest.raises(NotFoundError):
            call()

    def test_bad_id_is_invalid(self, isolated_db):
        with pytest.raises(InvalidInputError):
            reader_service.get_notes(0)

    def test_cannot_queue_another_dramas_word(self, isolated_db):
        a, b = _drama(isolated_db), _drama(isolated_db)
        isolated_db.save_vocab_lookup(b, "猫", "māo", ["cat"], "zh", 0)
        with pytest.raises(NotFoundError):
            reader_service.set_rich_export(a, ["猫"])
        assert isolated_db.list_vocab_lookups(b, rich_only=True) == []

    def test_vocab_and_wiki_are_per_drama(self, isolated_db):
        a, b = _drama(isolated_db), _drama(isolated_db)
        isolated_db.save_vocab_lookup(b, "猫", "māo", ["cat"], "zh", 0)
        isolated_db.upsert_wiki_entry(b, "character", "B-only")
        assert reader_service.list_vocab(a)["words"] == []
        assert reader_service.list_wiki(a)["entries"] == []
        reader_service.clear_wiki(a, confirm=True)
        assert len(isolated_db.list_wiki_entries(b)) == 1


class TestMedia:
    def _media(self, db, did, name, data=b"\x00" * 16):
        d = db.drama_dir(did)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)

    def test_video_preferred_and_no_paths_returned(self, isolated_db):
        did = _drama(isolated_db, source_video_filename="v.mp4", audio_filename="a.wav")
        isolated_db.save_lines(did, _lines(1))
        self._media(isolated_db, did, "v.mp4")
        self._media(isolated_db, did, "a.wav")
        self._media(isolated_db, did, "narration_track.wav")
        info = reader_service.get_media_availability(did)
        assert info["original"] == "video" and info["narration"] is True and "dub" not in info
        assert info["captions_overlay"] is True
        assert os.sep not in repr(info)
        kind, path = reader_service._media_paths(did, isolated_db.get_drama(did))["original"]
        assert kind == "video" and path.endswith("v.mp4")

    def test_old_dub_track_plays_as_narration_until_a_narration_track_exists(self, isolated_db):
        did = _drama(isolated_db, audio_filename="a.wav")
        isolated_db.save_lines(did, _lines(1))
        self._media(isolated_db, did, "a.wav")
        self._media(isolated_db, did, "dub_track.wav")
        assert reader_service.get_media_availability(did)["narration"] is True
        assert reader_service._media_paths(did, isolated_db.get_drama(did))["narration"][1].endswith("dub_track.wav")
        self._media(isolated_db, did, "narration_track.wav")
        assert reader_service._media_paths(did, isolated_db.get_drama(did))["narration"][1].endswith("narration_track.wav")

    def test_a_flac_narration_track_plays_and_wins_over_a_wav(self, isolated_db):
        did = _drama(isolated_db, audio_filename="a.wav")
        isolated_db.save_lines(did, _lines(1))
        self._media(isolated_db, did, "a.wav")
        self._media(isolated_db, did, "narration_track.wav")
        self._media(isolated_db, did, "narration_track.flac")
        assert reader_service.get_media_availability(did)["narration"] is True
        assert reader_service._media_paths(did, isolated_db.get_drama(did))["narration"][1].endswith("narration_track.flac")

    def test_audio_only_has_no_overlay_and_a_missing_file_is_not_offered(self, isolated_db):
        did = _drama(isolated_db, audio_filename="a.wav", source_video_filename="gone.mp4")
        isolated_db.save_lines(did, _lines(1))
        self._media(isolated_db, did, "a.wav")
        info = reader_service.get_media_availability(did)
        assert info["original"] == "audio" and info["captions_overlay"] is False
        assert "narration" not in reader_service._media_paths(did, isolated_db.get_drama(did))


class TestProgressNotes:
    def test_progress_round_trip(self, isolated_db):
        did = _drama(isolated_db)
        isolated_db.save_lines(did, _lines(50))
        saved = reader_service.save_reading_position(did, page=2, chapter_size=20)
        assert saved["last_line_idx"] == 39 and saved["percent_complete"] == 80.0
        ov = reader_service.get_reading_overview(did)
        assert ov["last_page"] == 2 and ov["percent_complete"] == 80.0 and ov["line_count"] == 50
        with pytest.raises(InvalidInputError):
            reader_service.save_reading_position(did, page=4, chapter_size=20)

    def test_progress_and_overview_never_load_every_line(self, isolated_db, monkeypatch):
        did = _drama(isolated_db, media_type="audio_drama")
        isolated_db.save_lines(did, [Line(idx=i, start=60.0 * i, end=60.0 * (i + 1), zh="你", en="hi")
                                     for i in range(45)])

        def boom(*a, **k):
            raise AssertionError("loaded the whole title")
        monkeypatch.setattr(isolated_db, "load_lines", boom)
        saved = reader_service.save_reading_position(did, page=3, chapter_size=20)
        assert saved["last_line_idx"] == 44 and saved["percent_complete"] == 100.0
        ov = reader_service.get_reading_overview(did)
        assert ov["line_count"] == 45 and ov["length_display"] == "45m" and ov["last_page"] == 3

    def test_a_text_titles_length_counts_the_english_words(self, isolated_db):
        did = _drama(isolated_db, media_type="novel")
        isolated_db.save_lines(did, [Line(idx=i, start=0.0, end=0.0, zh="你", en="one two  three\nfour" if i else "")
                                     for i in range(111)])
        assert reader_service.get_reading_overview(did)["length_display"] == "2m"   # 440 words at 220 wpm
        empty = _drama(isolated_db)
        assert reader_service.get_reading_overview(empty)["line_count"] == 0

    def test_a_narrated_texts_length_is_its_narration_track(self, isolated_db, monkeypatch):
        import media_inspect
        did = _drama(isolated_db, media_type="novel")
        isolated_db.save_lines(did, [Line(idx=0, start=0.0, end=0.0, zh="你", en="one two")])
        os.makedirs(isolated_db.drama_dir(did), exist_ok=True)
        track = os.path.join(isolated_db.drama_dir(did), "narration_track.flac")
        with open(track, "wb") as f:
            f.write(b"\x00" * 16)
        lengths = {os.path.realpath(track): 3 * 3600 + 20 * 60}
        monkeypatch.setattr(media_inspect, "duration_seconds", lambda path, **kw: lengths.get(os.path.realpath(path)))
        assert reader_service.get_reading_overview(did)["length_display"] == "3h 20m"
        with open(track, "ab") as f:   # a rebuilt track is probed again
            f.write(b"\x00")
        lengths.clear()   # unreadable: back to the reading time
        assert reader_service.get_reading_overview(did)["length_display"] == "under a minute"

    def test_a_timed_titles_length_never_probes_its_narration(self, isolated_db, monkeypatch):
        import media_inspect
        did = _drama(isolated_db, media_type="audio_drama")
        isolated_db.save_lines(did, [Line(idx=0, start=0.0, end=120.0, zh="你", en="hi")])
        os.makedirs(isolated_db.drama_dir(did), exist_ok=True)
        with open(os.path.join(isolated_db.drama_dir(did), "dub_track.wav"), "wb") as f:
            f.write(b"\x00" * 16)

        def probe(*a, **k):
            raise AssertionError("probed")
        monkeypatch.setattr(media_inspect, "duration_seconds", probe)
        assert reader_service.get_reading_overview(did)["length_display"] == "2m"

    def test_notes_round_trip_and_validation(self, isolated_db):
        did = _drama(isolated_db)
        assert reader_service.get_notes(did)["notes"] == ""
        reader_service.save_notes(did, "remember X")
        assert reader_service.get_notes(did)["notes"] == "remember X"
        with pytest.raises(InvalidInputError):
            reader_service.save_notes(did, "x" * (reader_service.MAX_NOTES_CHARS + 1))


class _FakeEngine:
    supports_reference = True
    model = "fake"


def _fake_engine(monkeypatch):
    from services import translate_service
    from engine_backends import engine_registry
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: _FakeEngine())


_EVIL = '</script><img src=x onerror=alert(1)>"'


def _evil_page(monkeypatch):
    from novel import reader
    import segment
    monkeypatch.setattr(segment, "segment_and_annotate",
                        lambda text, lang, *a, **k: [(_EVIL, _EVIL)])
    ln = Line(idx=0, start=0.0, end=1.0, zh=_EVIL, en=_EVIL)
    defs = {_EVIL: {"reading": _EVIL, "definitions": [_EVIL, "a b c  &"]}}
    return reader.build_reader_html([ln], "zh", defs)


class TestReaderHtmlEscaping:
    """B-30: LLM-sourced words/readings/definitions must not inject HTML."""

    def test_no_raw_script_close_or_tag(self, monkeypatch):
        page = _evil_page(monkeypatch)
        assert page.count("</script>") == 1  # only the page's own closing tag
        assert "<img" not in page
        assert " " not in page and " " not in page

    def test_defs_json_round_trips(self, monkeypatch):
        import json
        import re
        page = _evil_page(monkeypatch)
        m = re.search(r"const DEFS = (.*?);\n", page)
        raw = m.group(1)
        assert "&" not in raw and "\\u0026" in raw and "\\u2028" in raw
        entry = json.loads(raw)[_EVIL]
        assert entry["reading"] == _EVIL
        assert entry["definitions"][1] == "a b c  &"

    def test_data_word_attribute_quoted(self, monkeypatch):
        import html
        page = _evil_page(monkeypatch)
        assert f'data-word="{html.escape(_EVIL, quote=True)}"' in page

    def test_popup_uses_text_nodes_and_csp(self, monkeypatch):
        page = _evil_page(monkeypatch)
        assert "innerHTML" not in page
        assert 'http-equiv="Content-Security-Policy"' in page

    def test_browser_shows_literal_text(self, monkeypatch, tmp_path):
        sync_api = pytest.importorskip("playwright.sync_api")
        f = tmp_path / "r.html"
        f.write_text(_evil_page(monkeypatch), encoding="utf-8")
        try:
            with sync_api.sync_playwright() as p:
                browser = p.chromium.launch()
                try:
                    pg = browser.new_page()
                    pg.goto(f.as_uri())
                    pg.click("ruby.word")
                    imgs = pg.locator("img").count()
                    text = pg.inner_text("#popup")
                finally:
                    browser.close()
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Chromium not installed")
            raise
        assert imgs == 0
        assert _EVIL in text


class TestReaderHtmlLongLine:
    def test_a_200kb_line_renders_unannotated_in_seconds(self):
        import time
        pytest.importorskip("jieba")
        pytest.importorskip("pypinyin")
        from novel import reader
        text = "我今天早上很早就起床了然后去公园跑步" * 11_000
        assert len(text) > 190_000
        started = time.monotonic()
        page = reader.build_reader_html(
            [Line(idx=0, start=0.0, end=1.0, zh=text, en="e"),
             Line(idx=1, start=1.0, end=2.0, zh="你好", en="hi")], "zh", {})
        assert time.monotonic() - started < 2
        assert text in page                     # shown whole, just not split into words
        assert page.count('class="word"') == 1  # only the short line is annotated
        assert len(page) < 1_000_000

    def test_lines_past_the_page_total_are_plain_so_a_page_stays_bounded(self, monkeypatch):
        from novel import reader
        import segment
        monkeypatch.setattr(segment, "segment_and_annotate", lambda t, lang, *a, **k: [("词", "ci")])
        size = reader.MAX_ANNOTATED_LINE_CHARS
        count = reader.MAX_ANNOTATED_PAGE_CHARS // size + 3
        lines = [Line(idx=i, start=0.0, end=1.0, zh="词" * size, en="") for i in range(count)]
        page = reader.build_reader_html(lines, "zh", {})
        assert page.count('class="word"') == reader.MAX_ANNOTATED_PAGE_CHARS // size

    def test_a_line_just_under_the_cap_is_still_annotated(self, monkeypatch):
        from novel import reader
        import segment
        monkeypatch.setattr(segment, "segment_and_annotate", lambda t, lang, *a, **k: [("词", "ci")])
        text = "词" * reader.MAX_ANNOTATED_LINE_CHARS
        page = reader.build_reader_html([Line(idx=0, start=0.0, end=1.0, zh=text, en="")], "zh", {})
        assert page.count('class="word"') == 1


class TestLookupDefinitions:
    def _setup(self, isolated_db, monkeypatch, lang="zh"):
        from novel import dictionary
        import segment
        monkeypatch.setattr(segment, "segment_and_annotate",
                            lambda text, language, chinese_script="simplified":
                            [(w, "") for w in text.split(" ")])
        monkeypatch.setattr(dictionary, "lookup_cedict",
                            lambda w: {"word": w, "pinyin": "māo", "definitions": ["cat"]}
                            if w == "猫" else None)
        did = _drama(isolated_db, source_language=lang)
        isolated_db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="猫 狗 鸟", en="")])
        return did

    def test_local_only_by_default_and_saves_vocab(self, isolated_db, monkeypatch):
        did = self._setup(isolated_db, monkeypatch)
        from engine_backends import llm_tasks
        monkeypatch.setattr(llm_tasks, "call_llm_json",
                            lambda *a, **k: pytest.fail("no paid call without use_llm"))
        out = reader_service.lookup_page_definitions(did, 1)
        assert out["definitions"] == {"猫": {"reading": "māo", "definitions": ["cat"]}}
        assert [r["word"] for r in isolated_db.list_vocab_lookups(did)] == ["猫"]

    def test_saved_lookup_records_the_line_id(self, isolated_db, monkeypatch):
        did = self._setup(isolated_db, monkeypatch)
        reader_service.lookup_page_definitions(did, 1)
        line = isolated_db.load_lines(did)[0]
        assert isolated_db.list_vocab_lookups(did)[0]["first_seen_line_id"] == line["id"]

    def test_llm_fallback_matches_by_id_not_position(self, isolated_db, monkeypatch):
        did = self._setup(isolated_db, monkeypatch)
        _fake_engine(monkeypatch)
        from engine_backends import llm_tasks
        # Reordered, and word 1 missing: 鸟 (id 2) must get "bird", 狗 nothing.
        monkeypatch.setattr(llm_tasks, "call_llm_json", lambda *a, **k:
                            '{"2": {"reading": "niǎo", "definitions": ["bird"]}}')
        out = reader_service.lookup_page_definitions(did, 1, use_llm=True)
        assert out["definitions"]["鸟"] == {"reading": "niǎo", "definitions": ["bird"]}
        assert "狗" not in out["definitions"]

    def test_a_word_saved_earlier_is_not_paid_for_again(self, isolated_db, monkeypatch):
        did = self._setup(isolated_db, monkeypatch)
        _fake_engine(monkeypatch)
        from engine_backends import llm_tasks
        prompts = []
        monkeypatch.setattr(llm_tasks, "call_llm_json", lambda engine, prompt, **k: prompts.append(prompt)
                            or '{"1": {"reading": "r", "definitions": ["d"]}, "2": {"reading": "r", "definitions": ["d"]}}')
        first = reader_service.lookup_page_definitions(did, 1, use_llm=True)
        again = reader_service.lookup_page_definitions(did, 1, use_llm=True)
        assert len(prompts) == 1 and again["definitions"] == first["definitions"]

    def test_llm_requested_without_key_is_dependency_error(self, isolated_db, monkeypatch):
        did = self._setup(isolated_db, monkeypatch)
        from services import translate_service
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: None)
        with pytest.raises(DependencyUnavailableError):
            reader_service.lookup_page_definitions(did, 1, use_llm=True)

    def test_engine_error_is_redacted(self, isolated_db, monkeypatch):
        did = self._setup(isolated_db, monkeypatch)
        _fake_engine(monkeypatch)
        from engine_backends import llm_tasks
        secret = "sk-ant-api03-" + "A" * 40

        def boom(*a, **k):
            raise RuntimeError(f"bad key {secret}")
        monkeypatch.setattr(llm_tasks, "call_llm_json", boom)
        with pytest.raises(ServiceError) as ei:
            reader_service.lookup_page_definitions(did, 1, use_llm=True)
        assert secret not in ei.value.message


class TestVocabExport:
    def _vocab(self, db):
        did = _drama(db, title_en="My/Drama")
        db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="我有一只猫", en="I have a cat")])
        db.save_vocab_lookup(did, "猫", "māo", ["cat", "feline"], "zh", 0)
        db.save_vocab_lookup(did, "有", "yǒu", ["to have"], "zh", 0)
        return did

    def test_csv(self, isolated_db):
        did = self._vocab(isolated_db)
        out = reader_service.export_vocab_csv(did)
        assert out["filename"] == "My_Drama.csv"
        assert "猫 (māo),cat; feline" in out["content"]

    def test_empty_vocab_is_not_found(self, isolated_db):
        did = _drama(isolated_db)
        with pytest.raises(NotFoundError):
            reader_service.export_vocab_csv(did)
        with pytest.raises(NotFoundError):
            reader_service.export_vocab_apkg(did, rich=True)

    def test_rich_queue(self, isolated_db):
        did = self._vocab(isolated_db)
        r = reader_service.set_rich_export(did, ["猫", "猫"])
        assert r["updated"] == 1 and r["rich_count"] == 1
        words = reader_service.list_vocab(did, rich_only=True)["words"]
        assert [w["word"] for w in words] == ["猫"] and words[0]["export_rich"] is True
        with pytest.raises(InvalidInputError):
            reader_service.set_rich_export(did, [])

    def _notes(self, content: bytes, tmp_path):
        import sqlite3
        import zipfile
        p = tmp_path / "deck.apkg"
        p.write_bytes(content)
        with zipfile.ZipFile(p) as z:
            z.extract("collection.anki2", tmp_path)
        conn = sqlite3.connect(tmp_path / "collection.anki2")
        try:
            return [r[0].split("\x1f") for r in conn.execute("SELECT flds FROM notes")]
        finally:
            conn.close()

    def test_apkg_content(self, isolated_db, tmp_path):
        pytest.importorskip("genanki")
        did = self._vocab(isolated_db)
        out = reader_service.export_vocab_apkg(did)
        assert out["filename"] == "vocab.apkg" and isinstance(out["content"], bytes)
        notes = self._notes(out["content"], tmp_path)
        assert sorted(notes) == sorted([["猫 (māo)", "cat; feline"], ["有 (yǒu)", "to have"]])
        assert not os.path.exists(os.path.join(isolated_db.drama_dir(did), "vocab.apkg"))

    def test_rich_apkg_content_text_only_without_audio(self, isolated_db, tmp_path):
        pytest.importorskip("genanki")
        did = self._vocab(isolated_db)
        reader_service.set_rich_export(did, ["猫"])
        out = reader_service.export_vocab_apkg(did, rich=True)
        assert out["filename"] == "vocab_sentence.apkg"
        [[sentence, back]] = self._notes(out["content"], tmp_path)
        assert sentence == "我有一只猫"
        assert "I have a cat" in back and "猫 (māo)" in back and "[sound:" not in sentence

    def test_apkg_without_genanki_is_dependency_error(self, isolated_db, monkeypatch):
        did = self._vocab(isolated_db)
        from novel import vocab_export

        def missing(*a, **k):
            raise ImportError("genanki")
        monkeypatch.setattr(vocab_export, "export_vocab_apkg", missing)
        with pytest.raises(DependencyUnavailableError):
            reader_service.export_vocab_apkg(did)


class TestStoryWikiQa:
    def _drama_lines(self, db, n=10):
        did = _drama(db, title_en="Story")
        db.save_lines(did, _lines(n))
        return did

    def test_story_tools_are_spoiler_scoped(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        _fake_engine(monkeypatch)
        from story import story_context
        seen = {}
        monkeypatch.setattr(story_context, "who_is_character",
                            lambda name, lines, meta, eng: seen.setdefault("n", len(lines)) and "A hero")
        out = reader_service.who_is_character(did, "沈清疑", up_to_line_idx=3)
        assert out["answer"] == "A hero" and seen["n"] == 4
        monkeypatch.setattr(story_context, "explain_reference",
                            lambda p, lines, eng, source_language="zh": f"{p}/{len(lines)}/{source_language}")
        assert reader_service.explain_reference(did, "一石二鸟")["answer"] == "一石二鸟/10/zh"
        with pytest.raises(InvalidInputError):
            reader_service.who_is_character(did, "  ")

    def test_recap_uses_lines_before_the_page(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db, 30)
        _fake_engine(monkeypatch)
        from story import story_context
        monkeypatch.setattr(story_context, "summarize_section",
                            lambda lines, eng, section_label="": f"{len(lines)} {section_label}")
        assert reader_service.recap(did, 2, chapter_size=10)["summary"] == "10 up to page 2"
        assert reader_service.recap(did, 1, chapter_size=10)["summary"] == "10 up to page 1"

    def test_relationship_map(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        _fake_engine(monkeypatch)
        from story import story_context
        monkeypatch.setattr(story_context, "build_relationship_map", lambda lines, eng: {
            "characters": [{"name": "A", "role": "lead", "description": "d"}],
            "relationships": []})
        out = reader_service.relationship_map(did)
        assert out["characters"][0]["name"] == "A" and "A" in out["mermaid"]

    def test_update_wiki_upserts_by_name_and_hides_spoilers(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        _fake_engine(monkeypatch)
        from story import universe_wiki
        calls = {}

        def fake_extract(lines, eng, up_to, meta, existing_entries=None):
            calls["up_to"] = up_to
            return [{"entry_type": "character", "name": "Early", "description": "e",
                     "first_seen_line_idx": 1, "known_through_line_idx": up_to},
                    {"entry_type": "place", "name": "Late", "first_seen_line_idx": 8,
                     "known_through_line_idx": up_to}]
        monkeypatch.setattr(universe_wiki, "extract_wiki_entries", fake_extract)
        assert reader_service.update_wiki(did, up_to_line_idx=500)["updated"] == 2
        assert calls["up_to"] == 9  # clamped to the drama's last line
        shown = reader_service.list_wiki(did, up_to_line_idx=3)["entries"]
        assert [e["name"] for e in shown] == ["Early"]
        md = reader_service.export_wiki_markdown(did, up_to_line_idx=3)
        assert "Early" in md["content"] and "Late" not in md["content"]
        assert "Built from lines 1–4." in md["content"]
        with pytest.raises(InvalidInputError):
            reader_service.list_wiki(did, entry_type="spaceship")
        reader_service.clear_wiki(did, confirm=True)
        assert reader_service.list_wiki(did)["entries"] == []

    def test_update_wiki_records_the_first_seen_line_id(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        _fake_engine(monkeypatch)
        from story import universe_wiki
        monkeypatch.setattr(universe_wiki, "extract_wiki_entries", lambda *a, **k: [
            {"entry_type": "character", "name": "Early", "first_seen_line_idx": 4,
             "known_through_line_idx": 9}])
        reader_service.update_wiki(did)
        row = isolated_db.list_wiki_entries(did)[0]
        assert row["first_seen_line_id"] == isolated_db.load_lines(did)[4]["id"]

    def test_qa_passes_history_and_validates(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        _fake_engine(monkeypatch)
        from story import qa
        got = {}

        def fake(q, lines, meta, eng, chat_history=None, usage_cb=None):
            got.update(q=q, n=len(lines), h=chat_history)
            return "answer"
        monkeypatch.setattr(qa, "ask_about_drama", fake)
        hist = [{"role": "user", "content": "hi", "extra": 1}, {"role": "assistant", "content": "yo"}]
        assert reader_service.ask_about_drama(did, "Who?", hist)["answer"] == "answer"
        assert got["h"] == [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]
        assert got["n"] == 10
        with pytest.raises(InvalidInputError):
            reader_service.ask_about_drama(did, "Who?", [{"role": "system", "content": "x"}])

    def test_an_answer_says_when_only_the_first_lines_were_read(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        _fake_engine(monkeypatch)
        from story import qa, story_context
        monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: "answer")
        monkeypatch.setattr(story_context, "build_relationship_map", lambda *a, **k: {})
        assert reader_service.ask_about_drama(did, "Who?")["first_lines_only"] is None
        assert reader_service.relationship_map(did)["first_lines_only"] is None
        monkeypatch.setattr(qa, "ASK_MAX_LINES", 9)
        monkeypatch.setattr(story_context, "MAP_MAX_LINES", 9)
        assert reader_service.ask_about_drama(did, "Who?")["first_lines_only"] == 9
        assert reader_service.relationship_map(did)["first_lines_only"] == 9
        assert reader_service.relationship_map(did, up_to_line_idx=5)["first_lines_only"] is None

    def test_translation_only_engine_rejected(self, isolated_db, monkeypatch):
        did = self._drama_lines(isolated_db)
        from engine_backends import engine_registry
        name = sorted(engine_registry.TRANSLATION_ONLY_ENGINES)[0]
        from lib.errors import UnsupportedOperationError
        with pytest.raises(UnsupportedOperationError):
            reader_service.ask_about_drama(did, "Q?", engine_name=name)


class TestReviewFixes:
    """One test per review finding on the M4 reader service."""

    def _file(self, db, did, name, data=b"\x00" * 16):
        d = db.drama_dir(did)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)
        return os.path.join(d, name)

    @pytest.mark.symlinks
    def test_media_confined_to_drama_folder(self, isolated_db, tmp_path):
        did = _drama(isolated_db, audio_filename="..", source_video_filename="../x.mp4")
        os.makedirs(isolated_db.drama_dir(did), exist_ok=True)
        outside = tmp_path / "secret.wav"
        outside.write_bytes(b"\x00" * 16)
        os.symlink(str(outside), os.path.join(isolated_db.drama_dir(did), "dub_track.wav"))
        os.makedirs(os.path.join(isolated_db.drama_dir(did), "narration_track.wav"))
        assert reader_service._media_paths(did, isolated_db.get_drama(did)) == {}
        info = reader_service.get_media_availability(did)
        assert info["original"] is None and not info["narration"]

    @pytest.mark.symlinks
    def test_media_extension_whitelist_and_no_symlinked_original(self, isolated_db):
        did = _drama(isolated_db, audio_filename="a.txt")
        self._file(isolated_db, did, "a.txt")
        assert "original" not in reader_service._media_paths(did, isolated_db.get_drama(did))
        did2 = _drama(isolated_db, audio_filename="a.wav")
        real = self._file(isolated_db, did2, "real.wav")
        os.symlink(real, os.path.join(isolated_db.drama_dir(did2), "a.wav"))
        assert "original" not in reader_service._media_paths(did2, isolated_db.get_drama(did2))

    def test_clear_wiki_requires_confirm(self, isolated_db):
        did = _drama(isolated_db)
        isolated_db.upsert_wiki_entry(did, "character", "A")
        with pytest.raises(InvalidInputError):
            reader_service.clear_wiki(did)
        with pytest.raises(InvalidInputError):
            reader_service.clear_wiki(did, confirm="yes")
        assert len(isolated_db.list_wiki_entries(did)) == 1
        reader_service.clear_wiki(did, confirm=True)
        assert isolated_db.list_wiki_entries(did) == []

    def test_oversized_id_is_invalid(self, isolated_db):
        with pytest.raises(InvalidInputError):
            reader_service.get_notes(2**63)
        with pytest.raises(InvalidInputError):
            reader_service.get_reader_page(2**63)

    def test_local_oserror_is_fixed_message(self):
        from lib.errors import ServiceError

        def boom():
            raise OSError("/home/someone/.cache/cedict.txt: permission denied")
        with pytest.raises(ServiceError) as ei:
            reader_service._run_engine(boom)
        assert "/home" not in str(ei.value) and "cedict.txt" not in str(ei.value)

        def boom2():
            raise RuntimeError("failed at /home/someone/secret/dir/file.py")
        with pytest.raises(ServiceError) as ei:
            reader_service._run_engine(boom2)
        assert "/home/someone" not in str(ei.value)

    def test_chat_history_and_model_caps(self, isolated_db, monkeypatch):
        did = _drama(isolated_db)
        isolated_db.save_lines(did, _lines(3))
        _fake_engine(monkeypatch)
        too_long_turn = [{"role": "user", "content": "x" * 20_001}]
        too_much_total = [{"role": "user", "content": "x" * 19_000}] * 6
        for hist in (too_long_turn, too_much_total, [{"role": "user", "content": "x"}] * 41):
            with pytest.raises(InvalidInputError):
                reader_service.ask_about_drama(did, "Q?", hist)
        for model in ("m" * 101, "bad model", "bad\x00", ""):
            with pytest.raises(InvalidInputError):
                reader_service.ask_about_drama(did, "Q?", model=model)

    def test_spoiler_none_means_whole_drama(self):
        scoped, limit = reader_service._scope(_lines(5), None)
        assert len(scoped) == 5 and limit == 4
        assert "None means NO" in reader_service._scope.__doc__
        assert "must pass that boundary" in reader_service.__doc__

    def test_filename_is_ascii(self, isolated_db):
        for title, want in (("我的剧", "vocab.csv"), ("Café 猫/Drama", "Caf_ _Drama.csv")):
            did = _drama(isolated_db, title_en=title)
            isolated_db.save_vocab_lookup(did, "猫", "māo", ["cat"], "zh", 0)
            name = reader_service.export_vocab_csv(did)["filename"]
            name.encode("latin-1")
            assert name.isascii() and name == want


def test_a_longest_annotated_line_is_segmented_in_bounded_chunks_with_the_same_text(
        monkeypatch):
    import re
    from novel import reader
    import segment
    pytest.importorskip("jieba")
    pytest.importorskip("pypinyin")
    segment.segment_zh("你好")  # loads the dictionaries
    cut_sizes = []
    real_cut = segment._jieba.cut
    monkeypatch.setattr(segment._jieba, "cut",
                        lambda chunk, *a, **kw: (cut_sizes.append(len(chunk)),
                                                 real_cut(chunk, *a, **kw))[1])
    text = "很" * reader.MAX_ANNOTATED_LINE_CHARS   # the longest line still annotated
    line = Line(idx=0, start=0.0, end=1.0, zh=text, en="")
    out = reader.build_reader_html([line], "zh", {})
    # Segmenting cost grows with the size of the text handed to jieba at once,
    # so the proof of "quick" is that no call sees more than one chunk and the
    # whole text is covered by about len/chunk calls, not by one huge one.
    assert max(cut_sizes) <= segment.MAX_SEGMENT_CHARS
    assert sum(cut_sizes) == len(text)
    assert len(cut_sizes) <= len(text) // (segment.MAX_SEGMENT_CHARS // 2)
    shown = "".join(re.findall(r'data-word="([^"]*)"', out))
    assert shown == text


# -- pages follow chapters ----------------------------------------------------

def _chaptered_novel(db, chapter_paragraphs):
    """A narrated novel: per chapter a heading line, then paragraphs of 1-3 lines each.
    Returns (drama id, chapter start positions, the positions that end a paragraph)."""
    from novel import novel_text
    did = _drama(db, title_en="N", content_mode="novel_narration")
    lines, source, heads, ends = [], [], [], set()
    for c, shapes in enumerate(chapter_paragraphs, 1):
        heads.append(len(lines))
        ends.add(len(lines))
        lines.append(f"第{c}章 标题")
        source.append(f"第{c}章 标题")
        for p, parts in enumerate(shapes):
            pieces = [f"第{c}章{p}段{k}句。" for k in range(parts)]
            lines += pieces
            ends.add(len(lines) - 1)
            source.append("".join(pieces))
    db.save_lines(did, [Line(idx=i, start=float(i), end=float(i + 1), zh=t, en=f"E{i}")
                        for i, t in enumerate(lines)])
    with open(os.path.join(db.drama_dir(did), novel_text.NOVEL_SOURCE_FILENAME), "w", encoding="utf-8") as f:
        f.write("\n".join(source))
    return did, heads, ends, len(lines)


class TestChapterPages:
    # Uneven chapters; chapter 2's paragraphs of 3 lines straddle every multiple of 20.
    SHAPES = [[1] * 7, [3] * 15, [1, 2] * 4, [2] * 30, [1] * 3]

    def test_every_chapter_opens_a_page_and_no_page_ends_inside_a_paragraph(self, isolated_db, monkeypatch):
        _stub_render(monkeypatch)
        did, heads, ends, total = _chaptered_novel(isolated_db, self.SHAPES)
        starts = reader_service.get_reader_page(did, page=1, chapter_size=20)["page_starts"]
        assert set(heads) <= set(starts)
        bounds = starts + [total]
        assert all(0 < b - a <= 20 for a, b in zip(bounds, bounds[1:]))
        assert all(b - 1 in ends for b in bounds[1:])
        # A fixed 20-line page would have opened chapter 2 mid-page.
        assert heads[1] % 20 != 0

    def test_a_page_shows_only_its_own_lines_and_line_finds_its_page(self, isolated_db, monkeypatch):
        calls = _stub_render(monkeypatch)
        did, heads, _ends, total = _chaptered_novel(isolated_db, self.SHAPES)
        r = reader_service.get_reader_page(did, line=heads[3], chapter_size=20)
        starts = r["page_starts"]
        assert starts[r["page"] - 1] == heads[3]
        assert calls[-1]["lines"][0].zh == "第4章 标题"
        assert r["page_count"] == len(starts)
        last = reader_service.get_reader_page(did, line=10_000, chapter_size=20)
        assert last["page"] == len(starts)

    def test_saved_position_is_the_pages_last_line(self, isolated_db, monkeypatch):
        _stub_render(monkeypatch)
        did, heads, _ends, _total = _chaptered_novel(isolated_db, self.SHAPES)
        starts = reader_service.get_reader_page(did, page=1, chapter_size=20)["page_starts"]
        page = starts.index(heads[2])
        saved = reader_service.save_reading_position(did, page, chapter_size=20)
        assert saved["last_line_idx"] == heads[2] - 1
        # Resuming by that line lands on the same page whatever the old page number meant.
        assert reader_service.get_reader_page(did, line=saved["last_line_idx"], chapter_size=20)["page"] == page

    def test_a_subtitle_title_keeps_fixed_pages(self, isolated_db, monkeypatch):
        _stub_render(monkeypatch)
        did = _drama(isolated_db, title_en="D")
        isolated_db.save_lines(did, [Line(idx=i, start=float(i), end=float(i + 1), zh="第1章 x" if i == 5 else "你好",
                                          en="x") for i in range(45)])
        assert reader_service.get_reader_page(did, page=1, chapter_size=20)["page_starts"] == [0, 20, 40]


def test_the_page_plan_is_rebuilt_when_the_saved_chapters_change(isolated_db, monkeypatch):
    """The saved chapters can change (a chapter list re-imported) while every line stays
    as it was; the cached plan must not outlive them."""
    from services import novel_line_chapters_service as chapters
    _stub_render(monkeypatch)
    did, _heads, _ends, _total = _chaptered_novel(isolated_db, TestChapterPages.SHAPES)
    stamp, found = ["a"], [[0, 10]]
    monkeypatch.setattr(chapters, "chapters_stamp", lambda _d: tuple(stamp))
    monkeypatch.setattr(chapters, "start_positions", lambda _d, _t: list(found[0]))
    first = reader_service.get_reader_page(did, page=1, chapter_size=20)["page_starts"]
    found[0] = [0, 5]
    assert reader_service.get_reader_page(did, page=1, chapter_size=20)["page_starts"] == first
    stamp[0] = "b"
    assert 5 in reader_service.get_reader_page(did, page=1, chapter_size=20)["page_starts"]


def test_two_page_sizes_on_one_title_each_keep_their_plan(isolated_db, monkeypatch):
    _stub_render(monkeypatch)
    monkeypatch.setattr(reader_service, "_PAGE_PLANS", {})
    monkeypatch.setattr(reader_service, "_PARAGRAPH_ENDS", {})
    did, _heads, _ends, _total = _chaptered_novel(isolated_db, TestChapterPages.SHAPES)
    loads = []
    real = isolated_db.load_line_texts
    monkeypatch.setattr(isolated_db, "load_line_texts", lambda d: loads.append(d) or real(d))
    for size in (20, 40, 20, 40):
        reader_service.page_plan(did, isolated_db.get_drama(did), size, _total)
    # Built once per size; the narration's paragraph ends load the texts once more.
    assert len(loads) == 3


def test_one_page_turn_reads_the_line_text_once(isolated_db, monkeypatch):
    """A turn is the counts, the document, then the saved position; the text scan that
    keys the cached plan is most of a turn on a long novel, so the three share it. A
    document asked for on its own (as after an edit) scans again."""
    _stub_render(monkeypatch)
    monkeypatch.setattr(reader_service, "_TURN_STAMPS", {})
    did, _heads, _ends, _total = _chaptered_novel(isolated_db, TestChapterPages.SHAPES)
    scans = []
    real = isolated_db.line_text_stamp
    monkeypatch.setattr(isolated_db, "line_text_stamp", lambda d: scans.append(d) or real(d))
    reader_service.get_reader_page(did, page=2, chapter_size=20, include_html=False)
    reader_service.get_reader_page(did, page=2, chapter_size=20)
    reader_service.save_reading_position(did, 2, chapter_size=20)
    assert len(scans) == 1
    reader_service.get_reader_page(did, page=3, chapter_size=20)
    assert len(scans) == 2


def test_chapters_stamp_follows_the_manifest_file(isolated_db):
    import os
    from services import novel_line_chapters_service as chapters
    from sources import chapter_manifest
    did = _drama(isolated_db, title_en="N")
    before = chapters.chapters_stamp(did)
    path = chapter_manifest.manifest_path(did)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{}")
    assert chapters.chapters_stamp(did) != before


class TestExternalVideo:
    def test_a_sound_only_title_with_a_youtube_id_offers_youtube_and_no_link(self, isolated_db):
        did = _drama(isolated_db, audio_filename="a.wav", external_video_id="abcdefghijk")
        info = reader_service.get_media_availability(did)
        assert info["external_video"] == {"kind": "youtube", "id": "abcdefghijk"}
        assert "youtube.com" not in repr(info)

    def test_its_own_video_file_wins_and_a_bad_id_is_ignored(self, isolated_db, tmp_path):
        did = _drama(isolated_db, source_video_filename="v.mp4", external_video_id="abcdefghijk")
        os.makedirs(isolated_db.drama_dir(did), exist_ok=True)
        with open(os.path.join(isolated_db.drama_dir(did), "v.mp4"), "wb") as f:
            f.write(b"x")
        assert reader_service.get_media_availability(did)["external_video"] is None
        bad = _drama(isolated_db, audio_filename="a.wav", external_video_id="../../etc/passwd")
        assert reader_service.get_media_availability(bad)["external_video"] is None
