"""
Tests for services/jobs_service.py -- Migration Slice 8's read-only,
cross-process job list, reading db.job_records (Migration Slice 7's
mirror) rather than background_jobs.py's own in-memory state.
"""

import contextlib
import os
import time

import db
from services import jobs_service
from jobs import job_results
from lib.errors import NotFoundError

import pytest


class TestListJobs:
    def test_empty_when_no_jobs_recorded(self, isolated_db):
        assert jobs_service.list_jobs() == []

    def test_lists_a_recorded_job(self, isolated_db):
        db.save_job_record("j1", status="running", progress=0.5, description="Translating")
        jobs = jobs_service.list_jobs()
        assert len(jobs) == 1
        assert jobs[0]["job_id"] == "j1"
        assert jobs[0]["status"] == "running"
        assert jobs[0]["description"] == "Translating"

    def test_redacts_a_secret_in_the_error_field(self, isolated_db):
        db.save_job_record("j1", status="error", error="failed with key sk-ABCDEFGHIJKLMNOP12345")
        jobs = jobs_service.list_jobs()
        assert "sk-ABCDEFGHIJKLMNOP12345" not in jobs[0]["error"]

    def test_scrubs_urls_from_the_error_and_message_fields(self, isolated_db):
        db.save_job_record("j1", status="error",
                           error="GET https://internal.example/x?token=abc failed",
                           message="fetching http://10.0.0.5/secret")
        job = jobs_service.list_jobs()[0]
        assert job["error"] == "GET [URL] failed"
        assert job["message"] == "fetching [URL]"

    def test_done_job_without_result_is_ok(self, isolated_db):
        db.save_job_record("j1", status="done")
        job = jobs_service.list_jobs()[0]
        assert job["result"] is None
        assert job["outcome"] == "ok"


def _run_job_with_result(job_id, result):
    import time
    import background_jobs
    from jobs import job_launch
    job_launch.start_job(job_id, lambda: background_jobs.set_result(job_id, result))
    deadline = time.time() + 3
    while (background_jobs.get_status(job_id) or {}).get("status") not in ("done", "error"):
        assert time.time() < deadline
        time.sleep(0.01)


def _wait_until_finished(job_id):
    import time
    import background_jobs
    deadline = time.time() + 3
    while (background_jobs.get_status(job_id) or {}).get("status") in ("queued", "running"):
        assert time.time() < deadline
        time.sleep(0.01)


def test_a_job_cancelled_while_queued_still_lists_as_cancelled(isolated_db):
    """A bulk run, a URL download and a Live session stop a child still
    waiting for the GPU with cancel_queued; the cancelled run must stay
    listed (latest run per id), not vanish from the Jobs page."""
    import threading
    import background_jobs
    from jobs import job_launch, job_runner
    release = threading.Event()
    job_launch.start_job("transcribe_1", lambda: release.wait(5), gpu_touching=True)
    try:
        job_launch.start_job("transcribe_2", lambda: None, gpu_touching=True)
        assert background_jobs.get_status("transcribe_2")["status"] == "queued"
        assert background_jobs.cancel_queued("transcribe_2") is True
        listed = {j["job_id"]: j for j in jobs_service.list_jobs()}
        assert listed["transcribe_2"]["status"] == "cancelled"
        assert listed["transcribe_2"]["outcome"] == "cancelled"
    finally:
        release.set()
        job_runner.wait_for_job_threads(5)


