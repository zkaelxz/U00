"""Whisper word timings stored per line (lines.word_timings) and used by the
re-split paths. Fake words only: no Whisper, no audio, no GPU."""
import contextlib
import json
import os
import sqlite3
import time

import pytest

import background_jobs
from jobs import job_table
import whisper_models
import segment_splitting
import db
import resegment
import segment
from core import Line
from services import resegmentation_service, resplit_service, restructure_service as svc
from services import review_lines_service

# The owner's case: about 17 s and 56 Chinese characters with no punctuation,
# spoken as four phrases with a real pause between each.
PHRASES = ["我今天早上起来以后先去公园走", "跑了半个小时然后回家洗澡换上", "干净衣服吃了一碗热乎乎面条再",
           "出门坐地铁去公司上班开会了吧"]
TEXT = "".join(PHRASES)
START = 100.0
WORD_S, INNER_GAP, PAUSE = 0.5, 0.05, 0.6


def _owner_words():
    """Two-character words; 0.05 s between words in a phrase, 0.6 s between phrases."""
    words, t = [], START
    for n, phrase in enumerate(PHRASES):
        if n:
            t += PAUSE - INNER_GAP
        for k in range(0, len(phrase), 2):
            words.append({"word": phrase[k:k + 2], "start": round(t, 3),
                          "end": round(t + WORD_S, 3)})
            t += WORD_S + INNER_GAP
    return words


WORDS = _owner_words()
END = WORDS[-1]["end"]


def _phrase_times():
    out, i = [], 0
    for phrase in PHRASES:
        n = len(phrase) // 2
        out.append((WORDS[i]["start"], WORDS[i + n - 1]["end"]))
        i += n
    return out


def _padded_phrase_times():
    """What a word-timed split gives each phrase: the words plus the edge pads an
    unsplit line gets (the pauses are wider than both), bounded by the line's own edges."""
    out = [(a - segment_splitting.WORD_EDGE_PAD_START, b + segment_splitting.WORD_EDGE_PAD_END)
           for a, b in _phrase_times()]
    out[0] = (max(out[0][0], START), out[0][1])
    out[-1] = (out[-1][0], min(out[-1][1], END))
    return out


@pytest.fixture(autouse=True)
def _env(isolated_db, monkeypatch):
    background_jobs.clear_all_jobs()
    monkeypatch.setattr(resegment, "word_boundaries", lambda *a, **k: None)
    yield
    background_jobs.clear_all_jobs()


def _seed(words=True, text=TEXT, extra=()):
    did = db.create_drama(title_zh="D", source_language="zh")
    payload = segment_splitting.encode_line_words(text, WORDS) if words else None
    db.save_lines(did, [Line(idx=0, start=START, end=END, zh=text, speaker="A",
                             word_timings=payload), *extra])
    return did, [r["id"] for r in db.load_lines(did)]


def _stored(did):
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        return [r[0] for r in c.execute(
            "SELECT word_timings FROM lines WHERE drama_id = ? ORDER BY idx, id", (did,))]


def _valid_words(did):
    return [segment_splitting.line_words(ln) for ln in db.load_line_objects(did, with_words=True)]


# ---- encode / decode -----------------------------------------------------------

