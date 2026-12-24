"""Tests for services/review_lines_service.py (Review stage read-only views)."""
import contextlib
import json
import os

import pytest

import core
import line_alignment
from engine_backends import llm_tasks
from core import Line
from services import review_lines_service as svc
from lib.errors import InvalidInputError, NotFoundError


def _seed(db, lines):
    did = db.create_drama(title_en="D")
    db.save_lines(did, lines)
    return did


def _big(db):
    lines = []
    for i in range(95):
        ln = Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh=f"中{i}", en=f"Hello {i}")
        if i % 10 == 0:
            ln.flag = "uncertain"
        if i % 19 == 0:
            ln.en = ""
        lines.append(ln)
    return _seed(db, lines), lines


class TestNotFound:
    def test_unknown_drama(self, isolated_db):
        for call in (lambda: svc.list_review_lines(999), lambda: svc.search_lines(999, "a"),
                     lambda: svc.preview_find_replace(999, "a", "b"),
                     lambda: svc.get_coverage_report(999), lambda: svc.get_pacing_flags(999),
                     lambda: svc.get_line_provenance(999, 1),
                     lambda: svc.get_original_text(999, 1)):
            with pytest.raises(NotFoundError):
                call()

    def test_unknown_line(self, isolated_db):
        did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a")])
        with pytest.raises(NotFoundError):
            svc.get_line_provenance(did, 987654)
        with pytest.raises(NotFoundError):
            svc.get_original_text(did, 987654)


class TestList:
    def test_pagination(self, isolated_db):
        did, _ = _big(isolated_db)
        p1 = svc.list_review_lines(did, 1, 40)
        assert (len(p1["lines"]), p1["total"], p1["page"], p1["page_size"]) == (40, 95, 1, 40)
        assert all(l["id"] is not None for l in p1["lines"])
        assert len(svc.list_review_lines(did, 3, 40)["lines"]) == 15
        assert svc.list_review_lines(did, 4, 40)["lines"] == []
        ids = [l["id"] for p in (1, 2, 3) for l in svc.list_review_lines(did, p, 40)["lines"]]
        assert len(set(ids)) == 95

    def test_filters_and_counts(self, isolated_db):
        did, lines = _big(isolated_db)
        n_flag = sum(1 for l in lines if l.flag)
        n_untr = sum(1 for l in lines if l.zh.strip() and not l.en.strip())
        r = svc.list_review_lines(did, only="flagged")
        assert r["total"] == n_flag and all(l["flag"] for l in r["lines"])
        assert r["flagged_count"] == n_flag and r["untranslated_count"] == n_untr
        r = svc.list_review_lines(did, only="untranslated")
        assert r["total"] == n_untr and all(not l["en"] for l in r["lines"])

    def test_unreviewed_filter_counts_translated_lines_not_marked_checked(self, isolated_db):
        did, lines = _big(isolated_db)
        rows = isolated_db.load_line_objects(did)
        for ln in rows[:7]:
            ln.reviewed = True
        isolated_db.save_lines(did, rows[:7], fields=("reviewed",))
        n_translated = sum(1 for l in lines if l.en.strip())
        r = svc.list_review_lines(did, only="unreviewed")
        assert r["unreviewed_count"] == n_translated - sum(1 for l in rows[:7] if l.en.strip())
        assert r["total"] == r["unreviewed_count"]
        assert all(l["en"] and not l["reviewed"] for l in r["lines"])
        r = svc.list_review_lines(did, page_size=10)
        assert [l["reviewed"] for l in r["lines"]] == [True] * 7 + [False] * 3

    @pytest.mark.parametrize("kw", [{"only": "x"}, {"page": 0}, {"page_size": 0},
                                    {"page_size": 201}, {"page": "1"}])
    def test_bad_args(self, isolated_db, kw):
        did, _ = _big(isolated_db)
        with pytest.raises(InvalidInputError):
            svc.list_review_lines(did, **kw)