class TestJobResults:
    def test_failed_transcribe_result_is_failed_and_redacted(self, isolated_db):
        _run_job_with_result("transcribe_1", {
            "failed_reason": "model_download",
            "detail": "could not fetch /home/someone/models/large-v3 with key sk-ABCDEFGHIJKLMNOP12345"})
        job = jobs_service.get_job("transcribe_1")
        assert job["status"] == "error"
        assert job["outcome"] == "failed"
        for text in (job["outcome_message"], job["error"]):
            assert "sk-ABCDEFGHIJKLMNOP12345" not in text
            assert "/home/someone" not in text
            assert "downloaded" in text

    def test_result_survives_a_restart(self, isolated_db):
        from jobs import job_table
        _run_job_with_result("translate_2", {"errors": ["batch 1: timeout"], "cap_reached": None,
                                             "lines_replaced": True})
        job_table._jobs.clear()  # the owning process is gone
        job = jobs_service.get_job("translate_2")
        assert job["result"]["lines_replaced"] is True
        assert job["result"]["errors"] == ["batch 1: timeout"]
        assert job["outcome"] == "partial"

    def test_no_path_url_or_unlisted_key_in_result(self, isolated_db):
        _run_job_with_result("dub_3", {
            "failed_reason": "empty", "detail": r"C:\Users\alex\Videos\ep1.mp4 at https://x.example/a?k=1",
            "output_path": "/srv/library/1/out.wav", "segments": [{"start": 0}]})
        result = jobs_service.get_job("dub_3")["result"]
        text = str(result)
        assert "output_path" not in result and "segments" not in result
        assert "Users" not in text and "/srv" not in text and "x.example" not in text

    def test_outcomes_per_job_shape(self):
        d = job_results.derive_outcome
        assert d("done", None, {"failed_reason": "cancelled"})[0] == "cancelled"
        assert d("done", None, {"failed_reason": "empty_kept_existing",
                                "existing_line_count": 4})[0] == "kept_existing"
        assert d("done", None, {"fixed_count": 2, "total_flagged": 3, "errors": ["x"],
                                "cap_reached": None})[0] == "partial"
        assert d("done", None, {"fixed_count": 3, "total_flagged": 3, "errors": [],
                                "cap_reached": None}) == ("ok", "Fixed 3 of 3 flagged line(s).")
        assert d("done", None, {"errors": [], "cap_reached": 1.5})[0] == "partial"
        assert d("done", None, {"stats": {}, "partial": True})[0] == "partial"
        assert d("cancelled", None, None)[0] == "cancelled"
        assert d("error", "boom", None) == ("failed", "boom")
        assert d("running", None, None) == (None, None)

    def test_a_failed_reason_without_a_status_sentence_still_says_what_failed(self):
        d = job_results.derive_outcome
        for reason in job_results.RESULT_ONLY_REASON_MESSAGES:
            outcome, message = d("done", None, {"failed_reason": reason})
            assert outcome == "failed" and message != "The job did not finish."
        assert d("done", None, {"failed_reason": "not_applied", "detail": "A line changed."}) == (
            "failed", "Nothing was changed. A line changed.")

    def test_a_translate_run_that_wrote_nothing_after_errors_is_failed_not_done(self):
        d = job_results.derive_outcome
        projected = job_results.project_result({"errors": ["batch 1: rate limited"], "translated_count": 0})
        assert d("done", None, projected) == ("failed", "Nothing was translated. First problem: batch 1: rate limited")
        some = job_results.project_result({"errors": ["batch 2: rate limited"], "translated_count": 7})
        assert d("done", None, some)[0] == "partial"
        assert d("done", None, job_results.project_result({"errors": [], "translated_count": 0}))[0] == "ok"

    def test_transcribe_warnings_are_partial(self):
        for key in ("gpu_fallback", "word_align_error", "forced_align_error",
                    "coverage_warning"):
            result = job_results.project_result({"line_count": 5, key: "boom"})
            assert result[key] == "boom"
            outcome, message = job_results.derive_outcome("done", None, result)
            assert outcome == "partial" and "boom" in message
        assert "CPU" in job_results.derive_outcome("done", None, {"gpu_fallback": "x"})[1]
        outcome, message = job_results.derive_outcome(
            "done", None, {"flags_needing_recheck": [7]})
        assert outcome == "partial" and "recheck" in message
        assert job_results.derive_outcome("done", None, {"line_count": 5, "gpu_fallback": None})[0] == "ok"
        notice = "Transcription ran on the CPU because the GPU couldn't be used (x). This was slower than on the GPU."
        result = job_results.project_result({"line_count": 5, "gpu_fallback": "x", "device_notice": notice})
        assert job_results.derive_outcome("done", None, result) == ("partial", notice)

    def test_a_run_with_no_name_hint_says_so_and_stays_ok(self):
        note = "Whisper heard this with no glossary names or novel text to go on."
        result = job_results.project_result({"line_count": 5, "prompt_note": note})
        assert job_results.derive_outcome("done", None, result) == ("ok", note)

    def test_prompt_note_names_only_what_whisper_was_given(self):
        from services import transcribe_service
        note = transcribe_service._prompt_note
        assert "no glossary names" in note({"raw_backend": "whisper", "run_config": {"initial_prompt": " "}})
        given = note({"raw_backend": "whisper", "run_config": {"initial_prompt": "沈清疑。"}})
        assert "name hint" in given and "沈清疑" not in given
        assert note({"raw_backend": "qwen3_asr", "run_config": {"initial_prompt": ""}}) is None

    def test_transcribe_stage_seconds_keep_only_the_recorded_known_stages(self):
        result = job_results.project_result({"line_count": 5, "stage_seconds": {
            "separate": 12.345, "transcribe": 80, "align": True, "load": -1, "C:/secret": 3, "decode_vad": "x"}})
        assert result["stage_seconds"] == {"separate": 12.35, "transcribe": 80}
        assert "stage_seconds" not in job_results.project_result({"line_count": 5, "stage_seconds": {}})

    def test_cancelled_bulk_run_is_cancelled(self):
        assert job_results.derive_outcome("done", None, {"status": "cancelled"})[0] == "cancelled"

    def test_a_cancelled_bulk_review_pass_is_not_called_a_translation(self, isolated_db):
        for job_id, text in (("bulk_translate_4", "The bulk translation was cancelled."),
                             ("bulk_flag_4", "The job was cancelled."),
                             ("bulk_consistency_4", "The job was cancelled.")):
            db.save_job_record(job_id, status="done",
                               result_json=job_results.project_result_json({"status": "cancelled"}))
            job = jobs_service.get_job(job_id)
            assert (job["outcome"], job["outcome_message"]) == ("cancelled", text)

    def test_translate_error_dicts_are_formatted(self):
        result = job_results.project_result({"errors": [
            {"batch_index": 0, "lines": [2, 3], "error": "timeout with key sk-ABCDEFGHIJKLMNOP12345"},
            {"batch_index": 1, "lines": [7], "error": "bad json"}]})
        assert result["errors"][0].startswith("lines 3-4: timeout")
        assert "sk-ABCDEFGHIJKLMNOP12345" not in result["errors"][0]
        assert result["errors"][1] == "line 8: bad json"

    def test_a_narration_error_names_its_line(self):
        result = job_results.project_result({"errors": [
            {"line_idx": 4, "error": "This speaker has no voice set up."}]})
        assert result["errors"] == ["line 5: This speaker has no voice set up."]

    def test_redaction_survives_getuser_failure(self, monkeypatch):
        import getpass

        def boom():
            raise OSError("no user")
        monkeypatch.setattr(getpass, "getuser", boom)
        result = job_results.project_result({"detail": "at /home/x/models/m.bin sk-ABCDEFGHIJKLMNOP12345"})
        assert "/home/x" not in result["detail"] and "sk-ABCDEFGHIJKLMNOP12345" not in result["detail"]

    def test_projection_failure_still_mirrors_status(self, isolated_db, monkeypatch):
        def broken(_result):
            raise RuntimeError("projection broke")
        monkeypatch.setattr(job_results, "project_result_json", broken)
        _run_job_with_result("j_broken", {"line_count": 1})
        job = jobs_service.get_job("j_broken")
        assert job["status"] == "done" and job["result"] is None

    def test_oversized_result_is_capped(self):
        out = job_results.project_result({"errors": ["e" * 400] * 500})
        assert len(str(out)) <= 9000