class TestPayload:
    def test_round_trip_is_offsets_and_ms_not_the_words_again(self):
        payload = segment_splitting.encode_line_words(TEXT, WORDS)
        data = json.loads(payload)
        assert data["h"] == segment_splitting.text_fingerprint(TEXT)
        assert data["w"][0] == [0, 2, 100000, 100500]
        assert PHRASES[0][:2] not in payload
        ln = Line(idx=0, start=START, end=END, zh=TEXT, word_timings=payload)
        assert segment_splitting.line_words(ln) == [{"word": w["word"], "start": w["start"], "end": w["end"]}
                                       for w in WORDS]

    def test_words_that_do_not_spell_the_text_are_not_stored(self):
        assert segment_splitting.encode_line_words(TEXT + "啊", WORDS) is None
        assert segment_splitting.encode_line_words(TEXT, WORDS[:-1]) is None
        assert segment_splitting.encode_line_words(TEXT, []) is None

    def test_any_text_edit_invalidates(self):
        payload = segment_splitting.encode_line_words(TEXT, WORDS)
        for edited in (TEXT[:-1] + "啦", TEXT + " ", "x" + TEXT[1:]):
            assert segment_splitting.line_words(Line(idx=0, start=START, end=END, zh=edited,
                                        word_timings=payload)) is None

    def test_retimed_line_keeps_words_but_unrelated_audio_does_not(self):
        payload = segment_splitting.encode_line_words(TEXT, WORDS)
        assert segment_splitting.line_words(Line(idx=0, start=START + 0.3, end=END - 0.2, zh=TEXT,
                                    word_timings=payload))
        assert segment_splitting.line_words(Line(idx=0, start=500.0, end=520.0, zh=TEXT,
                                    word_timings=payload)) is None

    @pytest.mark.parametrize("bad", ["", "{", "[]", '{"h":"x"}', '{"h":"%s","w":[[0,2]]}',
                                     '{"h":"%s","w":[[2,4,1,2],[0,2,1,2]]}',
                                     '{"h":"%s","w":[[0,999,1,2]]}', '{"h":"%s","w":"no"}'])
    def test_malformed_payloads_are_ignored(self, bad):
        payload = bad.replace("%s", segment_splitting.text_fingerprint(TEXT))
        assert segment_splitting.line_words(Line(idx=0, start=START, end=END, zh=TEXT,
                                    word_timings=payload)) is None

    @pytest.mark.parametrize("last", [
        [54, 56, 10 ** 400, 10 ** 400],  # too big for a float
        [54, 56, 116000, float("inf")],
        [54, 56, float("nan"), 116500],
        [54, 56, 116000.0, 116500.0],
        [54, 56, True, 116500],
        [54, 56, "116000", 116500],
        [54, 56, None, 116500],
        [54.0, 56, 116000, 116500],
        [54, 56, -500, 116500],
        [54, 56, 116500, 116000],  # ends before it starts
        [54, 56, 116000, 10 ** 12],  # past any recording
        [54, 56, 116000, 10 ** 18],
        [-1, 56, 116000, 116500],
        [54, 54, 116000, 116500],
        [54, 10 ** 6, 116000, 116500],
        [54, 56, 116000, 116500, 7, 8],
        [54, 56, 116000, 116500, 101],  # a probability past 100%
        [54, 56, 116000, 116500, -1],
        [54, 56, 116000, 116500, 7.0],
        [54, 56, 116000, 116500, True],
        [54, 56, 116000],
        "\u0000\ud800é字",
        {"0": 1},
    ], ids=lambda w: repr(w)[:32])
    def test_one_crafted_word_spoils_the_payload(self, last):
        rows = json.loads(segment_splitting.encode_line_words(TEXT, WORDS))["w"]
        assert rows[-1][:2] == [54, 56]
        payload = json.dumps({"h": segment_splitting.text_fingerprint(TEXT), "w": rows[:-1] + [last]})
        ln = Line(idx=0, start=START, end=10.0 ** 15, zh=TEXT, word_timings=payload)
        assert segment_splitting.line_words(ln) is None
        assert segment_splitting.line_word_index(ln) is None
        assert resegment.split_times(ln, PHRASES) == resegment.split_times(
            Line(idx=0, start=START, end=10.0 ** 15, zh=TEXT), PHRASES)

    def test_odd_strings_in_the_payload_give_no_words(self):
        for payload in ("[" * 30_000, "\ud800", "é字" * 10, '{"h":"é","w":[]}', "null",
                        "1e999", '"x"',
                        '{"h":%s,"w":[]}' % ("[" * 30_000)):
            assert segment_splitting.line_words(Line(idx=0, start=START, end=END, zh=TEXT,
                                        word_timings=payload)) is None

    def test_a_crafted_backup_row_never_breaks_the_re_split_paths(self):
        did, ids = _seed()
        for payload in ("[" * 30_000, json.dumps({"h": segment_splitting.text_fingerprint(TEXT),
                                                "w": [[0, 2, 10 ** 400, 10 ** 400]]})):
            with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
                c.execute("UPDATE lines SET word_timings = ? WHERE id = ?", (payload, ids[0]))
                c.commit()
            # unusable words fall back to the estimate (an even cut, flagged), never a crash
            assert resplit_service.resplit_long_lines(did, ids, dry_run=True)["split_lines"] <= 1
            assert resegmentation_service.preview_resegmentation(did) is not None

    def test_cap_on_word_count_and_bytes(self):
        text = "字" * (segment_splitting.MAX_STORED_WORDS + 1)
        words = [{"word": "字", "start": k * 0.1, "end": k * 0.1 + 0.05} for k in range(len(text))]
        assert segment_splitting.encode_line_words(text, words) is None
        ok = segment_splitting.encode_line_words(text[:-1], words[:-1])
        assert ok is not None and len(ok) <= segment_splitting.MAX_STORED_WORD_BYTES
        huge = '{"h":"%s","w":[]}' % segment_splitting.text_fingerprint(TEXT) + " " * segment_splitting.MAX_STORED_WORD_BYTES
        assert segment_splitting.line_words(Line(idx=0, start=START, end=END, zh=TEXT,
                                    word_timings=huge)) is None

    def test_a_100k_character_line_never_makes_a_large_row(self, monkeypatch):
        text = "字" * 100_000
        words = [{"word": "字", "start": k * 0.01, "end": k * 0.01 + 0.005}
                 for k in range(len(text))]
        builds = []
        real_build = segment_splitting._WordIndex.build
        monkeypatch.setattr(segment_splitting._WordIndex, "build",
                            staticmethod(lambda *a: builds.append(1) or real_build(*a)))
        # The caps refuse before any per-word work, so the work done is asserted;
        # the wall-clock bounds only catch a runaway and leave room for -n auto.
        t0 = time.monotonic()
        assert segment_splitting.encode_line_words(text, words) is None
        assert builds == [] and time.monotonic() - t0 < 5.0
        did = db.create_drama(title_zh="D")
        db.save_lines(did, [Line(idx=0, start=0.0, end=1000.0, zh=text,
                                 word_timings=segment_splitting.encode_line_words(text, words))])
        assert _stored(did) == [None]
        t0 = time.monotonic()
        r = resplit_service.resplit_long_lines(did, [r["id"] for r in db.load_lines(did)], dry_run=True)
        assert r["split_lines"] <= 1 and builds == [] and time.monotonic() - t0 < 20.0


# ---- storage -----------------------------------------------------------------