class TestSearch:
    def test_hits_and_limit(self, isolated_db):
        did = _seed(isolated_db, [
            Line(idx=0, start=0, end=1, zh="你好", en="Hello World"),
            Line(idx=1, start=1, end=2, zh="再见", en="bye"),
            Line(idx=2, start=2, end=3, zh="世界", en="hello again")])
        assert [h["idx"] for h in svc.search_lines(did, "HELLO")] == [0, 2]
        assert [h["idx"] for h in svc.search_lines(did, "再见")] == [1]
        assert len(svc.search_lines(did, "hello", limit=1)) == 1
        assert svc.search_lines(did, "  ") == []

    def test_after_loads_the_hits_past_the_last_one_shown(self, isolated_db):
        did = _seed(isolated_db, [Line(idx=i, start=i, end=i + 1, zh="名", en=f"Name {i}")
                                  for i in range(5)])
        first = svc.search_lines(did, "name", limit=2)
        assert [h["idx"] for h in first] == [0, 1]
        # A hit shown on the first page is edited away: the next page still starts after it.
        isolated_db.save_lines(did, [Line(idx=0, start=0, end=1, zh="x", en="Other", id=first[0]["id"])],
                               fields=("zh", "en"))
        assert [h["idx"] for h in svc.search_lines(did, "name", limit=2, after=first[-1]["idx"])] == [2, 3]
        assert [h["idx"] for h in svc.search_lines(did, "name", limit=2, after=3)] == [4]
        assert svc.search_lines(did, "name", after=9) == []
        assert [h["idx"] for h in svc.search_lines(did, "name", after=-1)] == [1, 2, 3, 4]
        with pytest.raises(InvalidInputError):
            svc.search_lines(did, "name", after=-2)

    def test_bad(self, isolated_db):
        did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a")])
        with pytest.raises(InvalidInputError):
            svc.search_lines(did, "x" * 501)
        with pytest.raises(InvalidInputError):
            svc.search_lines(did, "x", limit=0)


class TestPreview:
    def _did(self, db):
        return _seed(db, [Line(idx=0, start=0, end=1, zh="a", en="Cat and cat"),
                          Line(idx=1, start=1, end=2, zh="b", en="dog"),
                          Line(idx=2, start=2, end=3, zh="c", en="c4t")])

    def test_plain_and_case(self, isolated_db):
        did = self._did(isolated_db)
        r = svc.preview_find_replace(did, "cat", "fox")
        assert len(r) == 1 and r[0]["new_text"] == "fox and fox" and r[0]["old_text"] == "Cat and cat"
        assert r[0]["id"] is not None and set(r[0]) == {"id", "idx", "old_text", "new_text"}
        r = svc.preview_find_replace(did, "cat", "fox", case_sensitive=True)
        assert r[0]["new_text"] == "Cat and fox"

    def test_whole_words(self, isolated_db):
        did = _seed(isolated_db, [
            Line(idx=0, start=0, end=1, zh="a", en="The other one, he said. (He's here)"),
            Line(idx=1, start=1, end=2, zh="b", en="Tell Mr. Lin, Mr.Lin, that's 5% off")])
        def new(find, **kw):
            return [m["new_text"] for m in svc.preview_find_replace(did, find, "X", **kw)]
        assert new("he") == ["TX otXr one, X said. (X's Xre)"]
        assert new("he", whole_word=True) == ["The other one, X said. (X's here)"]
        # Text that ends in punctuation is a whole word next to a space or a letter.
        assert new("Mr.", whole_word=True) == ["Tell X Lin, XLin, that's 5% off"]
        assert new("% off", whole_word=True) == ["Tell Mr. Lin, Mr.Lin, that's 5X"]
        assert new("t?he|sai", whole_word=True, use_regex=True) == ["X other one, X said. (X's here)"]

    def test_regex_toggle(self, isolated_db):
        did = self._did(isolated_db)
        assert [m["idx"] for m in svc.preview_find_replace(did, "c.t", "X", use_regex=True)] == [0, 2]
        assert [m["idx"] for m in svc.preview_find_replace(did, "c.t", "X")] == []

    def test_errors(self, isolated_db):
        did = self._did(isolated_db)
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, "", "x")
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, "(", "x", use_regex=True)
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, "(cat)", r"\2", use_regex=True)
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, "a" * 501, "x")
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, "a", "x" * 501)


