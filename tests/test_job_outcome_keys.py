"""Jobs that return instead of raising must still read as failed, partial or cancelled."""
import pytest

pytest.importorskip("fastapi")

import background_jobs
from bulk import bulk_poll, bulk_providers as bp
from engine_backends import engine_registry
from jobs import job_launch, job_results, job_runner, job_table
from services import (benchmark_lab_service, benchmark_sweep_core, discover_lookup_service,
                      notification_service, real_model_check_service, scanlate_render_service, scanlate_typeset_all_service,
                      translate_service, voice_clone_service)
from tests.job_helpers import wait_for_job
from tests.test_background_jobs import _install_fake_process, _wait_for_status
from tests.test_benchmark_lab import EchoEngine
from tests.test_bulk_translate import _claude_engine, _drama, _submit

JOB = "outcome_test"


@pytest.fixture(autouse=True)
def _jobs(isolated_db):
    background_jobs.clear_all_jobs()
    notification_service._recent.clear()
    job_table._jobs[JOB] = {"status": "running", "progress": 0.0, "message": "",
                            "error": None, "cancel_requested": False, "result": None}
    yield
    background_jobs.clear_all_jobs()


def _outcome(job_id=JOB):
    result = job_results.project_result(background_jobs.get_status(job_id)["result"])
    return job_results.derive_outcome("done", None, result)[0]


class _Refusing:
    def poll(self, batch_id):
        raise bp.BulkAuthError("The key was refused (HTTP 403).")


class _BatchFailed:
    def poll(self, batch_id):
        return "failed: expired"


@pytest.mark.parametrize("provider", [_Refusing(), _BatchFailed()])
def test_resumed_bulk_poller(isolated_db, provider):
    bulk_id = _submit(isolated_db, _drama(isolated_db, n=2), _claude_engine())
    bulk_poll.run_bulk_poller(JOB, bulk_id, provider=provider, sleep=lambda s: None)
    assert _outcome() == "failed"


def test_bulk_poller_refused_by_a_spending_cap(isolated_db, monkeypatch):
    bulk_id = _submit(isolated_db, _drama(isolated_db, n=2), _claude_engine())
    isolated_db.update_bulk_job(bulk_id, status="scheduled", scheduled_for="2000-01-01T00:00:00")
    monkeypatch.setattr(bulk_poll, "is_deepseek_offpeak", lambda now: True)
    monkeypatch.setattr(bulk_poll, "offpeak_cap", lambda job, cap: (None, "The monthly cap is used up."))
    bulk_poll.run_bulk_poller(JOB, bulk_id, sleep=lambda s: None)
    assert _outcome() == "failed"


def test_real_model_check(monkeypatch):
    def broken(**kw):
        raise real_model_check_service._Failed("no audio came out")
    monkeypatch.setattr(real_model_check_service, "_CHECKS", (("asr", "Speech to text", broken),))
    job_table._jobs[real_model_check_service.JOB_ID] = dict(job_table._jobs[JOB])
    real_model_check_service._job()
    assert _outcome(real_model_check_service.JOB_ID) == "failed"


@pytest.mark.parametrize("first,outcome", [("failed", "failed"), ("done", "partial")])
def test_typeset_all(monkeypatch, first, outcome):
    results = {1: (first, 1, 0), 2: ("failed", 0, 0)}
    monkeypatch.setattr(scanlate_typeset_all_service, "_typeset_title", lambda d, cancel: results[d])
    scanlate_typeset_all_service._job(JOB, [1, 2])
    assert _outcome() == outcome


@pytest.mark.parametrize("broken,outcome", [({"A", "B"}, "failed"), ({"B"}, "partial")])
def test_voice_auto_clips(monkeypatch, broken, outcome):
    def extract(job_id, drama_id, label, n, report=True):
        if label in broken:
            raise RuntimeError("ffmpeg failed")
        return 1
    monkeypatch.setattr(voice_clone_service, "_extract_one", extract)
    voice_clone_service._auto_clips_job(JOB, 1, ["A", "B"])
    assert _outcome() == outcome