class TestFallbackAndBulkProjection:
    SECRET = "sk-ABCDEFGHIJKLMNOP12345"

    def test_fallbacks_projected_as_engine_names_and_counts_only(self):
        events = [{"from": "claude", "to": "deepseek", "reason": "RateLimitError",
                   "detail": f"429 with {self.SECRET}"}] * 2
        out = job_results.project_result({"errors": [], "fallbacks": events})
        assert out["fallbacks"] == [{"from": "claude", "to": "deepseek", "count": 2}]
        assert self.SECRET not in str(out) and "429" not in str(out)
        # Stable on re-projection (a stored row is re-projected on read).
        assert job_results.project_result(out)["fallbacks"] == out["fallbacks"]

    def test_fallback_shows_in_outcome_message(self):
        out = job_results.project_result({"errors": [],
                                           "fallbacks": [{"from": "claude", "to": "gemini"}]})
        outcome, msg = job_results.derive_outcome("done", None, out)
        assert outcome == "ok" and "claude to gemini" in msg

    def test_speaker_count_hint_shows_in_outcome_without_making_it_partial(self):
        out = job_results.project_result({"speaker_count_hint": "Only 2 speakers found."})
        outcome, msg = job_results.derive_outcome("done", None, out)
        assert outcome == "ok" and "Only 2 speakers found." in msg

    def test_a_capped_source_match_check_shows_in_outcome_without_making_it_partial(self):
        from services import workspace_job_service
        out = job_results.project_result({"errors": [], "translated_count": 3,
                                           "judge_skipped": workspace_job_service.JUDGE_CAP_SKIPPED})
        outcome, msg = job_results.derive_outcome("done", None, out)
        assert outcome == "ok"
        assert "engine check in Source match was skipped because the cost cap was reached" in msg

    def test_a_skipped_source_match_check_gives_its_reason_without_making_it_partial(self):
        from services import workspace_job_service
        out = job_results.project_result({"errors": [], "translated_count": 3,
                                           "source_match_skipped": workspace_job_service.SOURCE_MATCH_UNAVAILABLE})
        outcome, msg = job_results.derive_outcome("done", None, out)
        assert outcome == "ok"
        assert "Ollama did not answer or bge-m3 is not installed on it" in msg

    def _bulk(self, **kw):
        base = {"translated": [], "skipped_running": [], "skipped_no_key": [],
                "skipped_no_lines": [], "skipped_cap": [], "skipped_engine_changed": [],
                "errors": {}}
        base.update(kw)
        return base

    def test_bulk_every_drama_failed_is_failed(self):
        out = job_results.project_result(self._bulk(errors={3: f"bad key {self.SECRET}"}))
        assert out["bulk"]["failed"][0]["drama_id"] == 3
        assert self.SECRET not in str(out)
        assert job_results.derive_outcome("done", None, out)[0] == "failed"

    def test_bulk_all_skipped_is_failed(self):
        out = job_results.project_result(self._bulk(skipped_no_key=[1, 2]))
        assert out["bulk"]["skipped"]["no_key"] == {"count": 2, "drama_ids": [1, 2]}
        assert job_results.derive_outcome("done", None, out)[0] == "failed"

    def test_bulk_some_failed_is_partial(self):
        out = job_results.project_result(self._bulk(translated=[1], errors={2: "boom"}))
        outcome, msg = job_results.derive_outcome("done", None, out)
        assert outcome == "partial" and "1 failed" in msg

    def test_bulk_all_translated_is_ok(self):
        out = job_results.project_result(self._bulk(translated=[1, 2]))
        assert job_results.derive_outcome("done", None, out)[0] == "ok"

    def test_bulk_projection_is_bounded_and_survives_storage(self, isolated_db):
        result = self._bulk(translated=list(range(100)),
                            errors={i: "x" * 900 for i in range(100, 150)})
        db.save_job_record("b1", status="done",
                           result_json=job_results.project_result_json(result))
        job = jobs_service.get_job("b1")
        bulk = job["result"]["bulk"]
        assert bulk["translated_count"] == 100 and len(bulk["translated_ids"]) <= 20
        assert bulk["failed_count"] == 50
        assert all(len(f["error"]) <= 120 for f in bulk["failed"])
        assert job["outcome"] == "partial"

    def test_bulk_with_chinese_errors_is_trimmed_never_dropped(self, isolated_db):
        result = self._bulk(errors={i: "密钥已被撤销" * 20 for i in range(20)},
                            skipped_no_key=list(range(100, 120)))
        out = job_results.project_result(result)
        import json
        assert len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= 8000
        assert out["bulk"]["failed_count"] == 20
        assert all(len(f["error"].encode("utf-8")) <= 120 for f in out["bulk"]["failed"])
        assert job_results.derive_outcome("done", None, out)[0] == "failed"
        db.save_job_record("b2", status="done", result_json=job_results.project_result_json(result))
        assert jobs_service.get_job("b2")["outcome"] == "failed"

    def test_bulk_partly_translated_drama_is_partial(self):
        out = job_results.project_result(self._bulk(partial={4: "batch errors"}))
        assert out["bulk"]["partial"] == [{"drama_id": 4, "reason": "batch errors"}]
        assert job_results.derive_outcome("done", None, out)[0] == "partial"

    def test_bulk_stopped_by_a_failure_streak_says_why(self, isolated_db):
        result = self._bulk(errors={1: "bad key", 2: "bad key", 3: "bad key"},
                            stopped="Stopped: 3 titles in a row failed")
        out = job_results.project_result(result)
        outcome, msg = job_results.derive_outcome("done", None, out)
        assert outcome == "failed" and msg.endswith("Stopped: 3 titles in a row failed.")
        # Also once stored and read back.
        db.save_job_record("b3", status="done", result_json=job_results.project_result_json(result))
        assert jobs_service.get_job("b3")["outcome_message"] == msg

    def test_kept_your_edit_as_a_count_or_a_list_of_ids(self):
        # Re-segment and the off-peak batch store a count; Fix flagged stores line ids.
        for kept in (2, [7, 9]):
            outcome, msg = job_results.derive_outcome("done", None, {"kept_your_edit": kept})
            assert outcome == "ok" and msg.startswith("2 line(s) edited while it ran")

    def test_bulk_cancelled(self):
        out = job_results.project_result(self._bulk(cancelled=True))
        assert out["bulk"]["cancelled"] is True
        assert job_results.derive_outcome("done", None, out)[0] == "cancelled"
        out = job_results.project_result(self._bulk(translated=[1], cancelled=True))
        assert job_results.derive_outcome("done", None, out)[0] == "partial"