class TestChecks:
    def _lines(self):
        return [Line(idx=0, start=0, end=20, zh="短", en="ok"),
                Line(idx=1, start=30, end=31, zh="你好", en=""),
                Line(idx=2, start=31, end=32, zh="", en="x"),
                Line(idx=3, start=32, end=33, zh="再见", en=" ".join(["w"] * 20))]

    def test_coverage_matches_underlying(self, isolated_db):
        did = _seed(isolated_db, self._lines())
        loaded = core.lines_from_rows(isolated_db.load_lines(did))
        expected = line_alignment.diagnose_line_coverage(loaded)
        got = svc.get_coverage_report(did)
        assert set(got) == set(expected)
        for key in expected:
            assert len(got[key]) == len(expected[key])
            for g, e in zip(got[key], expected[key]):
                assert {k: g[k] for k in e} == e
        assert got["long_lines"] and got["large_gaps"] and got["blank_zh"] and got["blank_en"]
        assert got["long_lines"][0]["id"] == loaded[0].id
        assert got["large_gaps"][0]["after_id"] == loaded[0].id
        json.dumps(got)

    def test_pacing_matches_underlying(self, isolated_db):
        did = _seed(isolated_db, self._lines())
        loaded = core.lines_from_rows(isolated_db.load_lines(did))
        expected = llm_tasks.smart_segment_lines(loaded)
        got = svc.get_pacing_flags(did)
        assert got["count"] == len(expected) and expected
        # Same flags, worst first.
        assert got["flags"] == [dict(f, id=got["flags"][i]["id"]) for i, f in enumerate(
            sorted(expected, key=lambda f: -f["severity"]))]
        assert all(f["id"] is not None for f in got["flags"])


def _write_raw(db, did, lines):
    ddir = db.drama_dir(did)
    os.makedirs(ddir, exist_ok=True)
    payload = {"created_at": "2026-01-01T00:00:00", "backend": "t", "model": "", "language": "",
               "mode": "", "text": "", "segments": [], "lines": lines}
    with open(os.path.join(ddir, "raw_transcript.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)


class TestOriginalAndProvenance:
    def test_original_text(self, isolated_db):
        did = _seed(isolated_db, [Line(idx=0, start=0, end=2, zh="改过", en="x")])
        lid = isolated_db.load_lines(did)[0]["id"]
        assert svc.get_original_text(did, lid)["has_raw_transcript"] is False
        assert svc.get_original_text(did, lid)["original_text"] is None
        _write_raw(isolated_db, did, [{"id": lid, "idx": 0, "start": 0, "end": 2, "text": "原文"}])
        r = svc.get_original_text(did, lid)
        assert r["original_text"] == "原文" and r["differs"] is True and r["line_id"] == lid
        assert isolated_db.LIBRARY_DIR not in json.dumps(r, ensure_ascii=False)

    def test_provenance(self, isolated_db):
        did = _seed(isolated_db, [Line(idx=0, start=0, end=2, zh="你好", en="Hi"),
                                  Line(idx=1, start=2, end=3, zh="再见", en="Bye")])
        lid = isolated_db.load_lines(did)[0]["id"]
        r = svc.get_line_provenance(did, lid)
        assert r["line_id"] == lid and r["zh"] == "你好"
        assert r["current_neighbors_after"][0][0] == 1
        assert isolated_db.LIBRARY_DIR not in json.dumps(r, ensure_ascii=False, default=str)


def test_zero_writes_and_no_path_leak(isolated_db, monkeypatch):
    did, _ = _big(isolated_db)
    lid = isolated_db.load_lines(did)[0]["id"]
    _write_raw(isolated_db, did, [{"id": lid, "idx": 0, "start": 0, "end": 1, "text": "o"}])

    def boom(*a, **k):
        raise AssertionError("db write attempted")
    for name in dir(isolated_db):
        if name.startswith(("save_", "update_", "delete_", "add_", "create_", "set_", "replace_")):
            monkeypatch.setattr(isolated_db, name, boom)

    results = [svc.list_review_lines(did), svc.search_lines(did, "hello"),
               svc.preview_find_replace(did, "hello", "bye"), svc.get_coverage_report(did),
               svc.get_pacing_flags(did), svc.get_line_provenance(did, lid),
               svc.get_original_text(did, lid)]
    blob = json.dumps(results, ensure_ascii=False, default=str)
    assert isolated_db.LIBRARY_DIR not in blob


# --- Hardening H3 ---------------------------------------------------------

def test_h3_original_text_does_not_create_folder(isolated_db):
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="b")])
    lid = core.lines_from_rows(isolated_db.load_lines(did))[0].id
    folder = os.path.join(isolated_db.DRAMAS_DIR, str(did))
    assert not os.path.exists(folder)
    out = svc.get_original_text(did, lid)
    assert out["has_raw_transcript"] is False
    assert not os.path.exists(folder)


