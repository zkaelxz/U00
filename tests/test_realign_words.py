"""Re-align words (services/realign_words_service.py): the job that re-hears chosen lines and
stores only their word timings, and its route. A fake aligner; no model, audio or GPU."""

import re
import time

import pytest

import background_jobs
import db
import segment_splitting
import word_align
from core import Line
from services import realign_words_service as svc

TEXTS = ["我们今天去公园", "然后回家吃饭吧", "你好，再见！"]


@pytest.fixture(autouse=True)
def _env(isolated_db, monkeypatch, tmp_path):
    background_jobs.clear_all_jobs()
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"")
    monkeypatch.setattr(svc, "drama_audio_path", lambda *a: str(audio))
    monkeypatch.setattr(word_align, "_check_dependencies", lambda: None)
    monkeypatch.setattr(word_align, "_load_aligner_with_fallback", lambda device: (object(), "cpu"))
    import audio_extract
    monkeypatch.setattr(audio_extract, "extract_audio_slice",
                        lambda src, start, end, out, **k: open(out, "wb").close())
    # Two characters a word and punctuation on its own, as the segmenters cut it, so the
    # test needs no segmenter.
    monkeypatch.setattr(svc, "_tokens", lambda text, language: re.findall(r"\w{1,2}|[^\w\s]", text))
    yield
    background_jobs.clear_all_jobs()


class FakeAligner:
    """Even times inside the slice; `before` runs before each line is aligned."""

    def __init__(self, monkeypatch, before=None, fail_on=()):
        self.calls, self.before, self.fail_on = [], before, fail_on
        monkeypatch.setattr(word_align, "align_words", self)

    def __call__(self, path, words, device="cpu", aligner=None):
        self.calls.append(list(words))
        if self.before:
            self.before(len(self.calls))
        if any(w in self.fail_on for w in words):
            raise RuntimeError("no characters in this segment found in model dictionary")
        return [(w, 0.1 + 0.3 * i, 0.35 + 0.3 * i) for i, w in enumerate(words)]


def _seed(texts=TEXTS):
    did = db.create_drama(title_zh="D", source_language="zh", audio_filename="a.wav")
    db.save_lines(did, [Line(idx=i, start=10.0 * i, end=10.0 * i + 4, zh=t)
                        for i, t in enumerate(texts)])
    return did, [r["id"] for r in db.load_lines(did)]


def _wait(job_id):
    for _ in range(400):
        job = background_jobs.get_status(job_id)
        if job and job["status"] not in ("running", "queued"):
            return job
        time.sleep(0.025)
    raise AssertionError("job did not finish")


def _run(did, ids):
    started = svc.start_realign_words(did, ids)
    job = _wait(started["job_id"])
    assert job["status"] == "done", job
    return job["result"]


def _words(did):
    return [segment_splitting.line_words(ln) for ln in db.load_line_objects(did, with_words=True)]


def test_aligns_each_line_with_absolute_times_inside_it(monkeypatch):
    did, ids = _seed()
    FakeAligner(monkeypatch)
    result = _run(did, ids[:2])
    assert (result["aligned"], result["skipped_changed"], result["failed_count"]) == (2, 0, 0)
    words = _words(did)
    assert [w["word"] for w in words[0]] == ["我们", "今天", "去公", "园"]
    assert words[1][0]["start"] == pytest.approx(10.1) and words[1][-1]["end"] <= 14.0
    assert words[2] is None


def test_punctuation_rides_on_the_word_before_it(monkeypatch):
    did, ids = _seed(["你好，再见！"])
    aligner = FakeAligner(monkeypatch)
    assert _run(did, ids)["aligned"] == 1
    # The aligner only hears the spoken words; the stored ones still spell the whole text.
    assert aligner.calls == [["你好", "再见"]]
    assert [w["word"] for w in _words(did)[0]] == ["你好，", "再见！"]


def test_an_edit_made_while_aligning_is_kept_and_counted(monkeypatch):
    did, ids = _seed()
    old = segment_splitting.encode_line_words(TEXTS[1], [{"word": TEXTS[1], "start": 10.5, "end": 13}])
    lines = db.load_line_objects(did, with_words=True)
    lines[1].word_timings = old
    db.save_lines(did, lines)

    def edit(n):
        if n == 1:   # the user edits line 2's text, and retimes line 3, while line 1 is heard
            # This runs on the job's thread; the user's edit is not the job's write.
            with db.adopt_job_scope(None):
                assert db.update_line_fields_if(did, ids[1], {"zh": "然后回家睡觉吧"}, {})
                assert db.update_line_fields_if(did, ids[2], {"end": 24.5}, {})
    FakeAligner(monkeypatch, before=edit)
    result = _run(did, ids)
    assert (result["aligned"], result["skipped_changed"], result["failed_count"]) == (1, 2, 0)
    rows = db.load_lines(did, with_words=True)
    assert rows[1]["zh"] == "然后回家睡觉吧" and rows[1]["word_timings"] is None
    assert rows[2]["end"] == 24.5 and rows[2]["word_timings"] is None
    assert _words(did)[0]


def test_a_line_deleted_while_aligning_counts_as_changed(monkeypatch):
    did, ids = _seed()

    def delete(n):
        if n == 1:
            with db.adopt_job_scope(None):
                db.save_lines(did, [ln for ln in db.load_line_objects(did) if ln.id != ids[1]])
    FakeAligner(monkeypatch, before=delete)
    result = _run(did, ids)
    assert (result["aligned"], result["skipped_changed"], result["failed_count"]) == (2, 1, 0)
    assert [r["id"] for r in db.load_lines(did)] == [ids[0], ids[2]]