class TestGetJob:
    def test_returns_a_recorded_job(self, isolated_db):
        db.save_job_record("j1", status="queued")
        assert jobs_service.get_job("j1")["status"] == "queued"

    def test_raises_not_found_for_an_unknown_job(self, isolated_db):
        with pytest.raises(NotFoundError):
            jobs_service.get_job("nope")

    def test_a_job_that_finishes_mid_read_does_not_show_its_start_message(self, isolated_db,
                                                                         monkeypatch):
        import background_jobs
        db.save_job_record("fin_race", status="running", message="Starting...")
        stale = db.get_job_record("fin_race")
        db.save_job_record("fin_race", status="done", message="Finished")
        monkeypatch.setattr(background_jobs, "get_status",
                            lambda job_id: {"status": "done", "progress": 1.0})
        out = jobs_service._with_live_progress(stale)
        assert out["status"] == "done"
        assert out["message"] == "Finished"


class TestDeleteJobs:
    def test_deletes_finished_job_memory_and_row(self, isolated_db):
        import background_jobs
        _run_job_with_result("fin", {})
        db.save_job_record("fin", status="done")
        assert jobs_service.delete_job("fin", confirm=True) == {"job_id": "fin", "deleted": True}
        assert db.get_job_record("fin") is None
        assert background_jobs.get_status("fin") is None

    @pytest.mark.parametrize("status", ["queued", "running"])
    def test_active_job_refused(self, isolated_db, status):
        from lib.errors import ConflictError
        db.save_job_record("act", status=status)
        with pytest.raises(ConflictError):
            jobs_service.delete_job("act", confirm=True)
        assert db.get_job_record("act") is not None

    def test_unknown_and_unconfirmed(self, isolated_db):
        from lib.errors import InvalidInputError
        with pytest.raises(NotFoundError):
            jobs_service.delete_job("nope", confirm=True)
        db.save_job_record("f", status="error")
        with pytest.raises(InvalidInputError):
            jobs_service.delete_job("f")
        assert db.get_job_record("f") is not None

    def test_a_run_started_after_the_check_is_not_deleted(self, isolated_db, monkeypatch):
        """Between delete_job's "is it finished?" check and the delete, a new
        run of the same id starts: it must stay listed, running and
        cancellable."""
        import threading
        import background_jobs
        from jobs import job_launch
        from lib.errors import ConflictError
        _run_job_with_result("race", {})
        go = threading.Event()
        real = jobs_service._is_finished

        def finished_then_restarted(record):
            seen = real(record)
            job_launch.start_job("race", lambda: go.wait(5))
            return seen

        monkeypatch.setattr(jobs_service, "_is_finished", finished_then_restarted)
        try:
            with pytest.raises(ConflictError):
                jobs_service.delete_job("race", confirm=True)
            assert background_jobs.get_status("race")["status"] == "running"
            assert db.get_job_record("race")["status"] == "running"
        finally:
            go.set()
            _wait_until_finished("race")

    def test_a_run_that_also_finished_after_the_check_keeps_its_result(self, isolated_db,
                                                                        monkeypatch):
        import time
        import background_jobs
        from lib.errors import ConflictError
        _run_job_with_result("race3", {"run": 1})
        real = jobs_service._is_finished

        def finished_then_rerun(record):
            seen = real(record)
            time.sleep(0.01)
            _run_job_with_result("race3", {"run": 2})
            return seen

        monkeypatch.setattr(jobs_service, "_is_finished", finished_then_rerun)
        with pytest.raises(ConflictError):
            jobs_service.delete_job("race3", confirm=True)
        assert background_jobs.get_status("race3")["result"] == {"run": 2}
        assert db.get_job_record("race3") is not None

    def test_clear_finished_skips_a_run_restarted_after_the_check(self, isolated_db, monkeypatch):
        import threading
        import background_jobs
        from jobs import job_launch
        _run_job_with_result("race2", {})
        go = threading.Event()
        real = jobs_service._is_finished

        def finished_then_restarted(record):
            seen = real(record)
            job_launch.start_job("race2", lambda: go.wait(5))
            return seen

        monkeypatch.setattr(jobs_service, "_is_finished", finished_then_restarted)
        try:
            assert jobs_service.clear_finished_jobs(confirm=True) == {"deleted_count": 0}
            assert background_jobs.get_status("race2")["status"] == "running"
            assert db.get_job_record("race2")["status"] == "running"
        finally:
            go.set()
            _wait_until_finished("race2")

    def test_clear_finished_leaves_active(self, isolated_db):
        for jid, st in (("a", "done"), ("b", "error"), ("c", "cancelled"),
                        ("d", "running"), ("e", "queued")):
            db.save_job_record(jid, status=st)
        assert jobs_service.clear_finished_jobs(confirm=True) == {"deleted_count": 3}
        assert {r["job_id"] for r in db.list_job_records()} == {"d", "e"}