def test_h3_original_text_corrupt_raw_transcript(isolated_db):
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="b")])
    lid = core.lines_from_rows(isolated_db.load_lines(did))[0].id
    os.makedirs(isolated_db.drama_dir(did), exist_ok=True)
    with open(os.path.join(isolated_db.drama_dir(did), "raw_transcript.json"), "w") as f:
        f.write("{not json")
    out = svc.get_original_text(did, lid)
    assert out["has_raw_transcript"] is False and out["original_text"] is None


def test_h3_dub_filename_is_basename(isolated_db):
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="b",
                                   dub_filename="dub_clips/line_x.wav")])
    assert svc.list_review_lines(did)["lines"][0]["dub_filename"] == "line_x.wav"


def test_h3_redos_pattern_rejected_ordinary_ok(isolated_db):
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="aaaaaaaaaaaaaaaaaaaaaaaaaaaa!")])
    for bad in ("(a+)+$", "(a*)*b", "(x|a+){2,}"):
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, bad, "z", use_regex=True)
    # the same text is fine as a literal (not regex), and ordinary regexes work
    assert svc.preview_find_replace(did, "(a+)+$", "z", use_regex=False) == []
    assert len(svc.preview_find_replace(did, r"a+", "z", use_regex=True)) == 1
    assert len(svc.preview_find_replace(did, r"(?:ab)+|a{3}", "z", use_regex=True)) == 1


_SLOW_PATTERNS = ("((a+))+$", "(a|aa)+$", "(?:(?:a*)*)b", r"(\w+)\1+", "(?:a?){25}a{25}",
                  "a*a*a*!", "(?:foo|bar)+!")


@pytest.mark.parametrize("bad", _SLOW_PATTERNS)
def test_slow_pattern_refused_with_plain_message(isolated_db, bad):
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="a" * 30 + "!")])
    with pytest.raises(InvalidInputError) as exc:
        svc.preview_find_replace(did, bad, "z", use_regex=True)
    assert bad not in str(exc.value) and "too long to run" in str(exc.value)
    # the same text as a literal find is harmless
    assert svc.preview_find_replace(did, bad, "z", use_regex=False) == []


@pytest.mark.parametrize("ok, expected", [
    ("Hello", 1), ("[Hh]ello", 1), (r"\d+", 1), (r"^Hello \d+$", 1), ("(Hello|Bye)", 1),
    (r"Hello(?= 4)", 1), (r"(?<!x)Hello", 1), (r"(\w+) (\d{1,3})", 1), (r"\s+\d+$", 1),
    (r"(?:ab)+|a{3}", 0), ("H.llo", 1),
])
def test_ordinary_regexes_still_work(isolated_db, ok, expected):
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="Hello 42")])
    assert len(svc.preview_find_replace(did, ok, "z", use_regex=True)) == expected


def test_slow_patterns_return_fast(isolated_db):
    import time
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en="a" * 30 + "!")])
    for bad in _SLOW_PATTERNS:
        started = time.monotonic()
        with pytest.raises(InvalidInputError):
            svc.preview_find_replace(did, bad, "z", use_regex=True)
        assert time.monotonic() - started < 1.0, bad


def test_h3_regex_matches_only_first_chars(isolated_db):
    text = "x" * svc.MAX_REGEX_MATCH_CHARS + "needle"
    did = _seed(isolated_db, [Line(idx=0, start=0, end=1, zh="a", en=text)])
    assert svc.preview_find_replace(did, "needle", "z", use_regex=True) == []
    assert len(svc.preview_find_replace(did, "needle", "z", use_regex=False)) == 1


# ------------------------------------------- helpers moved from workspace_tab