def test_cancelled_discover_bulk_extract(monkeypatch):
    background_jobs.request_cancel(JOB)
    discover_lookup_service._extract_pages(JOB, ["https://a.example/1"], "", object())
    assert _outcome() == "cancelled"


@pytest.mark.parametrize("broken,outcome", [({1, 2}, "failed"), ({2}, "partial")])
def test_scanlate_render(monkeypatch, broken, outcome):
    def render(drama_id, page_id, notes, cancel):
        if page_id in broken:
            raise RuntimeError("no font")
        return {"rendered": True}
    monkeypatch.setattr(scanlate_render_service, "render_page", render)
    monkeypatch.setattr(scanlate_render_service, "append_notes", lambda *a: None)
    scanlate_render_service._render_job(JOB, 1, [1, 2])
    assert _outcome() == outcome


def test_benchmark_run_whose_every_case_errored(monkeypatch):
    class Boom(EchoEngine):
        def translate_batch(self, zh_lines, context):
            raise RuntimeError("engine down")
    monkeypatch.setitem(engine_registry.ENGINES, "claude", Boom)
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda n, env_path=None: "k")
    benchmark_lab_service.create_case("c", "a", "Hello")
    benchmark_lab_service.start_run("translation", [{"engine": "claude"}])
    wait_for_job(benchmark_lab_service.JOB_ID, timeout=15)
    assert _outcome(benchmark_lab_service.JOB_ID) == "failed"


class _Store:
    active = {"id": 1}

    def update(self, **fields):
        pass


@pytest.mark.parametrize("error,outcome", [
    (benchmark_sweep_core.PassFailed("no"), "failed"), (benchmark_sweep_core.Stopped(), "cancelled")])
def test_benchmark_sweep(error, outcome):
    def prepare():
        raise error
    benchmark_sweep_core.run_sweep(JOB, _Store(), 1, prepare, lambda *a: None)
    assert _outcome() == outcome


_CANCELLED_RESULTS = [{"failed_reason": "cancelled"}, {"status": "cancelled"},
                      {"bulk": {"cancelled": True}}]


BELL_JOB = "bell_test"


def _bell():
    assert job_runner.wait_for_job_threads(5.0)
    return [(e["kind"], e["text"]) for e in notification_service.list_recent()]


@pytest.mark.parametrize("result", _CANCELLED_RESULTS)
def test_a_done_job_with_a_cancelled_outcome_does_not_ring_the_bell(result):
    assert job_launch.start_job(BELL_JOB, lambda: background_jobs.set_result(BELL_JOB, result))
    assert _bell() == []
    assert _outcome(BELL_JOB) == "cancelled"


def test_a_job_that_raised_cancelled_does_not_ring_the_bell():
    def work():
        raise background_jobs.JobCancelled()
    assert job_launch.start_job(BELL_JOB, work)
    assert _bell() == []


@pytest.mark.parametrize("result,kind,message", [
    ({"failed_reason": "a_reason_with_no_sentence"}, "job_failed", "Failed: "),
    ({"bulk": {"cancelled": True, "translated_count": 1}}, "job_done", "Finished: "),
    ({"partial": True}, "job_done", "Finished: "),
    ({}, "job_done", "Finished: "),
])
def test_other_endings_still_ring(result, kind, message):
    assert job_launch.start_job(BELL_JOB, lambda: background_jobs.set_result(BELL_JOB, result),
                                description="A job")
    ((got_kind, got_message),) = _bell()
    assert got_kind == kind and got_message.startswith(message + "A job")


@pytest.mark.parametrize("result", _CANCELLED_RESULTS)
def test_a_process_job_with_a_cancelled_outcome_does_not_ring_the_bell(monkeypatch, result):
    _install_fake_process(monkeypatch, run_target_on_start=True)
    job_launch.start_process_job(BELL_JOB, lambda queue: queue.put(("ok", result)), args=())
    assert _wait_for_status(BELL_JOB, "running")["status"] == "done"
    assert _bell() == []