class TestJobKindAndDramaId:
    def test_every_drama_prefix_has_a_kind(self):
        import background_jobs
        assert set(job_results.JOB_KIND_BY_PREFIX) == set(background_jobs.DRAMA_JOB_PREFIXES)

    @pytest.mark.parametrize("prefix", sorted(job_results.JOB_KIND_BY_PREFIX))
    def test_prefix_table(self, prefix):
        expected = job_results.JOB_KIND_BY_PREFIX[prefix]
        assert expected in ("transcribe", "translate", "align", "dub", "export",
                            "review", "import", "other")
        assert job_results.job_kind(f"{prefix}12") == expected

    @pytest.mark.parametrize("job_id, kind", [
        ("translate_5", "translate"), ("bulk_translate_5", "translate"),
        ("retranscribe_5", "transcribe"), ("transcribe_5", "transcribe"),
        ("fixflag_5", "review"), ("burned_video_5", "export"),
        ("dubbed_video_5", "export"), ("export_video_5", "export"),
        ("sourceimport_5", "import"), ("resplit_5", "align"),
    ])
    def test_known_ids(self, job_id, kind):
        assert job_results.job_kind(job_id) == kind

    @pytest.mark.parametrize("job_id", ["mystery_5", "translate_", "translate_x", "xtranslate_5",
                                        "", None])
    def test_unknown_ids_are_other(self, job_id):
        assert job_results.job_kind(job_id) == "other"

    def test_record_carries_drama_id_and_kind(self, isolated_db):
        db.save_job_record("translate_7", status="done")
        db.save_job_record("mystery_7", status="done")
        by_id = {j["job_id"]: j for j in jobs_service.list_jobs()}
        assert (by_id["translate_7"]["drama_id"], by_id["translate_7"]["kind"]) == (7, "translate")
        assert (by_id["mystery_7"]["drama_id"], by_id["mystery_7"]["kind"]) == (None, "other")

    def test_schema_round_trip(self, isolated_db):
        from api.schemas import JobRecord
        db.save_job_record("dub_9", status="running")
        data = JobRecord(**jobs_service.get_job("dub_9")).model_dump(mode="json")
        assert (data["drama_id"], data["kind"]) == (9, "dub")
        assert JobRecord(**data).model_dump(mode="json") == data
        legacy = JobRecord(job_id="x", status="done", updated_at=1.0)
        assert (legacy.drama_id, legacy.kind) == (None, "other")


class TestJobPage:
    @pytest.mark.parametrize("prefix", sorted(job_results.JOB_KIND_BY_PREFIX))
    def test_every_drama_prefix_is_a_title_job(self, prefix):
        assert jobs_service.job_page(f"{prefix}12") == "title"

    @pytest.mark.parametrize("job_id, page", [
        ("sources_search", "sources"), ("sources_series_nyaa", "sources"),
        ("sources_url_preview", "sources"), ("sources_save", "sources"),
        ("sources_signin_site", "sources"), ("sources_tiertest_site", "sources"),
        ("sources_stagecheck_site", "sources"),
        ("sources_url_preflight", "sources"), ("sources_url_identify", "sources"),
        ("sources_chapter_check", "sources"),
        ("live_0123abcd", "live"),
        ("library_backup", "settings"), ("library_db_backup", "settings"),
        ("library_user_backup", "settings"), ("library_auto_backup", "settings"),
        ("deno_install", "diagnostics"), ("upgrade_check", "diagnostics"),
        ("benchmark_lab", None), ("bulk_series_translate", None),
        ("library_export_zip", None), ("mystery_5", None), ("translate_x", None), ("", None),
        (None, None),
    ])
    def test_ids(self, job_id, page):
        assert jobs_service.job_page(job_id) == page

    def test_record_and_schema_carry_page_only(self, isolated_db):
        from api.schemas import JobRecord
        db.save_job_record("sources_search", status="done")
        db.save_job_record("translate_7", status="done")
        by_id = {j["job_id"]: j for j in jobs_service.list_jobs()}
        assert by_id["sources_search"]["page"] == "sources"
        assert by_id["translate_7"]["page"] == "title"
        data = JobRecord(**by_id["sources_search"]).model_dump(mode="json")
        assert data["page"] == "sources" and JobRecord(**data).model_dump(mode="json") == data
        assert JobRecord(job_id="x", status="done", updated_at=1.0).page is None


def test_cancel_reaches_another_processes_run_past_a_finished_one_here(isolated_db):
    """A member's run of this id finished here; the CLI (another process,
    no starter) now runs it. Cancelling the CLI's run must flag its row,
    not be refused because the finished run here had another starter."""
    from jobs import job_table
    from jobs import job_store
    job_id = "translate_77"
    with job_table._lock:
        job_table._jobs[job_id] = {"status": "done", "owner_user_id": 5,
                                         "started_at": 1.0, "finished_at": 2.0}
    try:
        db.save_job_record(job_id, "running", started_at=3.0, owner_user_id=None,
                           owner_pid=os.getppid())
        out = jobs_service.cancel_job(job_id, principal=None)
        assert out["cancel_requested"] is True
        assert db.get_job_record(job_id)["cancel_requested"]
        assert job_store.row_cancel_time(job_id) is not None
    finally:
        with job_table._lock:
            job_table._jobs.pop(job_id, None)