class TestStorage:
    def test_list_and_api_never_carry_the_column(self):
        did, ids = _seed()
        assert _stored(did)[0]
        assert "word_timings" not in db.load_lines(did)[0]
        ln = db.load_line_objects(did)[0]
        assert ln.word_timings is None and "word_timings" not in ln.orig
        assert "word_timings" not in review_lines_service.line_dict(
            db.load_line_objects(did, with_words=True)[0])
        assert "word_timings" not in repr(db.load_line_objects(did, with_words=True)[0])
        snap = db.list_line_history(did)
        assert all("word" not in json.dumps(s) for s in snap)

    def test_schemas_have_no_word_field(self):
        import api.schemas as schemas
        import pydantic
        for name in dir(schemas):
            model = getattr(schemas, name)
            if isinstance(model, type) and issubclass(model, pydantic.BaseModel):
                assert not any("word_tim" in f for f in model.model_fields), name

    def test_saves_that_do_not_load_words_never_wipe_them(self):
        did, ids = _seed()
        lines = db.load_line_objects(did)
        lines[0].en, lines[0].speaker = "translated", "B"
        db.save_lines(did, lines)                       # full sync without words loaded
        db.save_lines(did, lines, fields=("en",))
        lines[0].start = START + 0.2                    # a re-time keeps them
        db.save_lines(did, lines, fields=("start",))
        assert _valid_words(did)[0]

    def test_field_scoped_saves_never_write_words(self):
        did, ids = _seed(words=False)
        lines = db.load_line_objects(did)
        lines[0].word_timings, lines[0].en = segment_splitting.encode_line_words(TEXT, WORDS), "x"
        db.save_lines(did, lines, fields=("en",))
        assert _stored(did) == [None]

    def test_text_edit_clears_them_on_every_write_path(self):
        did, ids = _seed()
        lines = db.load_line_objects(did, with_words=True)
        lines[0].zh = TEXT[:-1]
        db.save_lines(did, lines)
        assert _stored(did) == [None] and lines[0].word_timings is None
        db.save_lines(did, lines)                       # a second save can't put them back
        assert _stored(did) == [None]

        did, ids = _seed()
        lines = db.load_line_objects(did)
        lines[0].zh = TEXT[:-1]
        db.save_lines(did, lines, fields=("zh",), only_if_unchanged=True)
        assert _stored(did) == [None]

        did, ids = _seed()
        assert db.update_line_fields_if(did, ids[0], {"zh": "new"}, {"zh": TEXT})
        assert _stored(did) == [None]

    def test_full_sync_without_words_loaded_clears_them_on_a_text_change(self):
        did, ids = _seed()
        lines = db.load_line_objects(did)
        assert lines[0].word_timings is None
        lines[0].zh = TEXT.replace("公园", "公司")
        db.save_lines(did, lines)
        assert _stored(did) == [None]
        assert db.load_lines(did)[0]["zh"] == lines[0].zh

    def test_batch_cas_clears_them_only_when_the_text_changes(self):
        did, ids = _seed()
        assert db.update_lines_fields_if_many(
            did, [(ids[0], {"zh": TEXT, "start": START + 0.1}, {"zh": TEXT})]) == []
        assert _valid_words(did)[0]
        assert db.update_lines_fields_if_many(did, [(ids[0], {"zh": "new"}, {"zh": TEXT})]) == []
        assert _stored(did) == [None]

    def test_cas_writing_the_same_text_or_other_fields_keeps_them(self):
        did, ids = _seed()
        assert db.update_line_fields_if(did, ids[0], {"zh": TEXT}, {"zh": TEXT})
        assert db.update_line_fields_if(did, ids[0], {"start": START + 0.1}, {})
        assert _valid_words(did)[0]

    def test_unchanged_full_sync_does_not_rewrite_them(self, monkeypatch):
        did, ids = _seed()
        statements = []
        real = db.get_conn

        def traced():
            conn = real()
            conn.set_trace_callback(statements.append)
            return conn
        monkeypatch.setattr(db, "get_conn", traced)
        db.save_lines(did, db.load_line_objects(did, with_words=True))
        assert not [s for s in statements if s.startswith("UPDATE lines")]

    def test_deleted_with_their_line_and_drama(self):
        did, ids = _seed(extra=[Line(idx=1, start=END, end=END + 1, zh="好")])
        svc.delete_line(did, ids[0], ids, confirm=True)
        assert _stored(did) == [None]
        did, ids = _seed()
        db.delete_drama(did)
        with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
            assert c.execute("SELECT COUNT(*) FROM lines WHERE word_timings IS NOT NULL"
                             ).fetchone()[0] == 0