def _flag_lines(n):
    return [Line(idx=i, start=float(i), end=float(i) + 1.0, zh="你好", en="Hello")
            for i in range(n)]


class TestAdjacentFlaggedIdx:
    def _flagged_lines(self):
        lines = _flag_lines(10)
        lines[2].flag = "review"
        lines[6].flag = "review"
        return lines

    def test_forward_finds_the_next_flagged_line(self):
        lines = self._flagged_lines()
        assert svc.adjacent_flagged_idx(lines, ref_idx=0, forward=True) == 2
        assert svc.adjacent_flagged_idx(lines, ref_idx=2, forward=True) == 6

    def test_backward_finds_the_previous_flagged_line(self):
        lines = self._flagged_lines()
        assert svc.adjacent_flagged_idx(lines, ref_idx=9, forward=False) == 6
        assert svc.adjacent_flagged_idx(lines, ref_idx=6, forward=False) == 2

    def test_none_when_nothing_further_in_that_direction(self):
        lines = self._flagged_lines()
        assert svc.adjacent_flagged_idx(lines, ref_idx=6, forward=True) is None
        assert svc.adjacent_flagged_idx(lines, ref_idx=2, forward=False) is None

    def test_none_when_nothing_flagged_at_all(self):
        lines = _flag_lines(10)
        assert svc.adjacent_flagged_idx(lines, ref_idx=0, forward=True) is None
        assert svc.adjacent_flagged_idx(lines, ref_idx=9, forward=False) is None


class TestRiskView:
    def _seed_risk(self, db):
        lines = _flag_lines(6)
        lines[0].flag = "reading_speed"                      # low weight
        lines[1].flag = "factual_detail"                     # high weight
        lines[2].confidence = 0.2                            # very unsure, no flag
        lines[3].flag = "factual_detail"
        lines[3].reviewed = True                             # checked: never ranked
        lines[4].confidence = 0.9                            # confident: not ranked
        lines[5].flag = "factual_detail"
        lines[5].en = ""                                     # untranslated: not ranked
        return _seed(db, lines)

    def test_orders_by_combined_score_and_leaves_clean_lines_out(self, isolated_db):
        did = self._seed_risk(isolated_db)
        page = svc.list_review_lines(did, only="risk")
        assert [ln["idx"] for ln in page["lines"]] == [1, 2, 0]
        assert page["total"] == 3 and page["risk_count"] == 3

    def test_a_flag_and_low_confidence_add_up(self, isolated_db):
        lines = _flag_lines(3)
        lines[0].flag = "factual_detail"
        lines[1].flag = "factual_detail"
        lines[1].confidence = 0.1
        did = _seed(isolated_db, lines)
        page = svc.list_review_lines(did, only="risk")
        assert [ln["idx"] for ln in page["lines"]] == [1, 0]


class TestRiskViewNoSpeaker:
    def _seeded(self, db):
        lines = [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh=f"中{i}", en=f"Hi {i}") for i in range(7)]
        lines[0].speaker = "A"
        lines[1].flag = "timing_overlap"      # a flag outranks a blank speaker
        lines[2].speaker_manual = True        # cleared on purpose: needs nothing
        lines[3].reviewed = True              # checked: never ranked
        lines[4].en = ""                      # untranslated: never ranked
        lines[6].speaker = "B"
        return _seed(db, lines)               # idx 5 has no speaker and nothing else against it

    def test_a_blank_speaker_is_listed_after_every_flag(self, isolated_db):
        did = self._seeded(isolated_db)
        page = svc.list_review_lines(did, only="risk")
        assert [ln["idx"] for ln in page["lines"]] == [1, 5]
        assert page["risk_count"] == 2

    def test_a_flagged_line_with_no_speaker_ranks_above_one_with_only_the_flag(self, isolated_db):
        lines = [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh=f"中{i}", en=f"Hi {i}", speaker="A") for i in range(3)]
        lines[0].flag = "timing_overlap"
        lines[1].flag = "timing_overlap"
        lines[1].speaker = None
        did = _seed(isolated_db, lines)
        assert [ln["idx"] for ln in svc.list_review_lines(did, only="risk")["lines"]] == [1, 0]

    def test_a_title_with_no_speakers_lists_no_blank_ones(self, isolated_db):
        did = _seed(isolated_db, _flag_lines(4))
        page = svc.list_review_lines(did, only="risk")
        assert page["lines"] == [] and page["risk_count"] == 0

    def test_taking_the_speaker_takes_the_line_out(self, isolated_db):
        did = self._seeded(isolated_db)
        target = next(ln for ln in isolated_db.load_line_objects(did) if ln.idx == 5)
        target.speaker = "A"
        target.speaker_manual = True
        isolated_db.save_lines(did, [target], fields=("speaker", "speaker_manual"))
        page = svc.list_review_lines(did, only="risk")
        assert [ln["idx"] for ln in page["lines"]] == [1]


