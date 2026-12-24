"""Chapter checks when two processes (the API and Streamlit) both run the
scheduler: a cycle is claimed atomically, and a new chapter is notified
(and returned for auto-import) exactly once. Fakes only; no network."""
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import db
from lib import pid as pid_lib
from sources import registry, store
from services import chapter_check_service

from .sources_helpers import ScriptedTransport, make_client
from .test_sources_workflows import FakeComicSource


def _ch(cid):
    return SimpleNamespace(chapter_id=cid, title=f"Ch {cid}")


def test_record_new_chapters_is_idempotent(isolated_db):
    store.track_series("src", "s1", "Series")
    first = store.record_new_chapters("src", "s1", [_ch("c1"), _ch("c2"), _ch("c1")])
    assert [c.chapter_id for c in first] == ["c1", "c2"]
    assert store.record_new_chapters("src", "s1", [_ch("c1"), _ch("c2")]) == []
    assert sorted(n["chapter_id"] for n in store.list_notifications()) == ["c1", "c2"]


def test_concurrent_recorders_notify_once(isolated_db):
    store.track_series("src", "s1", "Series")
    barrier = threading.Barrier(4)
    results = []

    def worker():
        barrier.wait()
        results.append(store.record_new_chapters("src", "s1", [_ch(f"c{i}") for i in range(20)]))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sum(len(r) for r in results) == 20
    notes = store.list_notifications()
    assert len(notes) == 20 and len({n["chapter_id"] for n in notes}) == 20


def test_claim_lease_and_release(isolated_db):
    t1 = store.claim_check_cycle(1000.0, lease_seconds=60)
    assert t1 is not None
    assert store.claim_check_cycle(1010.0, lease_seconds=60) is None       # still held
    t2 = store.claim_check_cycle(1100.0, lease_seconds=60)                  # expired: taken over
    assert t2 is not None
    store.release_check_cycle(t1)                 # the stale owner can't clear the new claim
    assert store.claim_check_cycle(1110.0, lease_seconds=60) is None
    store.release_check_cycle(t2)
    assert store.claim_check_cycle(1120.0, lease_seconds=60) is not None


def _claims():
    """Another process that claims the check cycle and waits to be killed."""
    code = ("import sys, time\nimport db\nfrom sources import store\ndb.configure_library_dir(sys.argv[1])\n"
            "print(store.claim_check_cycle(time.time(), 7200), flush=True)\ntime.sleep(60)\n")
    return subprocess.Popen([sys.executable, "-c", code, db.LIBRARY_DIR], stdout=subprocess.PIPE,
                            cwd=Path(__file__).resolve().parent.parent)


def test_a_check_that_was_killed_does_not_hold_up_the_next_one(isolated_db):
    store.track_series("src", "s1", "Series")
    other = _claims()
    try:
        assert float(other.stdout.readline()) > 0
        assert store.claim_check_cycle(time.time(), 7200) is None      # it still runs
        with store.connect() as conn:
            assert store.check_running(conn, 7200) is True
    finally:
        other.kill()
        other.communicate()
    with store.connect() as conn:
        assert store.check_running(conn, 7200) is False                # a move need not wait either
    assert store.claim_check_cycle(time.time(), 7200) is not None


def test_a_claim_whose_process_id_went_to_another_program_is_over(isolated_db, monkeypatch):
    assert store.claim_check_cycle(time.time(), 7200) is not None
    assert store.claim_check_cycle(time.time(), 7200) is None
    monkeypatch.setattr(pid_lib, "process_start_token", lambda pid: None)
    assert store.claim_check_cycle(time.time(), 7200) is None          # can't tell: it may still run
    monkeypatch.setattr(pid_lib, "process_start_token", lambda pid: "another start")
    assert store.claim_check_cycle(time.time(), 7200) is not None


def test_a_claim_that_names_no_process_waits_out_its_lease(isolated_db):
    """One an older version left."""
    store.set_setting("check_cycle_started_at", time.time())
    assert store.claim_check_cycle(time.time(), 7200) is None
    for unreadable in ({}, [1], {"pid": "x"}, {"pid": True}):
        store.set_setting("check_cycle_owner", unreadable)
        assert store.claim_check_cycle(time.time(), 7200) is None


def _adapter(chapters):
    return FakeComicSource(make_client("fake_comic", ScriptedTransport()), chapters=chapters)


def test_second_cycle_while_one_runs_is_skipped(isolated_db, monkeypatch):
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    store.track_series("fake_comic", "s1", "Series")
    gate, entered = threading.Event(), threading.Event()

    class Slow(FakeComicSource):
        def get_chapters(self, series_id):
            entered.set()
            gate.wait(10)
            return super().get_chapters(series_id)

    slow = Slow(make_client("fake_comic", ScriptedTransport()), chapters=[("c1", "1")])
    out = {}
    t = threading.Thread(target=lambda: out.update(
        a=chapter_check_service.run_check_cycle(adapter_factory=lambda n: slow)))
    t.start()
    assert entered.wait(10)
    other = _adapter([("c1", "1")])
    second = chapter_check_service.run_check_cycle(adapter_factory=lambda n: other)
    assert second["skipped"] is True and second["checked"] == 0
    gate.set()
    t.join(10)
    assert out["a"]["new"] == 1 and "skipped" not in out["a"]
    assert len(store.list_notifications()) == 1
    # released at the end: a manual cycle runs again
    assert "skipped" not in chapter_check_service.run_check_cycle(adapter_factory=lambda n: other)


def test_scheduled_cycle_leaves_what_another_process_just_checked(isolated_db, monkeypatch):
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    store.track_series("fake_comic", "s1", "Series")
    store.set_setting("check_interval_hours", 1)
    called = []
    adapter = _adapter([("c1", "1")])
    factory = lambda n: called.append(n) or adapter  # noqa: E731
    store.mark_checked("fake_comic", "s1")      # the other process's cycle
    assert chapter_check_service.run_check_cycle(adapter_factory=factory, scheduled=True)["checked"] == 0
    assert called == []
    with store.connect() as conn:
        conn.execute("UPDATE tracked_series SET last_checked=?, next_check_at=NULL", (time.time() - 2 * 3600,))
    out = chapter_check_service.run_check_cycle(adapter_factory=factory, scheduled=True)
    assert out["checked"] == 1 and called == ["fake_comic"]


def test_scheduler_loop_starts_scheduled_cycles(isolated_db, monkeypatch):
    calls = []
    monkeypatch.setattr(chapter_check_service, "start_check_now", lambda **k: calls.append(k))
    monkeypatch.setattr(chapter_check_service, "_scheduler_started", False)
    monkeypatch.setattr(store, "list_tracked_series", lambda: [{"source": "x"}])
    monkeypatch.setattr(chapter_check_service, "check_due", lambda: True)
    chapter_check_service.ensure_scheduler_started(poll_seconds=3600)
    end = time.time() + 5
    while not calls and time.time() < end:
        time.sleep(0.01)
    assert calls[0] == {"scheduled": True}