class TestListJobsReadsTheRecordsOnce:
    """GET /api/jobs is polled while the Jobs page is open: one job_records
    scan per call, whatever the job count, and none for the stale sweep
    when nothing is queued or running."""

    @staticmethod
    def _count_scans(monkeypatch):
        scans = []
        real = db.list_job_records
        monkeypatch.setattr(db, "list_job_records", lambda *a: (scans.append(1), real(*a))[1])
        return scans

    def test_finished_jobs_cost_one_scan_and_no_sweep(self, isolated_db, monkeypatch):
        from jobs import job_store
        for n in range(25):
            db.save_job_record(f"j{n}", status="done")
        swept = []
        real_sweep = job_store.sweep_dead_owners
        monkeypatch.setattr(job_store, "sweep_dead_owners",
                            lambda *a, **k: (swept.append(1), real_sweep(*a, **k))[1])
        scans = self._count_scans(monkeypatch)
        assert len(jobs_service.list_jobs()) == 25
        assert scans == [1] and swept == []

    def test_a_live_running_job_is_swept_from_the_same_scan(self, isolated_db, monkeypatch):
        import threading
        import background_jobs
        from jobs import job_launch, job_store
        gate = threading.Event()
        assert job_launch.start_job("live_one", gate.wait, 10)
        try:
            for n in range(10):
                db.save_job_record(f"old{n}", status="done")
            scanned, swept = [], []
            real_scan, real_sweep = db.list_job_records, job_store.sweep_dead_owners
            monkeypatch.setattr(db, "list_job_records",
                                lambda *a: scanned.append(real_scan(*a)) or scanned[-1])
            monkeypatch.setattr(job_store, "sweep_dead_owners", lambda stale, records=None: (
                swept.append(records), real_sweep(stale, records=records))[1])
            listed = {j["job_id"]: j["status"] for j in jobs_service.list_jobs()}
            assert listed["live_one"] == "running" and len(listed) == 11
            assert len(scanned) == 1 and len(swept) == 1 and swept[0] is scanned[0]
        finally:
            gate.set()
            background_jobs.clear_job("live_one")

    def test_a_job_whose_worker_died_does_not_list_as_running(self, isolated_db):
        """The sweep marks this process's lost worker failed after the rows
        were read, so the list reads them again."""
        import threading
        import background_jobs
        from jobs import job_launch, job_runner, job_table
        release = threading.Event()
        assert job_launch.start_job("lost_one", release.wait, 10)
        try:
            dead = threading.Thread(target=lambda: None)
            dead.start()
            dead.join()
            with job_table._lock:
                job_table._workers["lost_one"] = (job_table._jobs["lost_one"], dead)
            assert db.get_job_record("lost_one")["status"] == "running"
            job = {j["job_id"]: j for j in jobs_service.list_jobs()}["lost_one"]
            assert (job["status"], job["error"]) == ("error", job_runner.WORKER_LOST_MESSAGE)
        finally:
            release.set()
            assert job_runner.wait_for_job_threads(5.0)
            background_jobs.clear_job("lost_one")

    def test_a_row_another_poll_closed_after_this_read_is_not_listed_running(
            self, isolated_db, monkeypatch):
        """Two polls at once: this one reads the rows, the other's sweep closes
        a dead owner's row, and this one's sweep then finds nothing to close.
        It must still not list the row as running."""
        import subprocess
        import sys
        from jobs import job_store, job_table
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait(timeout=30)
        db.save_job_record("dead_two", "running", owner_pid=gone.pid)
        real_scan = db.list_job_records
        scans = []

        def scan_then_other_poll_sweeps(*a):
            rows = real_scan(*a)
            scans.append(1)
            if len(scans) == 1:
                assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS) == 1
            return rows
        monkeypatch.setattr(db, "list_job_records", scan_then_other_poll_sweeps)
        job = jobs_service.list_jobs()[0]
        assert (job["job_id"], job["status"]) == ("dead_two", "cancelled")

    def test_a_worker_another_poll_reconciled_after_this_read_is_not_listed_running(
            self, isolated_db, monkeypatch):
        import threading
        import background_jobs
        from jobs import job_launch, job_runner, job_table
        release = threading.Event()
        assert job_launch.start_job("lost_two", release.wait, 10)
        try:
            dead = threading.Thread(target=lambda: None)
            dead.start()
            dead.join()
            real_scan = db.list_job_records
            scans = []

            def scan_then_other_poll_reconciles(*a):
                rows = real_scan(*a)
                if not scans:
                    with job_table._lock:
                        job_table._workers["lost_two"] = (job_table._jobs["lost_two"], dead)
                    assert job_runner.reconcile_dead_workers() == ["lost_two"]
                scans.append(1)
                return rows
            monkeypatch.setattr(db, "list_job_records", scan_then_other_poll_reconciles)
            job = {j["job_id"]: j for j in jobs_service.list_jobs()}["lost_two"]
            assert job["status"] == "error"
        finally:
            release.set()
            assert job_runner.wait_for_job_threads(5.0)
            background_jobs.clear_job("lost_two")

    def test_a_dead_owners_row_still_lists_as_interrupted(self, isolated_db, monkeypatch):
        """The sweep closing a row is the one case that reads the rows again,
        so the list never shows a row the sweep just closed as running."""
        import subprocess
        import sys
        import background_jobs
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait(timeout=30)
        db.save_job_record("dead_one", "running", owner_pid=gone.pid)
        scans = self._count_scans(monkeypatch)
        job = jobs_service.list_jobs()[0]
        assert (job["job_id"], job["status"]) == ("dead_one", "cancelled")
        assert job["error"] == background_jobs.INTERRUPTED_MESSAGE
        assert len(scans) == 2

    def test_the_account_names_are_read_once_per_list_and_still_redacted(
            self, isolated_db, monkeypatch):
        import getpass
        for n in range(20):
            db.save_job_record(f"e{n}", status="error", error=f"run {n} failed for zoya",
                               message="zoya was here")
        calls = []
        monkeypatch.setattr(getpass, "getuser", lambda: calls.append(1) or "zoya")
        jobs = jobs_service.list_jobs()
        assert len(jobs) == 20 and len(calls) == 1
        assert all("zoya" not in (j["error"] + j["message"]) for j in jobs)
        # Outside a list, each redaction reads the names afresh.
        monkeypatch.setattr(getpass, "getuser", lambda: calls.append(1) or "yuki")
        assert jobs_service.get_job("e0")["message"] == "zoya was here"


