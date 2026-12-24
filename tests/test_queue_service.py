"""Tests for services/queue_service.py: the user-managed job queue.

The stage start functions are replaced by fakes that start a real
background job whose body waits on an Event, so the runner sees real job
records through jobs_service, and each test decides when a job ends."""
import threading

import pytest

import background_jobs
from jobs import job_launch, job_runner
import db
from engine_backends import local
from core import Line
from lib.errors import ConflictError, ForbiddenError, InvalidInputError, NotFoundError, UnsupportedOperationError
from services import (auth_service, queue_service as q, settings_service, transcribe_service,
                      translate_run_service)

pytestmark = pytest.mark.usefixtures("isolated_db", "free_engine")


WAIT = 10


def _drama(title="T", engine="echo", lines=(("你好", ""),), **fields):
    fields.setdefault("transcript_mode", "whisper")
    did = db.create_drama(title_en=title, title_zh="题", translation_engine=engine, **fields)
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=z, en=en)
                        for i, (z, en) in enumerate(lines)])
    return did


class FakeJobs:
    """Stands in for the stage start functions. Each started job blocks until
    its gate is set; `outcome` decides whether it raises."""

    def __init__(self, monkeypatch):
        self.started = []
        self.gates = {}
        self.fail = set()
        self.concurrent = []
        self.lock = threading.Lock()
        self.any_started = threading.Event()
        self.gpu = False
        self.transcribe_kwargs = []
        monkeypatch.setattr(transcribe_service, "start_transcribe_run", self._transcribe)
        monkeypatch.setattr(translate_run_service, "start_translate_run", self._translate)
        monkeypatch.setattr(local, "check_ollama_reachable", lambda url: False)

    def _start(self, job_id):
        gate = self.gates.setdefault(job_id, threading.Event())
        fail = job_id in self.fail

        def body():
            if not gate.wait(WAIT):
                raise RuntimeError("test gate never opened")
            if fail:
                raise RuntimeError("engine said no")
        with self.lock:
            self.concurrent.append(len([j for j in background_jobs.active_job_ids()
                                        if j.startswith(("transcribe_", "translate_"))]))
        if not job_launch.start_job(job_id, body, description="fake",
                                         gpu_touching=self.gpu):
            raise ConflictError("busy")
        self.started.append(job_id)
        self.any_started.set()
        return {"job_id": job_id}

    def _transcribe(self, drama_id, **kw):
        self.transcribe_kwargs.append(kw)
        return self._start(f"transcribe_{drama_id}")

    def _translate(self, drama_id, **kw):
        return self._start(f"translate_{drama_id}")

    def finish(self, job_id):
        self.gates.setdefault(job_id, threading.Event()).set()
        assert job_runner.wait_for_job_threads(WAIT, job_ids=[job_id])


@pytest.fixture
def jobs(isolated_db, monkeypatch):
    fake = FakeJobs(monkeypatch)
    yield fake
    for gate in list(fake.gates.values()):
        gate.set()
    job_runner.wait_for_job_threads(WAIT)
    q._runs.clear()
    q._unrecorded.clear()


def _items():
    return q.get_queue(None)["items"]


def _status():
    return [(i["step"], i["status"]) for i in _items()]


def test_items_run_one_at_a_time_in_order(jobs):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.add_item(None, a, "translate", True, at_pc=True)
    q.start(None)

    q.tick()
    assert jobs.started == [f"transcribe_{a}"]
    q.tick()                       # still running: nothing new starts
    assert jobs.started == [f"transcribe_{a}"]
    assert [i["status"] for i in _items()] == ["running", "waiting", "waiting"]

    jobs.finish(f"transcribe_{a}")
    q.tick()
    assert jobs.started == [f"transcribe_{a}", f"transcribe_{b}"]
    jobs.finish(f"transcribe_{b}")
    q.tick()
    jobs.finish(f"translate_{a}")
    q.tick()
    assert jobs.started == [f"transcribe_{a}", f"transcribe_{b}", f"translate_{a}"]
    assert jobs.concurrent == [0, 0, 0]
    assert [i["status"] for i in _items()] == ["done", "done", "done"]
    assert q.get_queue(None)["state"] == "idle"


@pytest.mark.parametrize("stop", [False, True])
def test_a_failed_item_continues_or_stops_by_the_policy(jobs, stop):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.set_policy(None, stop)
    q.start(None)
    jobs.fail.add(f"transcribe_{a}")
    q.tick()
    jobs.finish(f"transcribe_{a}")
    q.tick()
    first = _items()[0]
    assert first["status"] == "failed" and "engine said no" in first["reason"]
    if stop:
        assert jobs.started == [f"transcribe_{a}"]
        state = q.get_queue(None)
        assert state["state"] == "idle" and "failed" in state["notice"]
        assert _items()[1]["status"] == "waiting"
    else:
        assert jobs.started == [f"transcribe_{a}", f"transcribe_{b}"]


@pytest.mark.parametrize("adder", [None, 7])
def test_a_stop_on_failure_is_announced_once_to_the_items_adder(jobs, monkeypatch, adder):
    from services import notification_service
    told = []
    monkeypatch.setattr(notification_service, "notify_waiting",
                        lambda text, **kw: told.append({"text": text, **kw}))
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.set_policy(None, True)
    q.start(None)
    jobs.fail.add(f"transcribe_{a}")
    q.tick()
    # Set once it runs: starting as a member needs a real account.
    with q._lock:
        doc = q._load()
        doc["items"][0]["user_id"] = adder
        q._save(doc)
    jobs.finish(f"transcribe_{a}")
    q.tick()
    q.tick()
    q.tick()
    text = "The queue stopped because an item failed. Start the queue to go on."
    assert told == [{"text": text, "push_text": text, "owner_user_id": adder,
                     "target": {"page": "jobs"}}]
    # The Jobs page keeps its own wording.
    assert q.get_queue(None)["notice"] == "Stopped because an item failed. Start the queue to go on."


def test_a_failed_item_without_the_stop_policy_announces_nothing(jobs, monkeypatch):
    from services import notification_service
    told = []
    monkeypatch.setattr(notification_service, "notify_waiting", lambda *a, **kw: told.append(a))
    a = _drama("A")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.start(None)
    jobs.fail.add(f"transcribe_{a}")
    q.tick()
    jobs.finish(f"transcribe_{a}")
    q.tick()
    assert _items()[0]["status"] == "failed" and told == []


@pytest.fixture
def cap(monkeypatch):
    def _set(cap_usd, spend=0.0):
        real = settings_service.resolve_key
        monkeypatch.setattr(settings_service, "resolve_key",
                            lambda k, *a, **kw: str(cap_usd) if k == "monthly_cap_usd" else real(k, *a, **kw))
        monkeypatch.setattr(db, "get_month_spend", lambda *a, **kw: spend)
    return _set