class TestAdjacentUnreviewed:
    def _seeded(self, db):
        lines = _flag_lines(6)
        lines[1].reviewed = True
        lines[3].en = ""
        lines[4].reviewed = True
        return _seed(db, lines)

    def test_steps_over_checked_and_untranslated_lines(self, isolated_db):
        did = self._seeded(isolated_db)
        ids = {ln.idx: ln.id for ln in isolated_db.load_line_texts(did)}
        first = svc.adjacent_flagged(did, True, None, 40, "all", "unreviewed")
        assert first["idx"] == 0
        nxt = svc.adjacent_flagged(did, True, ids[0], 40, "all", "unreviewed")
        assert nxt["idx"] == 2
        nxt = svc.adjacent_flagged(did, True, ids[2], 40, "all", "unreviewed")
        assert nxt["idx"] == 5

    def test_backward_and_end(self, isolated_db):
        did = self._seeded(isolated_db)
        ids = {ln.idx: ln.id for ln in isolated_db.load_line_texts(did)}
        assert svc.adjacent_flagged(did, False, ids[5], 40, "all", "unreviewed")["idx"] == 2
        assert svc.adjacent_flagged(did, True, ids[5], 40, "all", "unreviewed")["line_id"] is None

    def test_unknown_kind_is_refused(self, isolated_db):
        did = self._seeded(isolated_db)
        with pytest.raises(InvalidInputError):
            svc.adjacent_flagged(did, True, None, 40, "all", "bogus")


class TestNoSpeaker:
    def _seeded(self, db):
        lines = [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh=f"中{i}", en=f"Hi {i}") for i in range(7)]
        lines[0].speaker = "A"
        lines[2].speaker_manual = True  # cleared on purpose: needs nothing
        lines[3].sfx = True
        lines[4].zh = lines[4].en = ""
        lines[6].speaker = "B"
        return _seed(db, lines)

    def test_counts_only_lines_waiting_for_a_speaker(self, isolated_db):
        did = self._seeded(isolated_db)
        assert svc.list_review_lines(did)["no_speaker_count"] == 2  # idx 1 and 5

    def test_title_with_no_speakers_counts_none(self, isolated_db):
        did = _seed(isolated_db, _flag_lines(4))
        assert svc.list_review_lines(did)["no_speaker_count"] == 0
        assert svc.adjacent_flagged(did, True, None, 40, "all", "no_speaker")["line_id"] is None

    def test_steps_between_lines_that_need_a_speaker(self, isolated_db):
        did = self._seeded(isolated_db)
        ids = {ln.idx: ln.id for ln in isolated_db.load_line_texts(did)}
        assert svc.adjacent_flagged(did, True, ids[0], 40, "all", "no_speaker")["idx"] == 1
        assert svc.adjacent_flagged(did, True, ids[1], 40, "all", "no_speaker")["idx"] == 5
        assert svc.adjacent_flagged(did, False, ids[5], 40, "all", "no_speaker")["idx"] == 1
        assert svc.adjacent_flagged(did, True, ids[5], 40, "all", "no_speaker")["line_id"] is None


SFX_LINES = [Line(idx=0, start=0.0, end=1.0, zh="你好", en="Hello", speaker="A"),
             Line(idx=1, start=1.0, end=2.0, zh="砰", en="door slams", sfx=True, speaker="A")]