def test_an_unchanged_job_list_is_not_swept_again_at_once(isolated_db, monkeypatch):
    """GET /api/jobs is polled: rows unchanged since a sweep that closed
    nothing are not probed again until they change."""
    sweeps = []
    monkeypatch.setattr(jobs_service, "_quiet_sweep", (None, 0.0))
    monkeypatch.setattr(jobs_service, "sweep_stale_job_records",
                        lambda records=None: sweeps.append(1) or 0)
    db.save_job_record("elsewhere", status="running", owner_pid=os.getppid())
    jobs_service.list_jobs()
    jobs_service.list_jobs()
    assert len(sweeps) == 1
    db.save_job_record("elsewhere", status="running", progress=0.5, owner_pid=os.getppid())
    jobs_service.list_jobs()
    assert len(sweeps) == 2
    monkeypatch.setattr(jobs_service, "_SWEEP_REPEAT_SECONDS", 0.0)
    jobs_service.list_jobs()
    assert len(sweeps) == 3


def test_polled_job_list_caps_finished_rows_but_keeps_active_ones(isolated_db, monkeypatch):
    monkeypatch.setattr(jobs_service, "_LISTED_FINISHED_JOBS", 2)
    isolated_db.save_job_record("recent-old-active", "running", started_at=1.0,
                                owner_pid=os.getpid())
    for n in range(4):
        isolated_db.save_job_record(f"done-{n}", "done", started_at=10.0 + n, finished_at=20.0 + n)
    listed = {j["job_id"] for j in jobs_service.list_jobs()}
    assert {"done-3", "done-2"} <= listed and not {"done-0", "done-1"} & listed
    assert len(isolated_db.list_job_records()) == 5


def _set_row(job_id, **values):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute(f"UPDATE job_records SET {', '.join(k + ' = ?' for k in values)} WHERE job_id = ?",
                     [*values.values(), job_id])
        conn.commit()