def test_lines_the_aligner_cannot_place_keep_their_words(monkeypatch):
    did, ids = _seed()
    old = segment_splitting.encode_line_words(TEXTS[0], [{"word": TEXTS[0], "start": 0.5, "end": 3}])
    lines = db.load_line_objects(did, with_words=True)
    lines[0].word_timings = old
    db.save_lines(did, lines)
    FakeAligner(monkeypatch, fail_on={"我们"})
    result = _run(did, ids[:2])
    assert (result["aligned"], result["failed_count"]) == (1, 1)
    assert result["errors"] and "line 1" in result["errors"][0]
    assert db.load_lines(did, with_words=True)[0]["word_timings"] == old
    job = background_jobs.get_status(svc.realign_job_id(did))
    from jobs import job_results
    outcome, message = job_results.derive_outcome("done", None, job_results.project_result(job["result"]))
    assert outcome == "partial" and "1 line couldn't be aligned" in message


def test_a_line_too_long_to_align_is_failed_without_cutting_its_audio(monkeypatch):
    did = db.create_drama(title_zh="D", source_language="zh", audio_filename="a.wav")
    db.save_lines(did, [Line(idx=0, start=0.0, end=svc.MAX_LINE_SECONDS + 1, zh=TEXTS[0])])
    aligner = FakeAligner(monkeypatch)
    result = _run(did, [r["id"] for r in db.load_lines(did)])
    assert result["failed_count"] == 1 and aligner.calls == []
    assert "too long" in result["errors"][0]


def test_a_line_with_nothing_to_say_is_failed_not_guessed(monkeypatch):
    did, ids = _seed(["……！"])
    FakeAligner(monkeypatch)
    assert _run(did, ids)["failed_count"] == 1
    assert _words(did) == [None]


def test_cancel_stops_and_keeps_what_was_saved(monkeypatch):
    did, ids = _seed()

    def cancel(n):
        if n == 2:
            background_jobs.request_cancel(svc.realign_job_id(did))
    aligner = FakeAligner(monkeypatch, before=cancel)
    result = _run(did, ids)
    assert len(aligner.calls) == 2 and result["partial"] is True
    # The line never reached is in none of the counts.
    assert (result["aligned"], result["skipped_changed"], result["failed_count"]) == (2, 0, 0)
    assert _words(did)[2] is None


def test_the_outcome_names_lines_left_as_they_were():
    from jobs import job_results
    outcome, message = job_results.derive_outcome(
        "done", None, {"aligned": 4, "skipped_changed": 3, "failed_count": 0, "errors": []})
    assert outcome == "ok"
    assert message == ("Re-aligned the words of 4 line(s). "
                       "3 lines changed while aligning and were left as they were.")
    assert job_results.job_kind("realignwords_7") == "align"
    assert background_jobs.drama_id_of_job("realignwords_7") == 7


def test_missing_dependency_is_refused_up_front_and_in_the_job(monkeypatch):
    did, ids = _seed()

    def missing():
        raise word_align.WordAlignError("Word-level realignment needs: pip install uroman")
    monkeypatch.setattr(word_align, "_check_dependencies", missing)
    from lib.errors import DependencyUnavailableError
    with pytest.raises(DependencyUnavailableError, match="torch, torchaudio and uroman"):
        svc.start_realign_words(did, ids)
    job_id = svc.realign_job_id(did)
    from jobs import job_launch
    job_launch.start_job(job_id, svc.run_realign_words_job, job_id, did, ids, "a.wav", "zh",
                              False, line_fields=("word_timings",))
    result = _wait(job_id)["result"]
    assert result == {"failed_reason": "dependency_missing", "detail": svc.MISSING_DEPENDENCY}


def test_selection_checks():
    from lib.errors import InvalidInputError, NotFoundError
    did, ids = _seed()
    other, other_ids = _seed()
    for bad in ([], [0], ["1"], [ids[0], other_ids[0]], list(range(1, svc.MAX_LINES + 2))):
        with pytest.raises(InvalidInputError):
            svc.start_realign_words(did, bad)
    with pytest.raises(NotFoundError):
        svc.start_realign_words(999, ids)
    assert db.load_lines(did, with_words=True)[0]["word_timings"] is None


# ---- route ---------------------------------------------------------------------------

URL = "/api/review-jobs/dramas/{}/realign-words"


def test_route_starts_the_job(local_client, monkeypatch):
    did, ids = _seed()
    FakeAligner(monkeypatch)
    r = local_client.post(URL.format(did), json={"line_ids": ids[:1]})
    assert r.status_code == 200, r.text
    assert r.json() == {"job_id": f"realignwords_{did}", "drama_id": did, "line_count": 1}
    _wait(f"realignwords_{did}")


def test_route_refuses_another_titles_lines_and_the_cap(local_client, monkeypatch):
    did, ids = _seed()
    other, other_ids = _seed()
    r = local_client.post(URL.format(did), json={"line_ids": other_ids})
    assert r.status_code == 422, r.text
    assert "aren't in this title" in r.json()["error"]["message"]
    r = local_client.post(URL.format(did), json={"line_ids": list(range(1, 202))})
    assert r.status_code == 422
    assert local_client.post(URL.format(99999), json={"line_ids": [1]}).status_code == 404
    assert background_jobs.get_status(f"realignwords_{did}") is None