class TestSfxPersistence:
    def test_round_trips_through_the_database(self, isolated_db):
        did = isolated_db.create_drama(title_en="SFX", media_type="audio_drama",
                                       content_mode="audio_drama", status="translated")
        isolated_db.save_lines(did, [Line(**{f: getattr(ln, f) for f in core.LINE_FIELDS})
                                     for ln in SFX_LINES])
        loaded = isolated_db.load_line_objects(did)
        assert [ln.sfx for ln in loaded] == [False, True]
        loaded[0].sfx = True
        isolated_db.save_lines(did, loaded)
        assert [ln.sfx for ln in isolated_db.load_line_objects(did)] == [True, True]


class TestShakyView:
    """Whisper's per-line confidence: the `shaky` view lists the doubtful, unchecked lines worst first."""

    def _lines(self, db):
        rows = [(0, 0.9), (1, 0.4), (2, None), (3, 0.1), (4, 0.55), (5, 0.3)]
        did = _seed(db, [Line(idx=i, start=i, end=i + 1, zh=f"中{i}", en=f"E{i}", confidence=c)
                         for i, c in rows])
        checked = db.load_line_objects(did)[5]
        checked.reviewed = True
        db.save_lines(did, [checked], fields=("reviewed",))
        return did

    def test_least_confident_first_and_skips_checked_unknown_and_confident(self, isolated_db):
        did = self._lines(isolated_db)
        page = svc.list_review_lines(did, only="shaky")
        assert [l["zh"] for l in page["lines"]] == ["中3", "中1", "中4"]
        assert [l["confidence"] for l in page["lines"]] == [0.1, 0.4, 0.55]
        assert page["total"] == page["shaky_count"] == 3

    def test_later_pages_keep_the_confidence_order(self, isolated_db):
        did = self._lines(isolated_db)
        second = svc.list_review_lines(did, page=2, page_size=2, only="shaky")
        assert [l["zh"] for l in second["lines"]] == ["中4"]

    def test_unfiltered_view_still_in_line_order(self, isolated_db):
        did = self._lines(isolated_db)
        assert [l["idx"] for l in svc.list_review_lines(did)["lines"]] == list(range(6))

    def test_editing_the_source_text_clears_it(self, isolated_db):
        from services import lines_service
        did = self._lines(isolated_db)
        worst = svc.list_review_lines(did, only="shaky")["lines"][0]
        lines_service.patch_line(did, worst["id"], zh="改了")
        page = svc.list_review_lines(did, only="shaky")
        assert [l["zh"] for l in page["lines"]] == ["中1", "中4"]
        assert next(r for r in isolated_db.load_lines(did) if r["id"] == worst["id"])["confidence"] is None

    def test_editing_only_the_translation_keeps_it(self, isolated_db):
        from services import lines_service
        did = self._lines(isolated_db)
        worst = svc.list_review_lines(did, only="shaky")["lines"][0]
        edited = lines_service.patch_line(did, worst["id"], en="New English")
        assert edited["confidence"] == 0.1


class TestMarks:
    def _seeded(self, db):
        lines = _flag_lines(6)
        lines[0].flag = "factual_detail"
        lines[0].confidence = 0.1              # the highest an unmarked line can score
        lines[2].mark = "mixed"
        lines[4].mark = "wrong"
        lines[4].flag = "reading_speed"
        lines[5].reviewed = True
        return _seed(db, lines)

    def test_counts_filter_and_line_shape(self, isolated_db):
        did = self._seeded(isolated_db)
        page = svc.list_review_lines(did)
        assert page["marked_count"] == 2
        assert [ln["mark"] for ln in page["lines"]] == [None, None, "mixed", None, "wrong", None]
        page = svc.list_review_lines(did, only="marked")
        assert [ln["idx"] for ln in page["lines"]] == [2, 4] and page["total"] == 2

    def test_marked_lines_lead_the_risk_view_and_count_in_it(self, isolated_db):
        did = self._seeded(isolated_db)
        page = svc.list_review_lines(did, only="risk")
        assert [ln["idx"] for ln in page["lines"]] == [4, 2, 0]
        assert page["risk_count"] == 3

    def test_an_unknown_stored_mark_reads_as_none(self, isolated_db):
        did = self._seeded(isolated_db)
        lid = isolated_db.load_line_texts(did)[1].id
        with contextlib.closing(isolated_db.get_conn()) as conn:
            conn.execute("UPDATE lines SET mark = 'later' WHERE id = ?", (lid,))
            conn.commit()
        page = svc.list_review_lines(did)
        assert page["marked_count"] == 2 and page["lines"][1]["mark"] is None
        assert svc.list_review_lines(did, only="marked")["total"] == 2

    def test_adjacent_marked_and_flagged_or_marked(self, isolated_db):
        did = self._seeded(isolated_db)
        ids = {ln.idx: ln.id for ln in isolated_db.load_line_texts(did)}

        def step(forward, from_idx, kind):
            frm = None if from_idx is None else ids[from_idx]
            return svc.adjacent_flagged(did, forward, frm, 40, "all", kind)["idx"]

        assert [step(True, None, "marked"), step(True, 2, "marked"), step(True, 4, "marked")] == [
            2, 4, None]
        assert step(False, 4, "marked") == 2
        assert [step(True, None, "flagged_or_marked"), step(True, 0, "flagged_or_marked"),
                step(True, 2, "flagged_or_marked")] == [0, 2, 4]
        assert step(False, 2, "flagged_or_marked") == 0
        # The older kinds don't see marks.
        assert [step(True, 0, "flagged"), step(True, 1, "unreviewed")] == [4, 2]