class TestWordsOnlySave:
    """save_lines(fields=("word_timings",)): a re-align job's guarded write."""

    GUARD = ("zh", "start", "end")

    def _loaded(self, words=False, extra=()):
        did, ids = _seed(words=words, extra=extra)
        return did, db.load_line_objects(did, with_words=True)

    def _save(self, did, lines):
        return db.save_lines(did, lines, fields=("word_timings",), only_if_unchanged=True,
                             guard_fields=self.GUARD)

    def _row(self, did):
        return db.load_lines(did, with_words=True)[0]

    def test_writes_the_words_and_nothing_else(self, monkeypatch):
        did, lines = self._loaded()
        before = self._row(did)
        lines[0].word_timings = segment_splitting.encode_line_words(TEXT, WORDS)
        lines[0].en, lines[0].speaker = "not saved", "Z"
        statements = []
        real = db.get_conn

        def traced():
            conn = real()
            conn.set_trace_callback(statements.append)
            return conn
        monkeypatch.setattr(db, "get_conn", traced)
        assert self._save(did, lines) == set()
        after = self._row(did)
        assert after.pop("word_timings") == lines[0].word_timings
        before.pop("word_timings")
        assert after == before
        writes = [s for s in statements if s.startswith(("UPDATE", "INSERT", "DELETE"))]
        assert len(writes) == 1 and writes[0].startswith("UPDATE lines SET word_timings = ")
        assert lines[0].orig["word_timings"] == lines[0].word_timings

    @pytest.mark.parametrize("edit", [{"zh": TEXT[:-1]}, {"start": START + 0.5},
                                      {"end": END - 0.5}])
    def test_a_line_edited_since_it_was_read_is_skipped(self, edit):
        did, lines = self._loaded(words=True)
        old = _stored(did)[0]
        assert db.update_line_fields_if(did, lines[0].id, edit, {})
        lines[0].word_timings = segment_splitting.encode_line_words(
            TEXT, [{**w, "start": w["start"] + 0.01} for w in WORDS])
        assert self._save(did, lines) == {lines[0].id}
        row = self._row(did)
        assert all(row[k] == v for k, v in edit.items())
        # A text edit cleared the old words itself; a retime keeps them as they were.
        assert row["word_timings"] == (None if "zh" in edit else old)

    @pytest.mark.parametrize("edit", [{"zh": TEXT[:-1]}, {"start": START + 0.5}])
    def test_a_line_with_no_words_edited_since_it_was_read_is_skipped(self, edit):
        # No stored words to change, so only the zh, start and end guards can refuse it.
        did, lines = self._loaded(words=False)
        assert db.update_line_fields_if(did, lines[0].id, edit, {})
        lines[0].word_timings = segment_splitting.encode_line_words(TEXT, WORDS)
        assert self._save(did, lines) == {lines[0].id}
        assert _stored(did) == [None]

    def test_words_another_writer_changed_since_are_kept(self):
        did, lines = self._loaded(words=True)
        theirs = segment_splitting.encode_line_words(TEXT, [{**w, "end": w["end"] + 0.01} for w in WORDS])
        other = db.load_line_objects(did, with_words=True)
        other[0].word_timings = theirs
        assert self._save(did, other) == set()
        lines[0].word_timings = segment_splitting.encode_line_words(
            TEXT, [{**w, "start": w["start"] + 0.02} for w in WORDS])
        assert self._save(did, lines) == {lines[0].id}
        assert _stored(did) == [theirs]

    def test_a_deleted_line_is_not_recreated(self):
        did, lines = self._loaded(extra=[Line(idx=1, start=END, end=END + 1, zh="好")])
        keep = db.load_line_objects(did)
        db.save_lines(did, keep[1:])
        lines[0].word_timings = segment_splitting.encode_line_words(TEXT, WORDS)
        assert self._save(did, lines[:1]) == set()
        assert [r["id"] for r in db.load_lines(did)] == [lines[1].id]

    def test_words_for_other_text_are_refused_and_nothing_is_written(self):
        did, lines = self._loaded(extra=[Line(idx=1, start=END, end=END + 1, zh="好")])
        lines[1].word_timings = segment_splitting.encode_line_words(
            "好", [{"word": "好", "start": END, "end": END + 0.5}])
        lines[0].word_timings = segment_splitting.encode_line_words(
            "好", [{"word": "好", "start": START, "end": START + 0.5}])
        with pytest.raises(ValueError):
            self._save(did, lines)
        assert _stored(did) == [None, None]

    def test_needs_the_words_as_read_and_a_zh_guard(self):
        did, ids = _seed(words=False)
        lines = db.load_line_objects(did)            # loaded without words: no baseline
        lines[0].word_timings = segment_splitting.encode_line_words(TEXT, WORDS)
        assert self._save(did, lines) == {lines[0].id}
        assert _stored(did) == [None]
        for kwargs in ({"only_if_unchanged": True, "guard_fields": ("start", "end")},
                       {"only_if_unchanged": False},
                       {"only_if_unchanged": True, "guard_fields": ("zh",), "fields": ("word_timings", "en")}):
            with pytest.raises(ValueError):
                db.save_lines(did, lines, **{"fields": ("word_timings",), **kwargs})

    def test_a_job_writes_them_only_when_it_declared_them(self):
        did, lines = self._loaded()
        lines[0].word_timings = segment_splitting.encode_line_words(TEXT, WORDS)
        with db.job_line_fields("job1", ("en",)):
            with pytest.raises(db.UndeclaredLineWrite):
                self._save(did, lines)
        assert _stored(did) == [None]
        with db.job_line_fields("job2", ("word_timings",)):
            with pytest.raises(db.UndeclaredLineWrite):
                db.save_lines(did, lines, fields=("en",))
            assert self._save(did, lines) == set()
        assert _stored(did) == [lines[0].word_timings]
        with pytest.raises(ValueError):
            db.check_line_fields(("word_timing",))

    def test_a_full_sync_still_writes_and_clears_them(self):
        did, lines = self._loaded()
        lines[0].word_timings = segment_splitting.encode_line_words(TEXT, WORDS)
        db.save_lines(did, lines)
        assert _stored(did) == [lines[0].word_timings]
        lines[0].word_timings = None                 # None leaves them alone
        db.save_lines(did, lines)
        assert _valid_words(did)[0]
        lines[0].zh = TEXT[:-1]
        db.save_lines(did, lines)
        assert _stored(did) == [None]


# ---- re-split (sensitivity presets) ---------------------------------------------

def _flat(pairs):
    # pytest.approx compares flat sequences only (9.2 refuses nested ones).
    return [t for pair in pairs for t in pair]