class TestARunWhoseRowIsNotSavedYet:
    """Another writer held the database past the short busy wait as a run
    started: its row still describes the run before it, or is missing, until
    the heartbeat's retry lands."""

    @pytest.fixture
    def start(self, isolated_db, monkeypatch):
        import sqlite3
        import threading
        import background_jobs
        from jobs import job_launch, job_runner
        from lib import acting
        real, release = db.save_job_record, threading.Event()

        def locked(*a, **k):
            raise sqlite3.OperationalError("database is locked")

        def start_as(user_id, *args):
            token = acting.bind_request()
            try:
                acting.note_acting_principal({"user_id": user_id, "is_local_owner": user_id is None})
                return job_launch.start_job(*args)
            finally:
                acting.unbind_request(token)

        def start(job_id, earlier=True, owner=None, result=None):
            if earlier:
                assert start_as(1, job_id, lambda: background_jobs.set_result(job_id, {"line_count": 7}))
                job_runner.wait_for_job_threads(5, [job_id])
                assert db.get_job_record(job_id)["status"] == "done"
            monkeypatch.setattr(db, "save_job_record", locked)

            def work():
                background_jobs.update_progress(job_id, 0.4, "Second run")
                running.set()
                release.wait(10)
                background_jobs.set_result(job_id, result)
            running = threading.Event()
            assert start_as(owner, job_id, work)
            assert running.wait(5)
            return started

        def started():
            """Lets the run finish while its writes still fail."""
            release.set()
            job_runner.wait_for_job_threads(5)
        yield start
        release.set()
        job_runner.wait_for_job_threads(5)
        monkeypatch.setattr(db, "save_job_record", real)
        background_jobs.clear_all_jobs()

    @pytest.mark.parametrize("earlier", [True, False], ids=["old done row", "no row"])
    def test_it_reads_as_running_not_as_the_run_before(self, start, earlier):
        start("unsaved", earlier)
        listed = {j["job_id"]: j for j in jobs_service.list_jobs()}["unsaved"]
        from api.schemas import JobRecord
        for job in (jobs_service.get_job("unsaved"), listed):
            assert (job["status"], job["progress"], job["result"], job["outcome"], job["finished_at"]) == (
                "running", 0.4, None, None, None)
            assert job["message"].startswith("Second run")
            JobRecord(**job)
        assert [j["job_id"] for j in jobs_service.list_jobs()].count("unsaved") == 1

    def test_once_finished_it_shows_its_own_result(self, start):
        finish = start("unsaved", result={"line_count": 9})
        finish()
        job = jobs_service.get_job("unsaved")
        assert job["status"] == "done" and job["result"]["line_count"] == 9

    def test_cancel_reaches_it(self, start):
        import background_jobs
        start("unsaved")
        assert jobs_service.cancel_job("unsaved")["status"] == "running"
        assert background_jobs.is_cancel_requested("unsaved")

    def test_cancel_is_not_refused_over_the_run_befores_row_still_saying_running(self, start):
        """The earlier run's last write failed too, so its row is active and someone else's."""
        import background_jobs
        start("sources_search", owner=2)
        _set_row("sources_search", status="running")
        assert jobs_service.cancel_job("sources_search")["cancel_requested"]
        assert background_jobs.is_cancel_requested("sources_search")

    def test_a_clock_set_back_between_the_runs_does_not_bring_the_old_result_back(self, start):
        start("unsaved")
        _set_row("unsaved", started_at=time.time() + 3600)
        assert jobs_service.get_job("unsaved")["status"] == "running"

    def test_it_is_visible_to_its_own_starter_not_the_run_befores(self, start):
        """The row still names the earlier run's owner (user 1)."""
        start("sources_search", owner=2)

        def member(user_id):
            return {"user_id": user_id, "is_local_owner": False, "role": "member", "permissions": ()}
        assert jobs_service.get_job("sources_search", member(2))["status"] == "running"
        assert [j["job_id"] for j in jobs_service.list_jobs(member(2))] == ["sources_search"]
        assert jobs_service.list_jobs(member(1)) == []
        with pytest.raises(NotFoundError):
            jobs_service.get_job("sources_search", member(1))

    @pytest.fixture(params=["old done row", "no row", "its own running row"])
    def finished_unsaved(self, start, request):
        """A run that finished while none of its writes, or only its first, landed."""
        import background_jobs
        from jobs import job_store
        start("unsaved", earlier=request.param != "no row")()
        if request.param == "its own running row":
            _set_row("unsaved", status="running", owner_instance=job_store.INSTANCE_ID,
                     started_at=background_jobs.get_status("unsaved")["started_at"])
        assert background_jobs.get_status("unsaved")["status"] == "done"

    def test_once_finished_it_lists_as_finished(self, finished_unsaved):
        """The Jobs page offers Delete only on a finished job."""
        [listed] = jobs_service.list_jobs()
        assert listed["status"] == jobs_service.get_job("unsaved")["status"] == "done"
        assert "Job state could not be saved" in listed["message"]

    @pytest.mark.parametrize("clear_all", [False, True], ids=["delete", "clear finished"])
    def test_once_finished_it_can_be_deleted(self, finished_unsaved, clear_all):
        import background_jobs
        from jobs import job_store
        if clear_all:
            assert jobs_service.clear_finished_jobs(confirm=True) == {"deleted_count": 1}
        else:
            assert jobs_service.delete_job("unsaved", confirm=True)["deleted"]
        job_store.retry_pending()
        assert background_jobs.get_status("unsaved") is None and db.get_job_record("unsaved") is None
        assert jobs_service.list_jobs() == []

    def test_once_finished_it_is_not_counted(self, finished_unsaved):
        counts = jobs_service.queue_summary()
        assert (counts["running"], counts["waiting"]) == (0, 0)

    def test_only_its_starter_can_see_it_to_delete_it(self, start):
        """The row still names the earlier run's owner (user 1)."""
        start("sources_search", owner=2)()
        member = {"user_id": 1, "is_local_owner": False, "role": "member", "permissions": ()}
        with pytest.raises(NotFoundError):
            jobs_service.delete_job("sources_search", confirm=True, principal=member)

    @pytest.mark.parametrize("offset", [5, -5], ids=["started later", "started earlier"])
    def test_deleting_it_keeps_another_processes_active_row(self, start, offset):
        import background_jobs
        from lib.errors import ConflictError
        start("unsaved")()
        _set_row("unsaved", status="running", owner_instance="another-server",
                 started_at=background_jobs.get_status("unsaved")["started_at"] + offset)
        with pytest.raises(ConflictError):
            jobs_service.delete_job("unsaved", confirm=True)
        assert db.get_job_record("unsaved")["status"] == "running"
        assert background_jobs.get_status("unsaved")["status"] == "done"
        assert jobs_service.queue_summary()["running"] == 1

    def test_a_retry_landing_during_the_delete_leaves_no_row(self, start, monkeypatch):
        """A heartbeat retry's older copy (still running) lands after the delete read the row."""
        import background_jobs
        from jobs import job_store
        start("unsaved")()
        real = job_store.read_row

        def then_retry_lands(job_id):
            row = real(job_id)
            _set_row(job_id, status="running", owner_instance=job_store.INSTANCE_ID,
                     started_at=background_jobs.get_status(job_id)["started_at"])
            return row
        monkeypatch.setattr(job_store, "read_row", then_retry_lands)
        assert jobs_service.delete_job("unsaved", confirm=True)["deleted"]
        assert db.get_job_record("unsaved") is None

    def test_deleting_a_saved_run_keeps_another_processes_later_result(self, isolated_db):
        """The other run started first but finished last, so the row is its result."""
        import background_jobs
        from jobs import job_launch, job_runner
        from lib.errors import ConflictError
        assert job_launch.start_job("shared", lambda: None)
        job_runner.wait_for_job_threads(5, ["shared"])
        _set_row("shared", owner_instance="another-server",
                 started_at=background_jobs.get_status("shared")["started_at"] - 5)
        with pytest.raises(ConflictError):
            jobs_service.delete_job("shared", confirm=True)
        assert db.get_job_record("shared") is not None
        background_jobs.clear_all_jobs()

    def test_queue_counts_include_unsaved_running_and_waiting_jobs(self, start, monkeypatch):
        import diagnostics_torch
        import threading
        from jobs import job_launch, job_settings
        monkeypatch.setattr(diagnostics_torch, "external_gpu_is_busy", lambda *_a: False)
        monkeypatch.setattr(diagnostics_torch, "external_gpu_load", lambda: None)
        job_settings.set_gpu_limit_enabled(True)
        start("unsaved")
        _set_row("unsaved", status="queued")      # its earlier run's row, last written as waiting
        go = threading.Event()
        try:
            for job_id in ("gpu_one", "gpu_two"):
                assert job_launch.start_job(job_id, go.wait, 5, gpu_touching=True)
            counts = jobs_service.queue_summary()
            assert (counts["running"], counts["waiting"]) == (2, 1)
            assert counts["mine"] == [{"job_id": "gpu_two", "position": 1}]
        finally:
            go.set()

    @pytest.mark.parametrize("offset", [5, -5], ids=["started later", "started earlier"])
    def test_another_processes_active_row_is_not_hidden_by_a_finished_run_here(self, isolated_db, offset):
        import background_jobs
        from jobs import job_launch, job_runner
        assert job_launch.start_job("other_active", lambda: None)
        job_runner.wait_for_job_threads(5, ["other_active"])
        _set_row("other_active", status="running", started_at=time.time() + offset,
                 owner_instance="another-server")
        assert jobs_service.get_job("other_active")["status"] == "running"
        background_jobs.clear_all_jobs()