class TestLineWords:
    WORDS = [{"word": "𠀀好，", "start": 0.2, "end": 0.6}, {"word": "世界", "start": 0.6, "end": 1.0}]

    def _timed(self, db, zh="𠀀好，世界", start=0.0, end=2.0, words=None):
        from segment_splitting import encode_line_words
        did = _seed(db, [Line(idx=0, start=start, end=end, zh=zh, en="Hi",
                              word_timings=encode_line_words(zh, words or self.WORDS)),
                         Line(idx=1, start=3.0, end=4.0, zh="再见", en="Bye")])
        return did, [r["id"] for r in db.load_lines(did)]

    def test_words_with_code_point_offsets(self, isolated_db):
        did, (lid, _other) = self._timed(isolated_db)
        body = svc.get_line_words(did, lid)
        assert body == {"line_id": lid, "zh": "𠀀好，世界", "words": [
            {"start": 0.2, "end": 0.6, "text": "𠀀好，", "char_start": 0, "char_end": 3},
            {"start": 0.6, "end": 1.0, "text": "世界", "char_start": 3, "char_end": 5}]}

    def test_line_without_words_is_empty(self, isolated_db):
        did, (_lid, other) = self._timed(isolated_db)
        assert svc.get_line_words(did, other)["words"] == []

    def test_text_edit_drops_words(self, isolated_db):
        did, (lid, _other) = self._timed(isolated_db)
        assert isolated_db.update_line_fields_if(did, lid, {"zh": "别的话"}, {"zh": "𠀀好，世界"})
        assert svc.get_line_words(did, lid) == {"line_id": lid, "zh": "别的话", "words": []}

    def test_words_for_other_text_are_never_sent(self, isolated_db):
        # A row whose stored words were heard for other text (a restored backup)
        # must not reach the waveform, even though the column still holds them.
        from segment_splitting import encode_line_words
        did, (lid, _other) = self._timed(isolated_db)
        with contextlib.closing(isolated_db.get_conn()) as conn:
            conn.execute("UPDATE lines SET word_timings = ? WHERE id = ?",
                         (encode_line_words("你好，世界", [{"word": "你好，", "start": 0.2, "end": 0.6},
                                                        {"word": "世界", "start": 0.6, "end": 1.0}]), lid))
            conn.commit()
        assert svc.get_line_words(did, lid)["words"] == []

    def test_words_outside_the_line_time_are_not_sent(self, isolated_db):
        did, (lid, _other) = self._timed(isolated_db, start=5.0, end=7.0)
        assert svc.get_line_words(did, lid)["words"] == []

    def test_unknown_title_and_foreign_line(self, isolated_db):
        did, _ids = self._timed(isolated_db)
        _other_did, (foreign, _x) = self._timed(isolated_db)
        with pytest.raises(NotFoundError):
            svc.get_line_words(999, foreign)
        with pytest.raises(NotFoundError):
            svc.get_line_words(did, foreign)