class TestResplit:
    def test_owner_case_cuts_at_real_pauses_with_real_times(self):
        did, ids = _seed()
        dry = resplit_service.resplit_long_lines(did, ids, dry_run=True)
        r = resplit_service.resplit_long_lines(did, ids)
        assert (dry["split_lines"], dry["pieces"]) == (1, 4)
        assert (r["split_lines"], r["line_count"]) == (1, dry["line_count"])
        rows = db.load_lines(did)
        assert [x["zh"] for x in rows] == PHRASES
        assert _flat((x["start"], x["end"]) for x in rows) == pytest.approx(_flat(_padded_phrase_times()))
        assert rows[0]["id"] == ids[0]
        # every piece got exactly its own words, so it can be cut again
        words = _valid_words(did)
        assert all(words) and [len(w) for w in words] == [len(p) // 2 for p in PHRASES]

    def test_pieces_can_be_split_again_with_their_words(self):
        did, ids = _seed()
        resplit_service.resplit_long_lines(did, ids, max_seconds=10)
        rows = db.load_lines(did)
        assert [x["zh"] for x in rows] == [PHRASES[0] + PHRASES[1], PHRASES[2] + PHRASES[3]]
        r = resplit_service.resplit_long_lines(did, [x["id"] for x in rows])
        assert r["split_lines"] == 2
        rows = db.load_lines(did)
        assert [x["zh"] for x in rows] == PHRASES
        assert _flat((x["start"], x["end"]) for x in rows) == pytest.approx(_flat(_padded_phrase_times()))
        assert all(_valid_words(did))

    def test_no_pause_long_enough_means_no_cut(self, monkeypatch):
        # About the cut points, not what this machine has installed.
        monkeypatch.setattr(segment, "missing_word_segmenter", lambda language: None)
        did, ids = _seed()
        resplit_service.resplit_long_lines(did, ids)
        ids = [r["id"] for r in db.load_lines(did)]
        # 3.8 s phrases over a 2 s cap, but only 0.05 s between their words
        assert resplit_service.resplit_long_lines(did, ids, sensitivity="more", max_seconds=2)[
            "split_lines"] == 0

    def test_line_without_words_behaves_as_before(self):
        did, ids = _seed(words=False)
        r = resplit_service.resplit_long_lines(did, ids)
        assert r["split_lines"] == 1  # no words, no punctuation: the even cut
        assert {x["flag"] for x in db.load_lines(did)} == {"timing_uncertain"}
        fresh, _ = _seed(words=False)
        sentence = resplit_service.resplit_long_lines(
            fresh, [x["id"] for x in db.load_lines(fresh)], sensitivity="sentence", dry_run=True)
        assert "no sentence end" in sentence["note"]

    def test_stale_words_after_an_edit_are_not_used(self):
        did, ids = _seed()
        edited = TEXT[:-1] + "啦"
        db.update_line_fields_if(did, ids[0], {"zh": edited}, {"zh": TEXT})
        # even a payload left behind by some other writer is refused by its fingerprint
        with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
            c.execute("UPDATE lines SET word_timings = ? WHERE id = ?",
                      (segment_splitting.encode_line_words(TEXT, WORDS), ids[0]))
            c.commit()
        resplit_service.resplit_long_lines(did, ids)
        # the stale words were ignored: any cut is the estimated, flagged one
        assert {x["flag"] for x in db.load_lines(did)} <= {"timing_uncertain", None, ""}
        assert "".join(x["zh"] for x in db.load_lines(did)) == edited

    def test_cuts_stay_inside_a_retimed_line(self):
        did, ids = _seed()
        db.update_line_fields_if(did, ids[0], {"start": START + 0.2, "end": END - 0.3}, {})
        resplit_service.resplit_long_lines(did, ids)
        rows = db.load_lines(did)
        assert rows[0]["start"] == pytest.approx(START + 0.2)
        assert rows[-1]["end"] == pytest.approx(END - 0.3)
        assert [x["zh"] for x in rows] == PHRASES

    def test_an_outward_retime_keeps_the_line_edges(self):
        did, ids = _seed()
        db.update_line_fields_if(did, ids[0], {"start": START - 1.0, "end": END + 0.6}, {})
        dry = resplit_service.resplit_long_lines(did, ids, dry_run=True)
        plan = resplit_service._resplit_plan(db.load_line_objects(did, with_words=True),
                                 resplit_service._Resplit("zh", None, None))
        assert (plan[ids[0]][0]["start"], plan[ids[0]][-1]["end"]) == pytest.approx(
            (START - 1.0, END + 0.6))
        resplit_service.resplit_long_lines(did, ids)
        rows = db.load_lines(did)
        assert len(rows) == dry["line_count"] == 4
        assert [x["zh"] for x in rows] == PHRASES
        # outer edges stay where the user put them; the cuts still come from the words
        times = _padded_phrase_times()
        expected = [(START - 1.0, times[0][1]), *times[1:-1], (times[-1][0], END + 0.6)]
        assert _flat((x["start"], x["end"]) for x in rows) == pytest.approx(_flat(expected))
        assert all(_valid_words(did))


# ---- AI / rules re-segmentation and split_times -----------------------------------

class TestResegment:
    def test_split_times_use_word_starts_when_valid(self):
        ln = Line(idx=0, start=START, end=END, zh=TEXT,
                  word_timings=segment_splitting.encode_line_words(TEXT, WORDS))
        times = _phrase_times()
        assert resegment.split_times(ln, PHRASES) == pytest.approx([t[0] for t in times[1:]])
        # a cut inside a word can't use them
        mid = [TEXT[:3], TEXT[3:]]
        assert resegment.split_times(ln, mid) == resegment.split_times(
            Line(idx=0, start=START, end=END, zh=TEXT), mid)

    def test_pause_tier_cuts_a_line_with_no_punctuation(self):
        ln = Line(idx=0, start=START, end=END, zh=TEXT, id=7,
                  word_timings=segment_splitting.encode_line_words(TEXT, WORDS))
        no_segmenter = lambda *a: None  # noqa: E731
        new, changed = resegment.resegment_lines([ln], "zh", max_chars=30,
                                                 boundaries_fn=no_segmenter)
        assert [x.zh for x in new] == [PHRASES[0] + PHRASES[1], PHRASES[2] + PHRASES[3]]
        assert new[1].start == pytest.approx(_phrase_times()[2][0])
        assert all(segment_splitting.line_words(x) for x in new)
        bare, changed = resegment.resegment_lines(
            [Line(idx=0, start=START, end=END, zh=TEXT, id=7)], "zh", max_chars=30,
            boundaries_fn=no_segmenter, even_split=False)
        assert len(bare) == 1 and not changed

    def test_preview_matches_apply(self):
        did, ids = _seed()
        monkey_cap = resegment.max_line_chars
        try:
            resegment.max_line_chars = lambda language: 30
            preview = resegmentation_service.preview_resegmentation(did)
            job = resegmentation_service.start_resegmentation(did, ids, confirm=True)
            _wait(job["job_id"])
        finally:
            resegment.max_line_chars = monkey_cap
        assert [p for c in preview["changed"] for p in c["pieces"]] == [
            x["zh"] for x in db.load_lines(did)]
        assert all(_valid_words(did))


def _wait(job_id):
    for _ in range(200):
        job = background_jobs.get_status(job_id)
        if job and job["status"] not in ("running", "queued"):
            assert job["status"] == "done", job
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# ---- Review split and merge --------------------------------------------------------

class TestSplitAndMerge:
    def test_split_at_a_word_boundary_partitions_words_and_uses_real_time(self):
        did, ids = _seed()
        at = len(PHRASES[0])
        svc.split_line(did, ids[0], ids, at_char=at, expected_zh=TEXT)
        rows = db.load_lines(did)
        assert rows[0]["end"] == rows[1]["start"] == pytest.approx(_phrase_times()[1][0])
        a, b = _valid_words(did)
        assert len(a) + len(b) == len(WORDS) and a[-1]["word"] == WORDS[len(a) - 1]["word"]
        # the second piece splits again on its own words
        ids = [r["id"] for r in rows]
        svc.split_line(did, ids[1], ids, at_char=len(PHRASES[1]), expected_zh=rows[1]["zh"])
        assert db.load_lines(did)[2]["start"] == pytest.approx(_phrase_times()[2][0])
        assert all(_valid_words(did))

    def test_split_inside_a_word_drops_words_and_estimates(self):
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=3, expected_zh=TEXT)
        rows = db.load_lines(did)
        assert rows[0]["end"] == round(START + (END - START) * 3 / len(TEXT), 3)
        assert _stored(did) == [None, None]

    def test_typed_time_is_kept_and_words_still_partitioned(self):
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT,
                       at_time=START + 1.0)
        assert db.load_lines(did)[0]["end"] == START + 1.0
        assert all(_valid_words(did))

    def test_merge_joins_valid_words_and_drops_otherwise(self):
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        ids = [r["id"] for r in db.load_lines(did)]
        svc.merge_lines(did, ids, ids)
        [words] = _valid_words(did)
        assert db.load_lines(did)[0]["zh"] == TEXT and words == segment_splitting.line_words(
            Line(idx=0, start=START, end=END, zh=TEXT,
                 word_timings=segment_splitting.encode_line_words(TEXT, WORDS)))

        did, ids = _seed(extra=[Line(idx=1, start=END, end=END + 1, zh="好的")])
        svc.merge_lines(did, ids, ids)
        assert _stored(did) == [None]

    def test_undo_brings_back_the_words_so_a_second_split_cuts_at_the_pause(self):
        did, ids = _seed()
        out = svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        svc.restore_version(did, out["history_id"], out["line_ids"], out["lines_fingerprint"])
        assert db.load_lines(did)[0]["zh"] == TEXT
        assert _stored(did) == [segment_splitting.encode_line_words(TEXT, WORDS)]
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]) + len(PHRASES[1]),
                       expected_zh=TEXT)
        assert db.load_lines(did)[0]["end"] == pytest.approx(_phrase_times()[2][0])
        assert all(_valid_words(did))

    def test_records_restore_brings_back_the_words_too(self):
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        history = db.list_line_history(did)[0]["id"]
        svc.restore_version(did, history, [r["id"] for r in db.load_lines(did)])
        assert _stored(did) == [segment_splitting.encode_line_words(TEXT, WORDS)]

    def test_merge_undo_brings_back_each_lines_own_words(self):
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        pieces = _stored(did)
        ids = [r["id"] for r in db.load_lines(did)]
        out = svc.merge_lines(did, ids, ids)
        svc.restore_version(did, out["history_id"], out["line_ids"], out["lines_fingerprint"])
        assert _stored(did) == pieces and all(_valid_words(did))

    def test_a_snapshot_without_words_still_restores(self):
        """Snapshots saved before words were carried have no word_timings key."""
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        history = db.list_line_history(did)[0]["id"]
        rows = db.get_line_history_snapshot(history)
        for r in rows:
            r.pop("word_timings")
        _set_snapshot(history, rows)
        svc.restore_version(did, history, [r["id"] for r in db.load_lines(did)])
        assert db.load_lines(did)[0]["zh"] == TEXT
        assert _valid_words(did) == [None]

    @pytest.mark.parametrize("words", [
        segment_splitting.encode_line_words(PHRASES[0], WORDS[:len(PHRASES[0]) // 2]),  # another text's
        '{"h": 1', "x" * (segment_splitting.MAX_STORED_WORD_BYTES + 1), 7])
    def test_words_that_dont_match_the_snapshot_text_never_come_back(self, words):
        did, ids = _seed()
        svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        history = db.list_line_history(did)[0]["id"]
        rows = db.get_line_history_snapshot(history)
        rows[0]["word_timings"] = words
        _set_snapshot(history, rows)
        svc.restore_version(did, history, [r["id"] for r in db.load_lines(did)])
        assert _stored(did) == [None]

    def test_a_snapshot_keeps_only_words_for_its_own_text(self):
        did, ids = _seed()
        line = db.load_line_objects(did)[0]
        line.zh = "别的"   # an in-memory edit: the row's words describe the old text
        history = db.save_line_history_snapshot(did, [line], "test")
        assert "word_timings" not in db.get_line_history_snapshot(history)[0]

    def test_snapshot_words_stop_at_the_budget_and_pruning_still_works(self, monkeypatch):
        did, ids = _seed(extra=[Line(idx=1, start=END + 1, end=END + 20, zh=TEXT,
                                     word_timings=segment_splitting.encode_line_words(TEXT, WORDS))])
        one = len(segment_splitting.encode_line_words(TEXT, WORDS))
        monkeypatch.setattr(db, "MAX_SNAPSHOT_WORD_BYTES", one + one // 2)
        lines = db.load_line_objects(did)
        history = db.save_line_history_snapshot(did, lines, "test")
        assert ["word_timings" in r for r in db.get_line_history_snapshot(history)] == [True, False]
        for _ in range(12):
            db.save_line_history_snapshot(did, lines, "test", keep_last=10)
        assert len(db.list_line_history(did)) == 10

    def test_api_views_of_history_carry_no_words(self):
        pytest.importorskip("fastapi")
        pytest.importorskip("httpx")
        from fastapi.testclient import TestClient
        from api.api_config import ApiSettings
        from api.server import create_app
        did, ids = _seed()
        out = svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        assert "word_timings" in db.get_line_history_snapshot(out["history_id"])[0]
        client = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
        for url in (f"/api/review/dramas/{did}/history",
                    f"/api/review/dramas/{did}/history/{out['history_id']}"):
            r = client.get(url)
            assert r.status_code == 200 and "word_timings" not in r.text and '"w":' not in r.text
        r = client.post(f"/api/restructure/dramas/{did}/history/{out['history_id']}/restore",
                        json={"expected_line_ids": out["line_ids"]})
        assert r.status_code == 200 and "word_timings" not in r.text


def _set_snapshot(history_id, rows):
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        c.execute("UPDATE line_history SET snapshot_json = ? WHERE id = ?",
                  (json.dumps(rows, ensure_ascii=False), history_id))
        c.commit()


# ---- transcription and backups -----------------------------------------------------

def test_transcription_stores_words_with_the_lines_it_creates(monkeypatch):
    from services import transcribe_pipeline, transcribe_service
    did = db.create_drama(title_en="D", audio_filename="audio.wav", transcript_mode="whisper")
    ddir = db.drama_dir(did)
    os.makedirs(ddir, exist_ok=True)
    open(os.path.join(ddir, "audio.wav"), "wb").close()
    job_id = f"transcribe_{did}"
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    monkeypatch.setattr(whisper_models, "is_whisper_model_cached", lambda size: True)
    monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: None)
    monkeypatch.setattr(whisper_models, "get_whisper_device_info",
                        lambda *a, **k: {"device": "cpu", "compute_type": "int8"})
    monkeypatch.setattr(transcribe_pipeline, "transcribe_for_timing", lambda *a, **k: [
        {"start": START, "end": END, "text": TEXT, "words": WORDS},
        {"start": END + 1, "end": END + 2, "text": "好的", "words": [
            {"word": "好", "start": END + 1, "end": END + 1.4}]}])   # words don't spell it

    transcribe_service._run_transcribe_and_apply_job(
        job_id, did, os.path.join(ddir, "audio.wav"), "whisper", None, "zh", "simplified",
        "medium", 5, 300, 0.5, False, "auto", False, False, False, None, None, None,
        use_gpu=False)

    # the transcription's own 8 s split already cuts at the pauses
    assert [x["zh"] for x in db.load_lines(did)] == PHRASES + ["好的"]
    stored = _stored(did)
    assert all(stored[:-1]) and stored[-1] is None
    assert all(_valid_words(did)[:-1])
    result = json.dumps(background_jobs.get_status(job_id)["result"])
    assert '"words"' not in result and "word_timings" not in result and "100.5" not in result


@pytest.mark.skipif(sqlite3.sqlite_version_info < (3, 35),
                    reason="needs ALTER TABLE ... DROP COLUMN (SQLite 3.35+) to make the "
                           "older lines table a backup is written from")
def test_backup_import_of_an_older_backup_without_the_column(tmp_path):
    from services import backup_import_service as bis
    from services import library_backup_service as lbs
    did, ids = _seed()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        c.execute("ALTER TABLE lines DROP COLUMN word_timings")
        c.commit()
    dest = os.path.join(db.LIBRARY_DIR, "old.zip")
    lbs.write_backup_zip(dest, include_media=False)
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        c.execute("ALTER TABLE lines ADD COLUMN word_timings TEXT")
        c.commit()
    with open(dest, "rb") as fh:
        import io
        res = bis.import_dramas(io.BytesIO(fh.read()), [did], confirm=True,
                                confirm_text="RESTORE")
    new = res["imported"][0]["drama_id"]
    assert [r["zh"] for r in db.load_lines(new)] == [TEXT] and _stored(new) == [None]


def test_backup_copy_keeps_words_but_drops_oversized_ones():
    import io
    from services import backup_import_service as bis
    from services import library_backup_service as lbs
    did, ids = _seed()
    big, big_ids = _seed()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as c:
        c.execute("UPDATE lines SET word_timings = ? WHERE id = ?",
                  ("x" * (segment_splitting.MAX_STORED_WORD_BYTES + 1), big_ids[0]))
        c.commit()
    dest = os.path.join(db.LIBRARY_DIR, "b.zip")
    lbs.write_backup_zip(dest, include_media=False)
    with open(dest, "rb") as fh:
        res = bis.import_dramas(io.BytesIO(fh.read()), [did, big], confirm=True,
                                confirm_text="RESTORE")
    new, new_big = (i["drama_id"] for i in res["imported"])
    assert _valid_words(new)[0] and _stored(new_big) == [None]


# ---- per-word probability --------------------------------------------------------

def _scored_words(unsure=()):
    """WORDS with Whisper's probability on each: 0.9, or 0.2 for the indexes in `unsure`."""
    return [{**w, "probability": 0.2 if k in unsure else 0.9} for k, w in enumerate(WORDS)]


def _line(payload, text=TEXT):
    return Line(idx=0, start=START, end=END, zh=text, word_timings=payload)


class TestWordProbability:
    def test_faster_whisper_words_keep_their_probability(self):
        class Word:
            start, end, word, probability = 1.0, 1.5, "你好", 0.42
        assert segment_splitting._word_dicts([Word()]) == [
            {"start": 1.0, "end": 1.5, "word": "你好", "probability": 0.42}]

    def test_stored_as_a_whole_percent_and_read_back(self):
        payload = segment_splitting.encode_line_words(TEXT, _scored_words(unsure={1}))
        rows = json.loads(payload)["w"]
        assert rows[0] == [0, 2, 100000, 100500, 90] and rows[1][4] == 20
        assert [w["probability"] for w in segment_splitting.line_words(_line(payload))][:3] == [0.9, 0.2, 0.9]

    def test_unsure_words_are_the_char_spans_under_the_threshold(self):
        payload = segment_splitting.encode_line_words(TEXT, _scored_words(unsure={1, 7}))
        assert segment_splitting.unsure_word_spans(_line(payload), 0.5) == [[2, 4], [14, 16]]
        sure = segment_splitting.encode_line_words(TEXT, _scored_words())
        assert segment_splitting.unsure_word_spans(_line(sure), 0.5) == []

    def test_lines_without_scores_show_nothing(self):
        # Qwen3 and anime-whisper give no probability; rows stored before it was kept have four values.
        plain = segment_splitting.encode_line_words(TEXT, WORDS)
        assert all(len(r) == 4 for r in json.loads(plain)["w"])
        assert segment_splitting.line_words(_line(plain))
        assert segment_splitting.unsure_word_spans(_line(plain), 0.5) is None
        assert segment_splitting.unsure_word_spans(_line(None), 0.5) is None
        odd = [{**w, "probability": p} for w, p in zip(WORDS, [None, "x", True, float("nan")] * 99)]
        assert segment_splitting.unsure_word_spans(
            _line(segment_splitting.encode_line_words(TEXT, odd)), 0.5) is None

    def test_an_edit_drops_the_scores_with_the_words(self):
        payload = segment_splitting.encode_line_words(TEXT, _scored_words(unsure={1}))
        assert segment_splitting.unsure_word_spans(_line(payload, TEXT[:-1] + "啦"), 0.5) is None

    def test_split_and_merge_carry_the_scores(self):
        did = db.create_drama(title_zh="D", source_language="zh")
        db.save_lines(did, [Line(idx=0, start=START, end=END, zh=TEXT, speaker="A",
                                 word_timings=segment_splitting.encode_line_words(
                                     TEXT, _scored_words(unsure={1, 10})))])
        ids = [r["id"] for r in db.load_lines(did)]
        out = svc.split_line(did, ids[0], ids, at_char=len(PHRASES[0]), expected_zh=TEXT)
        first, second = out["lines"]
        assert first["unsure_words"] == [[2, 4]]
        assert second["unsure_words"] == [[20 - len(PHRASES[0]), 22 - len(PHRASES[0])]]
        ids = out["line_ids"]
        merged = svc.merge_lines(did, ids, ids)["lines"]
        assert merged[0]["unsure_words"] == [[2, 4], [20, 22]]

    def test_review_page_and_line_edits_send_the_spans(self):
        did = db.create_drama(title_zh="D", source_language="zh")
        db.save_lines(did, [Line(idx=0, start=START, end=END, zh=TEXT, en="x", speaker="A",
                                 word_timings=segment_splitting.encode_line_words(
                                     TEXT, _scored_words(unsure={3})))])
        [line] = review_lines_service.list_review_lines(did)["lines"]
        assert line["unsure_words"] == [[6, 8]]
        from services import lines_service
        assert lines_service.patch_line(did, line["id"], en="y")["unsure_words"] == [[6, 8]]
        assert lines_service.patch_line(did, line["id"], zh=TEXT + "啊")["unsure_words"] is None