def test_translate_is_skipped_when_the_month_cap_is_used_up(jobs, cap, monkeypatch):
    monkeypatch.setattr(translate_run_service.translate_service, "resolve_api_key", lambda name: "k")
    paid, free = _drama("Paid", engine="claude"), _drama("Free", engine="echo")
    cap(5.0, spend=5.0)
    q.add_item(None, paid, "translate", True, at_pc=True)
    q.add_item(None, free, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    first = _items()[0]
    assert first["status"] == "skipped"
    assert first["reason"].startswith("Skipped: ") and "spending cap" in first["reason"]
    assert f"translate_{paid}" not in jobs.started
    # The queue moved on.
    q.tick()
    assert jobs.started == [f"transcribe_{free}"]


def test_translate_is_skipped_when_the_estimate_is_above_what_is_left(jobs, cap):
    did = _drama("Paid", engine="claude", lines=[("长" * 400, "")] * 50)
    cap(5.0, spend=4.9999999)
    q.add_item(None, did, "translate", True, at_pc=True)
    q.start(None)
    q.tick()
    item = _items()[0]
    assert item["status"] == "skipped" and "above what is left" in item["reason"]
    assert jobs.started == []


def test_a_start_refusal_is_a_plain_skip_and_the_queue_moves_on(jobs):
    gone, ok = _drama("Gone"), _drama("Ok")
    q.add_item(None, gone, "transcribe", True, at_pc=True)
    q.add_item(None, ok, "transcribe", True, at_pc=True)
    db.delete_drama(gone)
    q.start(None)
    q.tick()
    q.tick()
    assert _items()[0]["status"] == "skipped"
    assert _items()[0]["reason"] == "Skipped: The title was deleted."
    assert jobs.started == [f"transcribe_{ok}"]


def test_pause_stops_new_starts_but_the_running_item_finishes(jobs):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    q.pause(None)
    assert q.get_queue(None)["state"] == "paused"
    jobs.finish(f"transcribe_{a}")
    q.tick()
    assert _status() == [("transcribe", "done"), ("transcribe", "waiting")]
    assert jobs.started == [f"transcribe_{a}"]
    q.start(None)
    q.tick()
    assert jobs.started == [f"transcribe_{a}", f"transcribe_{b}"]


def test_restart_marks_the_running_item_interrupted_and_runs_nothing(jobs):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    # As after a crash: this process's job is gone and its record was swept.
    db.save_job_record(f"transcribe_{a}", "cancelled", error=background_jobs.INTERRUPTED_MESSAGE)
    q.restore_at_startup()
    state = q.get_queue(None)
    assert state["state"] == "idle"
    assert [i["status"] for i in state["items"]] == ["interrupted", "waiting"]
    assert "Interrupted" in state["items"][0]["reason"]
    q.tick()
    assert jobs.started == [f"transcribe_{a}"]
    q.retry_item(None, state["items"][0]["id"], at_pc=True)
    assert _items()[0]["status"] == "waiting"


def test_restart_logs_each_interrupted_item_once(jobs, monkeypatch):
    from tests.test_jobs_store import app_log_lines
    logged = app_log_lines(monkeypatch, "Interrupted queue item")
    a, b, c = _drama("A"), _drama("B"), _drama("C")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, c, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    q._append_items(None, b, [("transcribe", {})], True, now=True)
    first, _, second = (i["id"] for i in _items())
    db.save_job_record(f"transcribe_{a}", "cancelled", error=background_jobs.INTERRUPTED_MESSAGE)
    q.restore_at_startup()
    q.restore_at_startup()
    assert logged == [
        f"Interrupted queue item {first} (transcribe, title #{a}): was running (job transcribe_{a}) "
        "when Baihe stopped; marked interrupted, left for the person to press Retry.",
        f"Interrupted queue item {second} (transcribe, title #{b}): was due to start, not started "
        "when Baihe stopped; marked interrupted, left for the person to press Retry.",
    ]
    assert [i["status"] for i in _items()] == ["interrupted", "waiting", "interrupted"]


def test_restart_marks_a_passed_schedule_missed_and_never_runs_it(jobs):
    did = _drama()
    now = 1_900_000_000.0
    q.set_schedule(None, "02:00", now=now)
    q.add_item(None, did, "transcribe", True, at_pc=True)
    start_at = q.get_queue(None)["schedule"]["start_at"]
    q.restore_at_startup(now=start_at + 60)
    sched = q.get_queue(None)["schedule"]
    assert sched["missed"] is True
    q.tick(now=start_at + 120)
    assert jobs.started == [] and q.get_queue(None)["state"] == "idle"
    # "Start now" runs it and clears the missed schedule.
    q.start(None)
    assert q.get_queue(None)["schedule"] is None
    q.tick(now=start_at + 180)
    assert jobs.started == [f"transcribe_{did}"]


def test_a_schedule_fires_once_at_its_time_and_clears(jobs):
    a, b = _drama("A"), _drama("B")
    now = 1_900_000_000.0
    q.set_schedule(None, "23:30", now=now)
    q.add_item(None, a, "transcribe", True, at_pc=True)      # a start time is the start: adding doesn't run it
    start_at = q.get_queue(None)["schedule"]["start_at"]
    assert now < start_at <= now + 86400
    q.tick(now=start_at - 1)
    assert jobs.started == []
    q.tick(now=start_at)
    assert jobs.started == [f"transcribe_{a}"]
    assert q.get_queue(None)["schedule"] is None
    jobs.finish(f"transcribe_{a}")
    q.tick(now=start_at + 10)
    assert q.get_queue(None)["state"] == "idle"
    # The schedule fired once and is gone: an item added later starts the idle queue itself.
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.tick(now=start_at + 86400 + 10)
    assert jobs.started == [f"transcribe_{a}", f"transcribe_{b}"]


def test_next_occurrence_is_strictly_after_now():
    import datetime
    base = datetime.datetime(2026, 10, 10, 22, 0).timestamp()
    assert q.next_occurrence("23:00", base) == base + 3600
    assert q.next_occurrence("22:00", base) == base + 86400
    with pytest.raises(InvalidInputError):
        q.next_occurrence("24:00", base)


def test_export_writes_the_subtitle_download_inline(jobs):
    from services import artifact_service
    did = _drama(lines=[("你好", "Hello")])
    q.add_item(None, did, "export", True, at_pc=True)
    q.start(None)
    q.tick()
    assert _items()[0]["status"] == "done"
    art = artifact_service.get_artifact(did, "subtitle")
    with open(art["path"], encoding="utf-8") as f:
        assert "Hello" in f.read()
    assert "path" not in _items()[0]


def test_a_running_inline_export_can_be_cancelled_and_stops_before_writing(jobs, monkeypatch):
    from services import artifact_service
    did = _drama(lines=[("你好", "Hello")])
    q.add_item(None, did, "export", True, at_pc=True)
    q.start(None)
    real = q._run_principal

    def cancel_while_it_starts(item):
        # The item is RUNNING with no job here, as for the whole of an inline step.
        assert q.get_queue(None)["items"][0]["status"] == "running"
        q.cancel_item(None, item["id"])
        return real(item)
    monkeypatch.setattr(q, "_run_principal", cancel_while_it_starts)
    q.tick()
    assert _status() == [("export", "cancelled")]
    with pytest.raises(NotFoundError):
        artifact_service.get_artifact(did, "subtitle")
    assert q._cancel_requested == set()


def test_cancelling_a_running_item_with_no_job_is_refused_for_other_steps(jobs):
    did = _drama()
    q.add_item(None, did, "transcribe", True, at_pc=True)
    item_id = q.get_queue(None)["items"][0]["id"]
    doc = q._load()
    doc["items"][0].update(status="running", job_id=None)
    q._save(doc)
    with pytest.raises(ConflictError):
        q.cancel_item(None, item_id)


def test_export_is_skipped_with_nothing_to_export(jobs):
    did = _drama()
    q.add_item(None, did, "export", True, at_pc=True)
    q.start(None)
    q.tick()
    assert _items()[0]["reason"] == "Skipped: There are no English lines to export yet."


def test_validation_rejects_unknown_titles_bad_steps_and_a_full_queue(jobs):
    did = _drama()
    with pytest.raises(NotFoundError):
        q.add_item(None, 999999, "transcribe", True, at_pc=True)
    with pytest.raises(InvalidInputError):
        q.add_item(None, did, "dub", True, at_pc=True)
    for _ in range(q.MAX_ITEMS):
        q.add_item(None, did, "export", True, at_pc=True)
    with pytest.raises(ConflictError):
        q.add_item(None, did, "export", True, at_pc=True)
    assert len(_items()) == q.MAX_ITEMS


def test_all_steps_adds_three_ordered_items_each_waiting(jobs):
    did = _drama(lines=(("你好", "Hello"),))
    q.add_all_steps(None, did, True, at_pc=True)
    assert [(i["step"], i["drama_id"], i["status"]) for i in _items()] == [
        ("transcribe", did, "waiting"), ("translate", did, "waiting"), ("export", did, "waiting")]
    assert q.get_queue(None)["state"] == "running"


def test_all_steps_adds_nothing_when_any_step_is_refused(jobs):
    with pytest.raises(NotFoundError):
        q.add_all_steps(None, 999999, True, at_pc=True)
    paid = _drama(engine="claude")
    with pytest.raises(ForbiddenError):
        q.add_all_steps(None, paid, False, at_pc=True)
    did = _drama()
    for _ in range(q.MAX_ITEMS - 2):
        q.add_item(None, did, "export", True, at_pc=True)
    with pytest.raises(ConflictError):
        q.add_all_steps(None, did, True, at_pc=True)
    assert len(_items()) == q.MAX_ITEMS - 2


def test_all_steps_stops_the_later_steps_after_a_failure_when_the_policy_says_so(jobs):
    did = _drama()
    q.set_policy(None, True)
    q.add_all_steps(None, did, True, at_pc=True)
    jobs.fail.add(f"transcribe_{did}")
    q.start(None)
    q.tick()
    jobs.finish(f"transcribe_{did}")
    q.tick()
    assert _status() == [("transcribe", "failed"), ("translate", "waiting"), ("export", "waiting")]
    assert jobs.started == [f"transcribe_{did}"]


def test_members_queue_only_their_own_titles_and_see_only_those(jobs):
    owner = auth_service.add_user("a@example.com")
    other = auth_service.add_user("b@example.com")
    for u in (owner, other):
        auth_service.grant_permission(u["id"], "jobs.start")
    mine = _drama("Mine", owner_user_id=owner["id"], is_private=1)
    shared = _drama("Shared", owner_user_id=other["id"], is_private=0)
    pa = {"user_id": owner["id"], "is_admin": False, "permissions": ["jobs.start"]}
    pb = {"user_id": other["id"], "is_admin": False, "permissions": ["jobs.start"]}
    with pytest.raises(NotFoundError):
        q.add_item(pa, shared, "transcribe", False, at_pc=True)     # visible, but not theirs
    q.add_item(pa, mine, "transcribe", False, at_pc=True)
    q.add_item(pb, shared, "transcribe", False, at_pc=True)
    assert [i["title"] for i in q.get_queue(pa)["items"]] == ["Mine"]
    assert [i["title"] for i in q.get_queue(pb)["items"]] == ["Shared"]
    assert len(q.get_queue(None)["items"]) == 2
    b_item = q.get_queue(pb)["items"][0]["id"]
    with pytest.raises(NotFoundError):
        q.remove_item(pa, b_item)
    with pytest.raises(ForbiddenError):
        q.start(pa)
    assert q.get_queue(pa)["can_control"] is False


def test_a_paid_translate_needs_engines_paid_to_add(jobs):
    u = auth_service.add_user("a@example.com")
    did = _drama(engine="claude", owner_user_id=u["id"], is_private=1)
    member = {"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]}
    with pytest.raises(ForbiddenError):
        q.add_item(member, did, "translate", False, at_pc=True)
    q.add_item(member, did, "transcribe", False, at_pc=True)     # a free step is fine
    state = q.add_item(None, did, "translate", True, at_pc=True)
    state["items"] = [i for i in state["items"] if i["step"] == "translate"]
    assert state["items"][0]["engine"] == "claude" and state["items"][0]["paid"] is True


def test_a_revoked_account_has_its_waiting_items_skipped(jobs):
    u = auth_service.add_user("a@example.com")
    auth_service.grant_permission(u["id"], "jobs.start")
    did = _drama("Mine", owner_user_id=u["id"], is_private=1)
    q.add_item({"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]},
               did, "transcribe", False, at_pc=True)
    auth_service.revoke_permission(u["id"], "jobs.start")
    q.start(None)
    q.tick()
    assert _items()[0]["status"] == "skipped" and jobs.started == []


def test_reorder_remove_and_clear_finished(jobs):
    a, b, c = _drama("A"), _drama("B"), _drama("C")
    for did in (a, b, c):
        q.add_item(None, did, "transcribe", True, at_pc=True)
    ids = [i["id"] for i in _items()]
    q.move_item(None, ids[2], "up")
    assert [i["title"] for i in _items()] == ["A", "C", "B"]
    q.move_item(None, ids[0], "up")                   # already first: unchanged
    q.move_item(None, ids[0], "down")
    assert [i["title"] for i in _items()] == ["C", "A", "B"]
    q.remove_item(None, ids[1])
    assert [i["title"] for i in _items()] == ["C", "A"]
    q.start(None)
    q.tick()
    with pytest.raises(ConflictError):
        q.remove_item(None, ids[2])                   # running
    jobs.finish(f"transcribe_{c}")
    q.tick()
    q.clear_finished(None)
    assert [i["title"] for i in _items()] == ["A"]


@pytest.mark.parametrize("drop", [lambda done_id: q.clear_finished(None), lambda done_id: q.remove_item(None, done_id)],
                         ids=["clear finished", "remove"])
def test_dropping_a_done_step_lets_the_rest_of_its_run_go_on(jobs, drop):
    a = _drama("A")
    q._append_items(None, a, [("transcribe", {}), ("translate", {}), ("export", {})], True, chain="c1")
    q.start(None)
    q.tick()
    jobs.finish(f"transcribe_{a}")
    q.tick()
    assert _status() == [("transcribe", "done"), ("translate", "running"), ("export", "waiting")]
    drop(_items()[0]["id"])
    jobs.finish(f"translate_{a}")
    q.tick()
    assert _status()[0] == ("translate", "done")
    assert "earlier step" not in (_items()[1]["reason"] or "") and _items()[1]["status"] != "waiting"


def test_clearing_a_failed_step_still_holds_back_the_rest_of_its_run(jobs):
    a = _drama("A")
    q._append_items(None, a, [("transcribe", {}), ("translate", {})], True, chain="c1")
    q.start(None)
    jobs.fail.add(f"transcribe_{a}")
    q.tick()
    q.pause(None)
    jobs.finish(f"transcribe_{a}")
    q.tick()
    q.clear_finished(None)
    assert _status() == [("translate", "waiting")]
    q.start(None)
    q.tick()
    assert _items()[0]["status"] == "skipped" and "earlier step" in _items()[0]["reason"]
    assert jobs.started == [f"transcribe_{a}"]


def test_runner_exits_on_shutdown_and_holds_no_lock_while_a_job_runs(jobs, monkeypatch):
    monkeypatch.setattr(q, "POLL_SECONDS", 0.05)
    # The runner's night tick would start the real self-check when the suite runs inside the night window.
    monkeypatch.setattr(q.queue_night, "maybe_start_self_check", lambda night, now: False)
    did = _drama()
    q.add_item(None, did, "transcribe", True, at_pc=True)
    assert q.start_runner()
    try:
        q.start(None)
        assert jobs.any_started.wait(WAIT)
        # The job is running: an API call must not wait on the runner.
        assert q._lock.acquire(timeout=1)
        q._lock.release()
        assert q.get_queue(None)["items"][0]["status"] == "running"
    finally:
        q.stop_runner(timeout=WAIT)
    assert not any(t.name == "api-job-queue" and t.is_alive() for t in threading.enumerate())


def test_a_stored_document_from_another_version_starts_empty(isolated_db):
    db.set_app_setting(q.QUEUE_KEY, {"version": 99, "items": [{"id": 1}]})
    assert q.get_queue(None)["items"] == []


def test_a_transcribe_over_lines_needs_lines_edit_as_for_a_click(isolated_db):
    # The real start function: the queue runs it as the adder, so the
    # service's own overwrite rule applies to a queued run too.
    u = auth_service.add_user("a@example.com")
    auth_service.revoke_permission(u["id"], "lines.edit")
    did = _drama("Mine", owner_user_id=u["id"], is_private=1)
    q.add_item({"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]},
               did, "transcribe", False, at_pc=True)
    q.start(None)
    q.tick()
    item = _items()[0]
    from services import ownership_service
    assert item["status"] == "skipped"
    assert item["reason"] == f"Skipped: {ownership_service._REPLACE_NEEDS_EDIT}"


def test_a_start_time_passed_long_ago_while_the_pc_slept_is_missed(jobs):
    # A sleeping PC runs no tick: on wake, hours late, the queue must not
    # start on its own any more than after a restart.
    did = _drama()
    now = 1_900_000_000.0
    q.set_schedule(None, "02:00", now=now)
    q.add_item(None, did, "transcribe", True, at_pc=True)
    start_at = q.get_queue(None)["schedule"]["start_at"]
    q.tick(now=start_at + q.SCHEDULE_LATE_SECONDS + 1)
    assert jobs.started == []
    state = q.get_queue(None)
    assert state["state"] == "idle" and state["schedule"]["missed"] is True


def test_a_start_time_a_little_late_still_fires(jobs):
    did = _drama()
    now = 1_900_000_000.0
    q.set_schedule(None, "02:00", now=now)
    q.add_item(None, did, "transcribe", True, at_pc=True)
    start_at = q.get_queue(None)["schedule"]["start_at"]
    q.tick(now=start_at + q.SCHEDULE_LATE_SECONDS - 1)
    assert jobs.started == [f"transcribe_{did}"]


def test_a_restored_backup_document_never_resumes_on_its_own(jobs):
    # A library restore swaps app_settings under the running server: the
    # document from the backup says "running" and holds an unfired schedule.
    a, b = _drama("A"), _drama("B")
    db.set_app_setting(q.QUEUE_KEY, {
        "version": 1, "instance": "an-earlier-process", "state": "running", "next_id": 3,
        "schedule": {"time": "02:00", "start_at": 1_000.0, "missed": False},
        "items": [{"id": 1, "drama_id": a, "step": "transcribe", "status": "running",
                   "job_id": f"transcribe_{a}"},
                  {"id": 2, "drama_id": b, "step": "transcribe", "status": "waiting"}]})
    q.tick(now=2_000.0)
    state = q.get_queue(None)
    assert jobs.started == []
    assert state["state"] == "idle" and state["schedule"]["missed"] is True
    assert [i["status"] for i in state["items"]] == ["interrupted", "waiting"]


def test_paid_translate_is_skipped_when_no_monthly_cap_is_set(jobs, cap, monkeypatch):
    monkeypatch.setattr(translate_run_service.translate_service, "resolve_api_key", lambda name: "k")
    did = _drama("Paid", engine="claude")
    cap(0.0)
    q.add_item(None, did, "translate", True, at_pc=True)
    q.start(None)
    q.tick()
    assert _items()[0]["reason"] == f"Skipped: {q._NO_CAP}"
    assert jobs.started == []


def test_a_restore_or_cleanup_hold_makes_the_queue_wait_not_skip(jobs):
    did = _drama()
    q.add_item(None, did, "transcribe", True, at_pc=True)
    q.start(None)
    assert job_launch.enter_maintenance()
    try:
        q.tick()
        assert _items()[0]["status"] == "waiting" and jobs.started == []
    finally:
        job_launch.exit_maintenance()
    q.tick()
    assert jobs.started == [f"transcribe_{did}"]


def test_a_lagging_job_record_does_not_end_the_item_early(jobs):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    # As if the "running" write failed and the row kept an earlier run's status.
    db.save_job_record(f"transcribe_{a}", "done")
    q.tick()
    assert jobs.started == [f"transcribe_{a}"]
    assert _items()[0]["status"] == "running"


def test_a_claim_whose_outcome_was_never_written_is_interrupted(jobs):
    did = _drama()
    q.add_item(None, did, "transcribe", True, at_pc=True)
    with q._lock:
        doc = q._load()
        doc["items"][0].update(status="running", job_id=None)
        q._save(doc)
    q.tick()
    assert _items()[0]["status"] == "interrupted" and jobs.started == []


def test_one_member_cannot_fill_the_shared_queue(jobs):
    u = auth_service.add_user("a@example.com")
    did = _drama("Mine", owner_user_id=u["id"], is_private=1)
    member = {"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]}
    for _ in range(q.MAX_ITEMS_PER_MEMBER):
        q.add_item(member, did, "export", False, at_pc=True)
    with pytest.raises(ConflictError):
        q.add_item(member, did, "export", False, at_pc=True)
    q.add_item(None, did, "export", True, at_pc=True)     # the owner still can


def test_translate_passes_the_settings_default_locale_and_style_note(jobs, monkeypatch):
    seen = {}
    monkeypatch.setattr(translate_run_service, "start_translate_run",
                        lambda drama_id, **kw: seen.update(kw) or jobs._start(f"translate_{drama_id}"))
    real = settings_service.get
    monkeypatch.setattr(settings_service, "get", lambda k: {"default_locale": "en-GB",
                        "default_style_note": "Keep honorifics."}.get(k) or real(k))
    did = _drama()
    q.add_item(None, did, "translate", True, at_pc=True)
    q.start(None)
    q.tick()
    assert seen["locale"] == "en-GB" and seen["style_note"] == "Keep honorifics."


def _member_running_two_jobs(jobs):
    """A member who owns a title and already runs as many jobs as the cap
    allows, started directly (not from the queue)."""
    from jobs import user_caps
    from lib import acting
    member = auth_service.add_user("m@example.com")
    auth_service.grant_permission(member["id"], "jobs.start")
    principal = {"user_id": member["id"], "is_admin": False, "permissions": ["jobs.start"]}
    token = acting.bind_request()
    acting.note_acting_principal(principal)
    try:
        for n in range(user_caps.MAX_RUNNING_JOBS_PER_USER):
            jobs._start(f"direct_{n}")
    finally:
        acting.unbind_request(token)
    return principal


@pytest.mark.parametrize("gpu", [False, True])
def test_a_member_at_the_running_cap_never_holds_up_the_queue(jobs, gpu):
    principal = _member_running_two_jobs(jobs)
    jobs.gpu = gpu     # the item's job; the member's own two stay CPU jobs, both running
    theirs = _drama("Theirs", owner_user_id=principal["user_id"], is_private=1)
    owners = _drama("Owner's")
    q.add_item(principal, theirs, "transcribe", False, at_pc=True)
    q.add_item(None, owners, "transcribe", True, at_pc=True)
    q.start(None)

    q.tick()
    first, second = _items()
    assert first["status"] == "waiting" and "other jobs" in first["reason"]
    assert second["status"] == "running"
    assert f"transcribe_{theirs}" not in jobs.started
    assert background_jobs.get_status(f"transcribe_{theirs}") is None   # never queued

    jobs.finish("direct_0")
    jobs.finish(f"transcribe_{owners}")
    q.tick()
    q.tick()
    assert _items()[0]["status"] == "running" and _items()[0]["reason"] is None
    assert f"transcribe_{theirs}" in jobs.started
    assert q.get_queue(None)["state"] == "running"


def _member(email="m@example.com"):
    member = auth_service.add_user(email)
    auth_service.grant_permission(member["id"], "jobs.start")
    return {"user_id": member["id"], "is_admin": False, "permissions": ["jobs.start"]}


def test_a_nearly_full_drive_keeps_a_members_items_waiting_instead_of_skipping_them(jobs, monkeypatch):
    from collections import namedtuple
    from jobs import user_caps
    usage = namedtuple("usage", "total used free")
    free = {"gb": 5}
    monkeypatch.setattr(user_caps.shutil, "disk_usage",
                        lambda _p: usage(100 << 30, 0, free["gb"] << 30))
    principal = _member()
    a = _drama("A", owner_user_id=principal["user_id"], is_private=1)
    b = _drama("B", owner_user_id=principal["user_id"], is_private=1)
    owners = _drama("Owner's")
    q.add_item(principal, a, "transcribe", False, at_pc=True)
    q.add_item(principal, b, "transcribe", False, at_pc=True)
    q.add_item(None, owners, "transcribe", True, at_pc=True)
    q.start(None)

    t0 = q._clock()
    q.tick(now=t0)
    first, second, third = _items()
    assert first["status"] == second["status"] == "waiting"
    assert "almost out of disk space" in first["reason"] and "almost out of disk space" in second["reason"]
    assert third["status"] == "running"      # the owner's jobs are never held back

    jobs.finish(f"transcribe_{owners}")
    tries = len(jobs.concurrent)
    q.tick(now=t0 + 10)       # every member's items rest a while rather than being retried each tick
    assert len(jobs.concurrent) == tries and _items()[0]["status"] == "waiting"
    free["gb"] = 50
    q.tick(now=t0 + q.DISK_LOW_RETRY_SECONDS + 1)
    assert _items()[0]["status"] == "running" and _items()[0]["reason"] is None


def test_a_member_past_their_daily_limit_waits_for_tomorrow_without_retrying_every_tick(jobs):
    from jobs import user_caps
    principal = _member()
    uid = principal["user_id"]
    user_caps.set_jobs_per_day(uid, 1)
    user_caps.count_daily_start(uid)
    a = _drama("A", owner_user_id=uid, is_private=1)
    b = _drama("B", owner_user_id=uid, is_private=1)
    q.add_item(principal, a, "transcribe", False, at_pc=True)
    q.add_item(principal, b, "transcribe", False, at_pc=True)
    q.start(None)

    t0 = q._clock()
    q.tick(now=t0)
    tries = len(jobs.concurrent)
    assert tries >= 1 and jobs.started == []
    assert all(i["status"] == "waiting" and "job limit" in i["reason"] and "tomorrow" in i["reason"]
               for i in _items())
    q.tick(now=t0 + 60)
    q.tick(now=t0 + 120)
    assert len(jobs.concurrent) == tries     # resting: no start is tried
    assert q.get_queue(None)["state"] == "running"

    q.cancel_item(principal, _items()[1]["id"])
    q.retry_item(principal, _items()[1]["id"], at_pc=True)
    with q._lock:
        assert [i["not_before"] for i in q._load()["items"]][1] is None    # Retry tries it at once

    user_caps.set_jobs_per_day(uid, None)      # the PC owner lifts the limit
    q.tick(now=t0 + q.DAILY_LIMIT_RETRY_SECONDS + 1)
    assert _items()[0]["status"] == "running" and jobs.started == [f"transcribe_{a}"]


def test_a_nearly_full_drive_holds_back_only_members_not_an_admins_items(jobs, monkeypatch):
    from collections import namedtuple
    from jobs import user_caps
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(user_caps.shutil, "disk_usage", lambda _p: usage(100 << 30, 0, 5 << 30))
    member = _member()
    admin_id = db.auth_create_user("admin@example.com", is_admin=True)
    admin = {"user_id": admin_id, "is_admin": True, "permissions": ["jobs.start"]}
    theirs = _drama("Theirs", owner_user_id=member["user_id"], is_private=1)
    admins = _drama("Admin's", owner_user_id=admin_id, is_private=1)
    q.add_item(member, theirs, "transcribe", False, at_pc=True)
    q.add_item(admin, admins, "transcribe", False, at_pc=True)
    q.start(None)

    t0 = q._clock()
    q.tick(now=t0)
    members_item, admins_item = _items()
    assert members_item["status"] == "waiting" and "almost out of disk space" in members_item["reason"]
    assert admins_item["status"] == "running" and jobs.started == [f"transcribe_{admins}"]
    with q._lock:
        rests = {i["drama_id"]: i.get("not_before") for i in q._load()["items"]}
    assert rests[theirs] == t0 + q.DISK_LOW_RETRY_SECONDS and not rests[admins]


def test_a_failed_account_read_for_the_disk_hold_rests_the_item_instead_of_leaving_it_running(
        jobs, monkeypatch):
    from collections import namedtuple
    from jobs import user_caps
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(user_caps.shutil, "disk_usage", lambda _p: usage(100 << 30, 0, 5 << 30))
    member = _member()
    admin_id = db.auth_create_user("admin@example.com", is_admin=True)
    admin = {"user_id": admin_id, "is_admin": True, "permissions": ["jobs.start"]}
    q.add_item(member, _drama("A", owner_user_id=member["user_id"], is_private=1), "transcribe", False,
               at_pc=True)
    q.add_item(admin, _drama("B", owner_user_id=admin_id, is_private=1), "transcribe", False, at_pc=True)

    def unreadable(_uid):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(user_caps, "held_back_by_low_disk", unreadable)
    q.start(None)
    t0 = q._clock()
    q.tick(now=t0)
    with q._lock:
        members_item, admins_item = q._load()["items"]
    assert members_item["status"] == "waiting" and "almost out of disk space" in members_item["reason"]
    # The admin's item could not be checked, so it rests too rather than escaping the hold.
    assert admins_item["status"] == "waiting" and admins_item["not_before"] == t0 + q.DISK_LOW_RETRY_SECONDS
    assert jobs.started == []


@pytest.mark.parametrize("added_by", ["device_token", "before_by_admin_was_recorded"])
def test_an_admin_accounts_item_not_added_with_admin_rights_is_held_on_a_nearly_full_drive(
        jobs, monkeypatch, added_by):
    from collections import namedtuple
    from jobs import user_caps
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(user_caps.shutil, "disk_usage", lambda _p: usage(100 << 30, 0, 5 << 30))
    admin_id = db.auth_create_user("admin@example.com", is_admin=True)
    session = {"user_id": admin_id, "is_admin": True, "permissions": ["jobs.start"]}
    # A device token acts for the admin account with member rights only.
    token = {"user_id": admin_id, "is_admin": False, "device_token_id": 1, "permissions": ["jobs.start"]}
    held = _drama("Held", owner_user_id=admin_id, is_private=1)
    runs = _drama("Runs", owner_user_id=admin_id, is_private=1)
    q.add_item(token if added_by == "device_token" else session, held, "transcribe", False, at_pc=True)
    q.add_item(session, runs, "transcribe", False, at_pc=True)
    if added_by == "before_by_admin_was_recorded":
        with q._lock:
            doc = q._load()
            doc["items"][0].pop("by_admin")
            q._save(doc)
    q.start(None)

    t0 = q._clock()
    q.tick(now=t0)
    with q._lock:
        held_item, runs_item = q._load()["items"]
    assert held_item["status"] == "waiting" and "almost out of disk space" in held_item["reason"]
    assert held_item["not_before"] == t0 + q.DISK_LOW_RETRY_SECONDS
    assert runs_item["status"] == "running" and jobs.started == [f"transcribe_{runs}"]


def test_a_full_drive_does_not_cut_short_a_members_daily_limit_rest(jobs, monkeypatch):
    from collections import namedtuple
    from jobs import user_caps
    usage = namedtuple("usage", "total used free")
    free = {"gb": 50}
    monkeypatch.setattr(user_caps.shutil, "disk_usage",
                        lambda _p: usage(100 << 30, 0, free["gb"] << 30))
    capped, other = _member("capped@example.com"), _member("other@example.com")
    user_caps.set_jobs_per_day(capped["user_id"], 1)
    user_caps.count_daily_start(capped["user_id"])
    q.add_item(capped, _drama("A", owner_user_id=capped["user_id"], is_private=1), "transcribe", False, at_pc=True)
    q.start(None)
    t0 = q._clock()
    q.tick(now=t0)
    with q._lock:
        rest_until = q._load()["items"][0]["not_before"]
    assert rest_until == t0 + q.DAILY_LIMIT_RETRY_SECONDS

    free["gb"] = 5
    q.add_item(other, _drama("B", owner_user_id=other["user_id"], is_private=1), "transcribe", False, at_pc=True)
    q.tick(now=t0 + 1)
    with q._lock:
        capped_item, other_item = q._load()["items"]
    assert capped_item["not_before"] == rest_until and "tomorrow" in capped_item["reason"]
    assert "almost out of disk space" in other_item["reason"]


def test_members_together_cannot_lock_the_owner_out_of_the_queue(jobs):
    members = [_member(f"m{n}@example.com") for n in range(3)]
    titles = [_drama(f"M{n}", owner_user_id=m["user_id"], is_private=1) for n, m in enumerate(members)]
    share = q.MAX_MEMBER_ITEMS // 2
    for member, did in zip(members[:2], titles[:2]):
        for _ in range(share):
            q.add_item(member, did, "export", False, at_pc=True)
    with pytest.raises(ConflictError) as err:
        q.add_item(members[2], titles[2], "export", False, at_pc=True)
    assert f"at most {q.MAX_MEMBER_ITEMS} items in the queue together" in err.value.message
    owners = _drama("Owner's")
    for _ in range(q.MAX_ITEMS - q.MAX_MEMBER_ITEMS):
        q.add_item(None, owners, "export", True, at_pc=True)
    assert len(_items()) == q.MAX_ITEMS


def test_a_deferred_item_alone_keeps_the_queue_running(jobs):
    principal = _member_running_two_jobs(jobs)
    theirs = _drama("Theirs", owner_user_id=principal["user_id"], is_private=1)
    q.add_item(principal, theirs, "transcribe", False, at_pc=True)
    q.start(None)
    q.tick()
    assert _items()[0]["status"] == "waiting"
    assert q.get_queue(None)["state"] == "running"
    jobs.finish("direct_1")
    q.tick()
    assert _items()[0]["status"] == "running"


def test_bulk_add_queues_each_title_and_skips_the_refused_with_a_reason(jobs):
    a = _drama("A")
    b = _drama("B")
    paid = _drama("Paid", engine="claude")
    out = q.add_bulk(None, [a, 999999, paid, b, a], "all", False, at_pc=True)
    assert out["added"] == [a, b] and [s["drama_id"] for s in out["skipped"]] == [999999, paid]
    assert all(s["reason"] for s in out["skipped"])
    assert [(i["drama_id"], i["step"]) for i in _items()] == [
        (d, s) for d in (a, b) for s in ("transcribe", "translate", "export")]
    assert out["queue"]["state"] == "running"


def test_bulk_add_one_step_and_a_bad_step(jobs):
    a = _drama("A")
    q.add_bulk(None, [a], "export", True, at_pc=True)
    assert [(i["drama_id"], i["step"]) for i in _items()] == [(a, "export")]
    with pytest.raises(InvalidInputError):
        q.add_bulk(None, [a], "dub", True, at_pc=True)


def test_bulk_add_skips_the_titles_that_no_longer_fit_when_the_queue_fills(jobs):
    did = _drama()
    for _ in range(q.MAX_ITEMS - 2):
        q.add_item(None, did, "export", True, at_pc=True)
    a = _drama("A")
    out = q.add_bulk(None, [a], "all", True, at_pc=True)
    assert out["added"] == [] and len(out["skipped"]) == 1
    assert len(_items()) == q.MAX_ITEMS - 2


def test_bulk_add_stops_checking_after_the_queue_is_full(jobs):
    did = _drama()
    for _ in range(q.MAX_ITEMS - 2):
        q.add_item(None, did, "export", True, at_pc=True)
    a, b = _drama("A"), _drama("B")
    out = q.add_bulk(None, [a, b], "all", True, at_pc=True)
    assert out["added"] == [] and [s["drama_id"] for s in out["skipped"]] == [a, b]
    assert out["skipped"][0]["reason"] == out["skipped"][1]["reason"]


def test_bulk_add_body_refuses_an_oversized_id_or_too_many_titles():
    from pydantic import ValidationError
    from api.schemas import QueueAddBulk
    with pytest.raises(ValidationError):
        QueueAddBulk(drama_ids=[1, 2**63], step="export")
    with pytest.raises(ValidationError):
        QueueAddBulk(drama_ids=list(range(1, q.MAX_ITEMS + 2)), step="export")
    assert QueueAddBulk(drama_ids=[1, 2], step="all").drama_ids == [1, 2]


def test_a_queued_transcribe_repeats_the_run_choices_saved_on_the_title(jobs):
    did = _drama()
    transcribe_service.update_transcribe_config(
        did, run_start={"run_diarize": True, "expected_speakers": 3, "extra_names": "白鹤"})
    q.add_item(None, did, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    assert jobs.transcribe_kwargs == [{"run_diarize": True, "expected_speakers": 3, "extra_names": "白鹤"}]
    jobs.finish(f"transcribe_{did}")


def test_a_failed_job_read_before_its_record_lands_keeps_no_path(isolated_db, monkeypatch):
    """The record still says running while the in-memory job already
    failed: the item's reason comes from the raw job error, so it gets the
    /api/jobs scrub (paths and URLs), not only key redaction."""
    from services import jobs_service
    monkeypatch.setattr(background_jobs, "get_status", lambda jid: {
        "status": "error", "error": "OSError: /home/someone/private/a.wav via http://10.0.0.5/x"})
    monkeypatch.setattr(jobs_service, "get_job", lambda jid: {"status": "running"})
    finished, status, reason = q._job_outcome("translate_1")
    assert finished and status == q.FAILED
    assert "someone/private" not in reason and "10.0.0.5" not in reason


def _paid_ready(cap, monkeypatch):
    real = settings_service.get
    # The source-match check defaults to running on this PC's GPU after the batches, which keeps the overlap off.
    overrides = {"translate_alignment_check": False}
    monkeypatch.setattr(settings_service, "get",
                        lambda k, *a, **kw: overrides[k] if k in overrides else real(k, *a, **kw))
    monkeypatch.setattr(translate_run_service.translate_service, "resolve_api_key", lambda name: "k")
    cap(5.0)


def _overlap_queue(translate_engine, on):
    a = _drama("A", engine=translate_engine, lines=(("你好", ""),))
    b = _drama("B")
    q.add_item(None, a, "translate", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.set_policy(None, overlap_online_translate=on)
    q.start(None)
    return a, b


def test_transcription_starts_beside_an_online_translation_when_switched_on(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a, b = _overlap_queue("claude", True)
    q.tick()
    q.tick()
    assert jobs.started == [f"translate_{a}", f"transcribe_{b}"]
    assert [i["status"] for i in _items()] == ["running", "running"]
    jobs.finish(f"translate_{a}")
    jobs.finish(f"transcribe_{b}")
    q.tick()
    assert [i["status"] for i in _items()] == ["done", "done"]


def test_the_source_match_check_no_longer_keeps_the_overlap_off(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    real = settings_service.get
    monkeypatch.setattr(settings_service, "get",
                        lambda k, *a, **kw: True if k == "translate_alignment_check" else real(k, *a, **kw))
    monkeypatch.setattr(settings_service, "source_match_model_present", lambda: True)
    a, b = _overlap_queue("claude", True)
    q.tick()
    q.tick()
    assert jobs.started == [f"translate_{a}", f"transcribe_{b}"]


def test_overlap_is_off_by_default(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a, _b = _overlap_queue("claude", False)
    q.tick()
    q.tick()
    assert jobs.started == [f"translate_{a}"]




def test_the_same_title_never_overlaps_itself(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a = _drama("A", engine="claude")
    q.add_item(None, a, "translate", True, at_pc=True)
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.set_policy(None, overlap_online_translate=True)
    q.start(None)
    q.tick()
    q.tick()
    assert jobs.started == [f"translate_{a}"]


def _all_steps_queue(on):
    a = _drama("A", engine="claude")
    b = _drama("B", engine="claude")
    q.add_all_steps(None, a, True, at_pc=True)
    q.add_all_steps(None, b, True, at_pc=True)
    q.set_policy(None, overlap_online_translate=on)
    q.start(None)
    q.tick()
    return a, b


def test_the_next_titles_transcription_starts_beside_a_translation_in_an_all_steps_queue(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a, b = _all_steps_queue(True)
    jobs.finish(f"transcribe_{a}")
    q.tick()
    q.tick()
    assert jobs.started == [f"transcribe_{a}", f"translate_{a}", f"transcribe_{b}"]
    assert _status() == [("transcribe", "done"), ("translate", "running"), ("export", "waiting"),
                         ("transcribe", "running"), ("translate", "waiting"), ("export", "waiting")]


def test_an_all_steps_queue_runs_one_at_a_time_with_the_switch_off(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a, _b = _all_steps_queue(False)
    jobs.finish(f"transcribe_{a}")
    q.tick()
    q.tick()
    assert jobs.started == [f"transcribe_{a}", f"translate_{a}"]


def test_a_transcription_never_starts_ahead_of_an_earlier_step_of_its_own_title(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a = _drama("A", engine="claude")
    b = _drama("B", engine="claude")
    q.add_item(None, a, "translate", True, at_pc=True)
    q.add_item(None, b, "translate", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.set_policy(None, overlap_online_translate=True)
    q.start(None)
    q.tick()
    q.tick()
    assert jobs.started == [f"translate_{a}"]


def test_a_queue_transcription_never_overtakes_a_start_pressed_on_a_page(jobs, cap, monkeypatch):
    _paid_ready(cap, monkeypatch)
    a, b, c = (_drama(t, engine="claude") for t in "ABC")
    q.add_item(None, a, "translate", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.set_policy(None, overlap_online_translate=True)
    q.start(None)
    q.tick()
    q._append_items(None, c, [("translate", {})], True, now=True)
    q.tick()
    assert jobs.started == [f"translate_{a}"]


def test_a_policy_call_changes_only_what_it_sends(jobs):
    q.set_policy(None, stop_on_failure=True)
    q.set_policy(None, overlap_online_translate=True)
    state = q.get_queue(None)
    assert state["stop_on_failure"] and state["overlap_online_translate"]
    q.set_policy(None, stop_on_failure=False)
    assert q.get_queue(None)["overlap_online_translate"] is True


def test_adding_an_item_starts_the_idle_queue_by_itself(jobs):
    a = _drama("A")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.tick()
    assert jobs.started == [f"transcribe_{a}"]


def test_adding_never_overrides_a_pause_a_start_time_or_a_failure_stop(jobs):
    a = _drama("A")
    q.set_schedule(None, "23:30", now=1_900_000_000.0)
    q.add_item(None, a, "transcribe", True, at_pc=True)
    assert q.get_queue(None)["state"] == "idle"
    q.set_schedule(None, None)
    q.start(None)
    q.pause(None)
    q.add_item(None, a, "export", True, at_pc=True)
    assert q.get_queue(None)["state"] == "paused"
    with q._lock:
        doc = q._load()
        doc["state"], doc["notice"] = q.IDLE, "Stopped because an item failed."
        q._save(doc)
    q.add_item(None, a, "export", True, at_pc=True)
    assert q.get_queue(None)["state"] == "idle"
    q.tick()
    assert jobs.started == []


def test_any_admin_may_control_the_queue_but_a_member_may_not(jobs):
    admin = {"user_id": 1, "is_admin": True, "permissions": ["jobs.start"]}
    member = {"user_id": 2, "is_admin": False, "permissions": ["jobs.start"]}
    assert q.get_queue(admin)["can_control"] is True
    q.pause(admin)
    q.set_schedule(admin, "23:30", now=1_900_000_000.0)
    q.start(admin)
    with pytest.raises(ForbiddenError):
        q.pause(member)


def test_a_member_pauses_resumes_and_cancels_their_own_waiting_item(jobs):
    u = auth_service.add_user("m@example.com")
    mine = _drama("Mine", owner_user_id=u["id"], is_private=1)
    other = _drama("Other")
    member = {"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]}
    q.pause(None)
    q.start(None)
    q.add_item(None, other, "transcribe", True, at_pc=True)     # first in line, running at the next tick
    q.tick()
    q.add_item(member, mine, "transcribe", False, at_pc=True)
    item = [i for i in q.get_queue(member)["items"]][0]
    q.hold_item(member, item["id"], True)
    assert q.get_queue(member)["items"][0]["held"] is True
    jobs.finish(f"transcribe_{other}")
    q.tick()
    assert jobs.started == [f"transcribe_{other}"]              # the paused item is skipped
    q.hold_item(member, item["id"], False)
    q.tick()
    assert jobs.started == [f"transcribe_{other}", f"transcribe_{mine}"]
    q.cancel_item(member, item["id"])
    assert background_jobs.get_status(f"transcribe_{mine}")["status"] in ("cancelled", "running")
    jobs.finish(f"transcribe_{mine}")


def test_cancelling_a_waiting_item_marks_it_cancelled_and_only_its_adder_may(jobs):
    u = auth_service.add_user("m@example.com")
    v = auth_service.add_user("n@example.com")
    mine = _drama("Mine", owner_user_id=u["id"], is_private=1)
    member = {"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]}
    stranger = {"user_id": v["id"], "is_admin": False, "permissions": ["jobs.start"]}
    q.pause(None)
    q.add_item(member, mine, "transcribe", False, at_pc=True)
    item_id = q.get_queue(member)["items"][0]["id"]
    with pytest.raises(NotFoundError):
        q.cancel_item(stranger, item_id)
    q.cancel_item(member, item_id)
    assert _status() == [("transcribe", "cancelled")]
    with pytest.raises(ConflictError):
        q.cancel_item(member, item_id)


def test_a_members_add_never_starts_another_accounts_waiting_items(jobs):
    u = auth_service.add_user("m@example.com")
    mine = _drama("Mine", owner_user_id=u["id"], is_private=1)
    owners = _drama("Owners")
    member = {"user_id": u["id"], "is_admin": False, "permissions": ["jobs.start"]}
    q.pause(None)
    q.add_item(None, owners, "transcribe", True, at_pc=True)
    with q._lock:
        doc = q._load()
        doc["state"] = q.IDLE
        q._save(doc)
    q.add_item(member, mine, "transcribe", False, at_pc=True)
    q.tick()
    assert q.get_queue(None)["state"] == "idle" and jobs.started == []


# --- the overnight lane (services/queue_night.py) ------------------------------

def _at(hour, minute=0, day=28):
    import datetime
    return datetime.datetime(2026, 11, day, hour, minute).timestamp()


@pytest.fixture
def idle(monkeypatch):
    from services import queue_night
    seconds = {"value": None}
    monkeypatch.setattr(queue_night, "pc_idle_seconds", lambda: seconds["value"])
    return seconds


def test_a_tonight_item_waits_for_the_window_while_the_rest_runs_now(jobs, idle, monkeypatch):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True, tonight=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    monkeypatch.setattr(q, "_clock", lambda: _at(15))
    q.tick(now=_at(15))
    assert jobs.started == [f"transcribe_{b}"]
    jobs.finish(f"transcribe_{b}")
    q.tick(now=_at(15, 1))
    first = _items()[0]
    assert first["tonight"] and first["status"] == "waiting"
    assert first["reason"] == "Waits for tonight, 1:00-7:00."
    # Still waiting, so the queue doesn't go idle and forget it.
    assert q.get_queue(None)["state"] == "running"
    q.tick(now=_at(1, 5, day=29))
    assert jobs.started == [f"transcribe_{b}", f"transcribe_{a}"]


def test_a_tonight_item_waits_for_ten_idle_minutes_inside_the_window(jobs, idle, monkeypatch):
    a = _drama("A")
    q.add_item(None, a, "transcribe", True, at_pc=True, tonight=True)
    monkeypatch.setattr(q, "_clock", lambda: _at(2))
    idle["value"] = 60.0
    q.tick(now=_at(2))
    assert jobs.started == []
    assert _items()[0]["reason"] == "Waits until no one has used this PC's keyboard or mouse for 10 minutes."
    idle["value"] = 600.0
    q.tick(now=_at(2, 1))
    assert jobs.started == [f"transcribe_{a}"]


def test_run_now_clears_tonight_and_the_item_runs_in_turn(jobs, idle):
    a = _drama("A")
    q.add_item(None, a, "transcribe", True, at_pc=True, tonight=True)
    q.tick(now=_at(15))
    assert jobs.started == []
    item_id = _items()[0]["id"]
    assert q.set_item_tonight(None, item_id, False)["items"][0]["tonight"] is False
    q.tick(now=_at(15, 1))
    assert jobs.started == [f"transcribe_{a}"]
    with pytest.raises(ConflictError):
        q.set_item_tonight(None, item_id, True)     # running now


def test_a_window_past_midnight_and_a_same_day_one():
    from services import queue_night as n
    late = {"start": "23:00", "end": "05:00", "self_check": True}
    assert n.in_window(late, _at(23, 30)) and n.in_window(late, _at(4, 59))
    assert not n.in_window(late, _at(5)) and not n.in_window(late, _at(22, 59))
    # 23:30 on the 27th and 04:00 on the 28th are the same night.
    assert n.night_key(late, _at(23, 30, day=27)) == n.night_key(late, _at(4, day=28)) == "2026-11-27"
    day = dict(n.DEFAULT_NIGHT)
    assert n.in_window(day, _at(1)) and not n.in_window(day, _at(7))
    assert n.night_key(day, _at(3)) == "2026-11-28"


def test_set_night_checks_times_and_who_may_change_it(jobs):
    out = q.set_night(None, "22:30", "06:00", False)
    assert out["night"] == {"start": "22:30", "end": "06:00", "self_check": False}
    with pytest.raises(InvalidInputError):
        q.set_night(None, "02:00", "02:00", True)
    with pytest.raises(ForbiddenError):
        q.set_night(_member(), "01:00", "07:00", True)
    # A hand-edited window falls back to the default rather than guessing.
    with q._lock:
        doc = q._load()
        doc["night"] = {"start": "9am", "end": "07:00", "self_check": False}
        q._save(doc)
    assert q.get_queue(None)["night"] == {"start": "01:00", "end": "07:00", "self_check": False}


def test_bulk_and_all_steps_adds_can_wait_for_tonight(jobs):
    a, b = _drama("A"), _drama("B")
    q.add_bulk(None, [a], "transcribe", True, at_pc=True, tonight=True)
    q.add_all_steps(None, b, True, at_pc=True, tonight=True)
    assert [i["tonight"] for i in _items()] == [True, True, True, True]


def test_a_titles_later_steps_wait_behind_its_tonight_transcribe(jobs, idle, monkeypatch):
    a, b = _drama("A"), _drama("B")
    q.add_all_steps(None, a, True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    transcribe_a = _items()[0]["id"]
    q.set_item_tonight(None, transcribe_a, True)
    monkeypatch.setattr(q, "_clock", lambda: _at(15))
    q.tick(now=_at(15))
    # Title B goes ahead; A's Translate and Export must not start before A's Transcribe.
    assert jobs.started == [f"transcribe_{b}"]
    jobs.finish(f"transcribe_{b}")
    q.tick(now=_at(15, 1))
    assert jobs.started == [f"transcribe_{b}"]
    assert _status() == [("transcribe", "waiting"), ("translate", "waiting"), ("export", "waiting"),
                         ("transcribe", "done")]
    assert [i["reason"] for i in _items()[1:3]] == ["Waits for this title's earlier step, which runs tonight."] * 2
    q.tick(now=_at(1, 5, day=29))
    assert jobs.started == [f"transcribe_{b}", f"transcribe_{a}"]
    jobs.finish(f"transcribe_{a}")
    q.tick(now=_at(1, 6, day=29))
    assert jobs.started == [f"transcribe_{b}", f"transcribe_{a}", f"translate_{a}"]


def test_run_now_on_a_later_step_is_refused_while_its_titles_earlier_step_waits_for_tonight(jobs, idle):
    a = _drama("A")
    q.add_all_steps(None, a, True, at_pc=True, tonight=True)
    transcribe_a, translate_a, _export_a = (i["id"] for i in _items())
    with pytest.raises(ConflictError, match="Press Run now on that step first"):
        q.set_item_tonight(None, translate_a, False)
    assert [i["tonight"] for i in _items()] == [True, True, True]
    q.tick(now=_at(15))
    assert jobs.started == []
    # Run now on the Transcribe lets it, and then the Translate, run in turn by day.
    q.set_item_tonight(None, transcribe_a, False)
    q.set_item_tonight(None, translate_a, False)
    q.tick(now=_at(15, 1))
    assert jobs.started == [f"transcribe_{a}"]
    jobs.finish(f"transcribe_{a}")
    q.tick(now=_at(15, 2))
    assert jobs.started == [f"transcribe_{a}", f"translate_{a}"]


def test_a_titles_later_steps_wait_behind_its_paused_transcribe(jobs):
    a, b = _drama("A"), _drama("B")
    q.add_all_steps(None, a, True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    transcribe_a = _items()[0]["id"]
    q.hold_item(None, transcribe_a, True)
    q.tick()
    assert jobs.started == [f"transcribe_{b}"]
    jobs.finish(f"transcribe_{b}")
    q.tick()
    assert jobs.started == [f"transcribe_{b}"]
    assert [i["reason"] for i in _items()[1:3]] == ["Waits for this title's earlier step, which is paused."] * 2
    q.hold_item(None, transcribe_a, False)
    q.tick()
    assert jobs.started == [f"transcribe_{b}", f"transcribe_{a}"]
    jobs.finish(f"transcribe_{a}")
    q.tick()
    assert jobs.started == [f"transcribe_{b}", f"transcribe_{a}", f"translate_{a}"]


def test_resuming_a_paused_step_restarts_the_queue_when_another_accounts_later_step_waits(jobs):
    member = _member()
    a = _drama("A", owner_user_id=member["user_id"], is_private=1)
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(member, a, "translate", True, at_pc=True)
    transcribe_a = _items()[0]["id"]
    q.hold_item(None, transcribe_a, True)
    q.tick()
    assert jobs.started == []
    # The member's Translate still waits, so the queue stays running and Resume needs no Start.
    assert q.get_queue(None)["state"] == "running"
    q.hold_item(None, transcribe_a, False)
    q.tick()
    assert jobs.started == [f"transcribe_{a}"]


@pytest.mark.parametrize("refusal", ["returns False", "raises"])
def test_a_self_check_that_did_not_start_leaves_the_night_unrecorded(jobs, idle, monkeypatch, refusal):
    from jobs import job_launch
    from services import library_admin_service, queue_night
    started = {"value": False}
    ran = []

    def start_job(job_id, target, *a, **kw):
        ran.append(job_id)
        if not started["value"] and refusal == "raises":
            raise ConflictError("Baihe is stopping.")
        return started["value"]
    monkeypatch.setattr(job_launch, "start_job", start_job)
    monkeypatch.setattr(library_admin_service, "any_job_running", lambda: False)
    if refusal == "raises":
        with pytest.raises(ConflictError):
            q.night_tick(now=_at(2))
    else:
        q.night_tick(now=_at(2))
    assert ran == ["nightly_check"]
    assert queue_night._state()["night"] is None
    started["value"] = True
    q.night_tick(now=_at(2, 5))
    q.night_tick(now=_at(2, 10))
    assert ran == ["nightly_check"] * 2
    assert queue_night._state()["night"] == "2026-11-28"


def test_the_morning_summary_is_sent_once_after_the_window(jobs, idle, monkeypatch):
    from services import notification_service, queue_night
    told = []
    monkeypatch.setattr(notification_service, "notify_resource_alert",
                        lambda text, recovered=False: told.append(text))
    monkeypatch.setattr(queue_night, "maybe_start_self_check", lambda night, now: False)
    a, b, c = _drama("A"), _drama("B"), _drama("C")
    for did in (a, b, c):
        q.add_item(None, did, "transcribe", True, at_pc=True, tonight=True)
    jobs.fail.add(f"transcribe_{b}")
    q.night_tick(now=_at(1))
    for did in (a, b):
        q.tick(now=_at(2))
        jobs.finish(f"transcribe_{did}")
    q.tick(now=_at(3))
    q.night_tick(now=_at(6))
    assert told == []
    q.night_tick(now=_at(7, 1))
    q.night_tick(now=_at(7, 2))
    assert told == ["Overnight queue: 1 done, 1 skipped or failed, 1 still running."]


def test_a_night_with_no_tonight_items_sends_no_summary(jobs, monkeypatch):
    from services import notification_service, queue_night
    told = []
    monkeypatch.setattr(notification_service, "notify_resource_alert", lambda text, recovered=False: told.append(text))
    monkeypatch.setattr(queue_night, "maybe_start_self_check", lambda night, now: False)
    q.night_tick(now=_at(2))
    q.night_tick(now=_at(8))
    assert told == []


def test_the_self_check_starts_once_a_night_only_when_idle_and_nothing_runs(jobs, idle, monkeypatch):
    from jobs import job_launch
    from services import library_admin_service
    ran = []
    monkeypatch.setattr(job_launch, "start_job", lambda job_id, target, *a, **kw: ran.append((job_id, kw)) or True)
    busy = {"value": False}
    monkeypatch.setattr(library_admin_service, "any_job_running", lambda: busy["value"])
    q.night_tick(now=_at(15))
    idle["value"] = 30.0
    q.night_tick(now=_at(2))
    busy["value"], idle["value"] = True, None
    q.night_tick(now=_at(2, 5))
    assert ran == []
    busy["value"] = False
    q.night_tick(now=_at(2, 10))
    q.night_tick(now=_at(3))
    assert [job_id for job_id, _ in ran] == ["nightly_check"]
    assert ran[0][1]["gpu_touching"] is True and ran[0][1]["line_fields"] == ()
    q.night_tick(now=_at(2, day=29))
    assert len(ran) == 2
    q.set_night(None, "01:00", "07:00", False)
    q.night_tick(now=_at(2, day=30))
    assert len(ran) == 2


def test_the_self_check_waits_for_tonights_own_items(jobs, idle, monkeypatch):
    from services import queue_night
    tried = []
    monkeypatch.setattr(queue_night, "maybe_start_self_check", lambda night, now: tried.append(now))
    q.add_item(None, _drama("A"), "transcribe", True, at_pc=True, tonight=True)
    q.night_tick(now=_at(2))
    assert tried == []


def test_a_check_alerts_only_on_its_second_failed_night_in_a_row(isolated_db):
    from services import queue_night as n
    fail = {"id": "asr", "label": "Transcription", "status": "fail", "reason": "bad key sk-abcdefghijklmnopqrstuvwx"}
    ok = {**fail, "status": "pass", "reason": "ok"}
    skip = {**fail, "status": "skipped", "reason": "not installed"}
    assert n.record_results([fail]) == []
    assert n.record_results([skip]) == []          # a skipped night neither breaks nor extends the run
    alerts = n.record_results([fail])
    assert len(alerts) == 1 and "two nights in a row" in alerts[0] and "Transcription" in alerts[0]
    assert "sk-abcdefghijklmnopqrstuvwx" not in alerts[0]
    assert n.record_results([fail]) == []          # one alert per run of failures
    assert n.record_results([ok]) == []
    assert n.record_results([fail]) == []


class _NightEngine:
    name, model, free_tier, last_usage = "deepseek", "deepseek-chat", False, None
    error = None

    def translate_batch(self, texts, context=None):
        if self.error:
            raise RuntimeError(self.error)
        self.last_usage = {"input_tokens": 20, "output_tokens": 5}
        return ["Hello" for _ in texts]


@pytest.fixture
def night_engine(isolated_db, monkeypatch):
    from engine_backends import engine_registry
    from services import engine_routing_service, translate_run_service, translate_service
    engine = _NightEngine()
    status = {"needs_key": True, "key_configured": True}
    cap = {"usd": 5.0}
    monkeypatch.setattr(engine_routing_service, "resolve_capability", lambda c: "deepseek")
    monkeypatch.setattr(engine_routing_service, "engine_status", lambda e: status)
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda e: "sk-test")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: engine)
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: cap["usd"])
    return engine, status, cap


def _usage_rows():
    import contextlib
    with contextlib.closing(db.get_conn()) as c:
        return c.execute("select count(*) from usage_log").fetchone()[0]


def test_the_paid_check_is_one_call_counted_in_the_monthly_cap(night_engine):
    from services import queue_night as n
    from services.engine_routing_service import ENGINE_TEST_PREFIX
    assert n._paid_check()["status"] == "pass"
    assert _usage_rows() == 1 and db.get_month_spend() > 0
    assert db.get_app_setting(ENGINE_TEST_PREFIX + "deepseek")["ok"] is True


def test_the_paid_check_is_skipped_without_a_key_a_cap_or_room_under_it(night_engine, monkeypatch):
    from services import queue_night as n
    engine, status, cap = night_engine
    status["key_configured"] = False
    assert n._paid_check() is None
    status["key_configured"] = True
    cap["usd"] = 0.0
    assert n._paid_check() is None
    cap["usd"] = 5.0
    monkeypatch.setattr(db, "get_month_spend", lambda *a, **k: 5.0)
    assert n._paid_check() is None
    assert _usage_rows() == 0


def test_a_keyless_engine_is_still_checked_and_metered(night_engine):
    from services import queue_night as n
    _engine, status, _cap = night_engine
    status["needs_key"] = False      # a hosted Ollama model is billed though it needs no key
    assert n._paid_check()["status"] == "pass" and _usage_rows() == 1


def test_the_self_check_makes_no_unmetered_translation_call(night_engine, monkeypatch):
    import background_jobs
    from services import queue_night as n, real_model_check_service as checks
    ran = []
    monkeypatch.setattr(checks, "_CHECKS", tuple(
        (cid, label, lambda cid=cid, **_kw: ran.append(cid) or "ok")
        for cid, label in (("asr", "Transcription"), ("ocr", "OCR"), ("translate", "Translation (Ollama)"))))
    monkeypatch.setattr(checks.whisper_models, "release_gpu_models", lambda: None)
    monkeypatch.setattr(background_jobs, "update_progress", lambda *a, **k: None)
    monkeypatch.setattr(background_jobs, "set_result", lambda *a, **k: None)
    n.run_self_check()
    assert ran == ["asr", "ocr"] and _usage_rows() == 1


def test_a_blank_answer_fails_the_paid_check(night_engine, monkeypatch):
    from services import queue_night as n
    engine, _status, _cap = night_engine
    monkeypatch.setattr(engine, "translate_batch", lambda texts, context=None: ["" for _ in texts])
    assert n._paid_check()["status"] == "fail"


def test_a_refused_key_fails_the_paid_check_without_showing_it(night_engine):
    from services import queue_night as n
    engine, _status, _cap = night_engine
    engine.error = "401 refused for key sk-abcdefghijklmnopqrstuvwx"
    result = n._paid_check()
    assert result["status"] == "fail" and "401 refused" in result["reason"]
    assert "sk-abcdefghijklmnopqrstuvwx" not in result["reason"]


def test_an_unreadable_idle_time_counts_as_idle(monkeypatch):
    from services import queue_night as n
    monkeypatch.setattr(n, "pc_idle_seconds", lambda: None)
    assert n.pc_idle()
    monkeypatch.setattr(n, "pc_idle_seconds", lambda: 599.0)
    assert not n.pc_idle()


def test_the_morning_summary_counts_a_tonight_item_started_on_the_windows_first_poll(jobs, idle, monkeypatch):
    from services import notification_service, queue_night
    told = []
    monkeypatch.setattr(notification_service, "notify_resource_alert", lambda text, recovered=False: told.append(text))
    monkeypatch.setattr(queue_night, "maybe_start_self_check", lambda night, now: False)
    a = _drama("A")
    q.add_item(None, a, "transcribe", True, at_pc=True, tonight=True)
    q.tick(now=_at(23, day=27))
    q.night_tick(now=_at(23, day=27))
    q.tick(now=_at(1, 0, day=28))           # the runner ticks first, then night_tick reads its own clock
    q.night_tick(now=_at(1, 0, day=28) + 0.01)
    jobs.finish(f"transcribe_{a}")
    q.tick(now=_at(3, day=28))
    q.night_tick(now=_at(7, 5, day=28))
    assert told == ["Overnight queue: 1 done, 0 skipped or failed."]


def test_a_tonight_step_holds_back_the_rest_of_its_run(jobs, idle):
    a = _drama("A")
    q._append_items(None, a, [("transcribe", {}), ("translate", {})], True, chain="c1")
    q.set_item_tonight(None, _items()[0]["id"], True)
    q.tick(now=_at(15))
    assert [i["status"] for i in _items()] == ["waiting", "waiting"] and jobs.started == []
    q.tick(now=_at(1, 30, day=28))
    assert jobs.started == [f"transcribe_{a}"]


def test_a_page_started_step_offers_no_run_tonight(jobs):
    a = _drama("A")
    q._append_items(None, a, [("transcribe", {}), ("translate", {})], True, chain="c1", now=True)
    q._append_items(None, _drama("B"), [("transcribe", {})], True)
    assert [i["page_run"] for i in q.get_queue(None)["items"]] == [True, True, False]


def _restart(jobs):
    """Two items, the first running, then a restart in this test's process."""
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    db.save_job_record(f"transcribe_{a}", "cancelled", error=background_jobs.INTERRUPTED_MESSAGE)
    jobs.finish(f"transcribe_{a}")
    return a, b


def test_a_restart_counts_the_items_it_stopped(jobs):
    import time
    before = time.time() - 1
    a, _b = _restart(jobs)
    q.restore_at_startup()
    assert q.interrupted_since(before) == [f"transcribe_{a}"]
    assert q.interrupted_since(time.time() + 60) == []


def test_run_them_again_puts_interrupted_items_back_and_starts_the_queue(jobs):
    a, _b = _restart(jobs)
    q.restore_at_startup()
    assert q.get_queue(None)["state"] == "idle"
    out = q.retry_interrupted(None, holds_paid=True, at_pc=True)
    assert out == {"retried": 1, "skipped_paid": 0, "skipped_stale": 0, "started": True}
    state = q.get_queue(None)
    assert state["state"] == "running"
    assert [i["status"] for i in state["items"]] == ["waiting", "waiting"]


def test_run_them_again_leaves_a_paid_item_for_a_presser_without_engines_paid(jobs):
    free, paid = _drama("Free", engine="echo"), _drama("Paid", engine="claude")
    q.add_item(None, free, "translate", True, at_pc=True)
    q.add_item(None, paid, "translate", True, at_pc=True)
    with q._lock:
        doc = q._load()
        for item in doc["items"]:
            q._finish(item, q.INTERRUPTED, q._INTERRUPTED, 0.0)
        q._save(doc)
    out = q.retry_interrupted(None, holds_paid=False, at_pc=True)
    assert out["retried"] == 1 and out["skipped_paid"] == 1
    by_title = {i["title"]: i["status"] for i in q.get_queue(None)["items"]}
    assert by_title == {"Free": "waiting", "Paid": "interrupted"}


def _interrupt_all():
    with q._lock:
        doc = q._load()
        for item in doc["items"]:
            q._finish(item, q.INTERRUPTED, q._INTERRUPTED, 0.0)
        q._save(doc)


def test_the_paid_check_follows_the_engine_the_item_would_run_on(monkeypatch):
    def item(step, settings=None, did=0):
        return {"step": step, "settings": settings or {}, "drama_id": did}
    paid_title = _drama("Paid", engine="claude")
    # A free engine of the item's own wins over the title's saved paid one.
    assert q._may_use_paid(item("run_translate", {"engine": "echo"}, paid_title)) is False
    assert q._may_use_paid(item("translate", {}, paid_title)) is True
    # Ollama is open to every account on its members' hosted tag, not on another hosted tag.
    assert q._may_use_paid(item("names", {"engine": "ollama", "model": "gemma4:31b-cloud"}, paid_title)) is False
    assert q._may_use_paid(item("names", {"engine": "ollama", "model": "qwen3-coder:480b-cloud"}, paid_title)) is True
    # An engine without a model is judged on that engine's default, as the start is.
    monkeypatch.setattr(q.engine_registry, "effective_default_model",
                        lambda e: "qwen3-coder:480b-cloud" if e == "ollama" else None)
    assert q._may_use_paid(item("names", {"engine": "ollama"}, paid_title)) is True
    # Page-run steps count too.
    assert q._may_use_paid(item("run_scanlate", {"engine": "claude"}, paid_title)) is True
    assert q._may_use_paid(item("lines", {}, paid_title)) is True
    assert q._may_use_paid(item("export", {}, paid_title)) is False


def test_run_them_again_skips_an_item_whose_settings_no_longer_apply(jobs, monkeypatch):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    _interrupt_all()

    def stale(drama, settings):
        if drama["id"] == a:
            raise InvalidInputError("That Whisper model is no longer offered.")
        return dict(drama)
    monkeypatch.setattr(q.transcribe_options_service, "apply_run_overrides", stale)
    out = q.retry_interrupted(None, holds_paid=False, at_pc=True)
    assert out["retried"] == 1 and out["skipped_stale"] == 1 and out["skipped_paid"] == 0
    assert [i["status"] for i in q.get_queue(None)["items"]] == ["interrupted", "waiting"]


def test_run_them_again_skips_an_item_whose_transcriber_is_gone(jobs, monkeypatch):
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    _interrupt_all()

    def gone(drama, settings):
        if drama["id"] == a:
            raise UnsupportedOperationError("That transcriber isn't available on this PC.")
        return dict(drama)
    monkeypatch.setattr(q.transcribe_options_service, "apply_run_overrides", gone)
    out = q.retry_interrupted(None, holds_paid=False, at_pc=True)
    assert out["retried"] == 1 and out["skipped_stale"] == 1


def test_run_them_again_touches_only_the_callers_items(jobs):
    member = auth_service.add_user("member@example.com")
    theirs = _drama("Theirs")
    q.add_item(None, theirs, "transcribe", True, at_pc=True)
    with q._lock:
        doc = q._load()
        q._finish(doc["items"][0], q.INTERRUPTED, q._INTERRUPTED, 0.0)
        q._save(doc)
    principal = {"user_id": member["id"], "is_admin": False, "permissions": ("jobs.start",)}
    assert q.retry_interrupted(principal, holds_paid=True, at_pc=False)["retried"] == 0
    assert q.get_queue(None)["items"][0]["status"] == "interrupted"


def test_runner_loop_survives_a_scan_database_error(monkeypatch):
    """One failing scan must not end the runner thread; nothing would restart it."""
    import sqlite3
    ticks = []

    def tick():
        ticks.append(1)
        if len(ticks) >= 2:
            q._stop.set()

    def boom():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(q, "tick", tick)
    monkeypatch.setattr(q, "night_tick", lambda: None)
    monkeypatch.setattr(q.series_auto_service, "scan", boom)
    monkeypatch.setattr(q.inbox_service, "scan", boom)
    monkeypatch.setattr(q, "POLL_SECONDS", 0)
    q._stop.clear()
    try:
        q._loop()
    finally:
        q._stop.clear()
    assert len(ticks) == 2


# A started job is never lost: when recording its id fails, the next tick must
# not read the claim as "never started" and start the next item beside it.
def test_failed_save_of_the_started_job_id_does_not_start_a_second_item(jobs, monkeypatch):
    import sqlite3
    a, b = _drama("A"), _drama("B")
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.add_item(None, b, "transcribe", True, at_pc=True)
    q.start(None)
    real_save = q._save
    failures = []

    def flaky_save(doc):
        # The claim's save has no job id yet; only the save that records the started job's id fails.
        if not failures and any(i["status"] == "running" and i["job_id"] for i in doc["items"]):
            failures.append(1)
            raise sqlite3.OperationalError("database is locked")
        real_save(doc)

    monkeypatch.setattr(q, "_save", flaky_save)
    with pytest.raises(sqlite3.OperationalError):
        q.tick()
    assert jobs.started == [f"transcribe_{a}"]
    q.tick()
    assert jobs.started == [f"transcribe_{a}"], "the next item started while the first job still runs"
    assert _items()[0]["status"] == "running"


# An item follows the run it started, not any later run that reuses the job id.
@pytest.mark.parametrize("queued_run_fails", [True, False])
def test_item_keeps_its_own_runs_outcome_when_the_title_page_reruns_the_job(jobs, queued_run_fails):
    a = _drama("A")
    job_id = f"transcribe_{a}"
    if queued_run_fails:
        jobs.fail.add(job_id)     # FakeJobs reads it when the run starts
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    jobs.finish(job_id)
    # The title page's Transcribe starts the same job id before the queue's next poll.
    jobs.gates.pop(job_id)
    if queued_run_fails:
        jobs.fail.discard(job_id)
    else:
        jobs.fail.add(job_id)
    transcribe_service.start_transcribe_run(a)
    q.tick()
    jobs.finish(job_id)
    q.tick()
    expected = "failed" if queued_run_fails else "done"
    assert _items()[0]["status"] == expected, "the item took the title page run's outcome"


# The GPU guard ends a run and starts it again under the same id: the new run is still the item's.
def test_an_item_follows_its_job_through_a_gpu_guard_restart(jobs, monkeypatch):
    from jobs import gpu_guard
    a = _drama("A")
    job_id = f"transcribe_{a}"
    jobs.fail.add(job_id)
    q.add_item(None, a, "transcribe", True, at_pc=True)
    q.start(None)
    q.tick()
    pending = {job_id}
    monkeypatch.setattr(gpu_guard, "restart_pending", lambda jid: jid in pending)
    jobs.finish(job_id)
    q.tick()
    assert _items()[0]["status"] == "running"
    jobs.gates.pop(job_id)
    jobs.fail.discard(job_id)
    transcribe_service.start_transcribe_run(a)
    pending.clear()
    q.tick()
    assert _items()[0]["status"] == "running"
    jobs.finish(job_id)
    q.tick()
    assert _items()[0]["status"] == "done"
