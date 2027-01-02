"""Debug copy of Live caption text (live/live_keep.py)."""

import json
import os
import time

import pytest

from live import live_keep
from services import developer_mode_service as svc

CUE = {"start": 0.0, "end": 2.5, "text": "你好", "translated": "Hello", "translation": "done"}


@pytest.fixture
def folder(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr(live_keep, "_folder", lambda: str(tmp_path))
    monkeypatch.setattr(live_keep, "_files", lambda: sorted(
        ((os.path.getmtime(p), os.path.getsize(p), p)
         for p in (str(tmp_path / n) for n in os.listdir(tmp_path) if n.endswith(".jsonl"))), reverse=True))
    live_keep.forget_cached_switch()
    yield tmp_path
    live_keep.forget_cached_switch()


def _lines_of(folder, want, timeout=5.0):
    """The background writer is asynchronous: poll until `want` lines are on disk."""
    end = time.time() + timeout
    while time.time() < end:
        files = [f for f in os.listdir(folder) if f.endswith(".jsonl")]
        if files:
            lines = (folder / files[0]).read_text(encoding="utf-8").splitlines()
            if len(lines) >= want:
                return [json.loads(x) for x in lines]
        time.sleep(0.02)
    raise AssertionError("lines never reached the disk")


def _turn_on(db):
    db.set_app_setting("assistant.developer_mode", True)
    db.set_app_setting("live_keep_captions", True)
    live_keep.forget_cached_switch()


def test_off_by_default_even_for_the_pc_owner(folder):
    assert live_keep.wanted_for({"is_local_owner": True}) is False


def test_needs_both_developer_mode_and_the_keep_switch(folder, isolated_db):
    isolated_db.set_app_setting("live_keep_captions", True)
    live_keep.forget_cached_switch()
    assert live_keep.wanted_for(None) is False
    isolated_db.set_app_setting("assistant.developer_mode", True)
    live_keep.forget_cached_switch()
    assert live_keep.wanted_for(None) is True


def test_only_sessions_the_pc_owner_started_are_kept(folder, isolated_db):
    _turn_on(isolated_db)
    assert live_keep.wanted_for({"is_local_owner": True}) is True
    assert live_keep.wanted_for({"is_local_owner": False, "user_id": 7}) is False


def test_a_chunk_is_kept_with_text_english_times_and_settings(folder):
    kept = live_keep.KeptSession("live_abcdef0123456789", {"language": "zh", "model": "m"})
    kept.chunk(3, [CUE], {"audio_s": 7.5, "whisper_s": 0.8, "queue_wait_s": 0.0, "total_s": 3.3})
    kept.ended("Stop")
    start, chunk, end = _lines_of(folder, 3)
    assert start["setup"] == {"language": "zh", "model": "m"}
    assert chunk["chunk"] == 3 and chunk["total_s"] == 3.3
    assert chunk["cues"] == [{"start": 0.0, "end": 2.5, "text": "你好", "english": "Hello", "state": "done"}]
    assert end["reason"] == "Stop"


def test_a_session_file_stops_growing_at_its_cap_but_still_gets_its_end_line(folder, monkeypatch):
    monkeypatch.setattr(live_keep, "MAX_SESSION_BYTES", 600)
    kept = live_keep.KeptSession("live_cap00000000000", {})
    for n in range(20):
        kept.chunk(n, [CUE], {})
    kept.ended("Stop")
    time.sleep(0.5)
    lines = _lines_of(folder, 2)
    assert lines[-1]["kind"] == "end"
    assert len(lines) < 20


def test_sweep_drops_old_and_surplus_sessions_but_never_the_open_one(folder, monkeypatch):
    monkeypatch.setattr(live_keep, "MAX_SESSIONS", 2)
    paths = []
    for n in range(4):
        path = folder / f"s{n}.jsonl"
        path.write_text("{}\n")
        os.utime(path, (time.time() - 10 * (4 - n),) * 2)
        paths.append(str(path))
    live_keep._sweep(keep=paths[0])
    # s0 is the oldest but open; of the rest only the newest beyond the cap survive.
    assert sorted(os.listdir(folder)) == ["s0.jsonl", "s2.jsonl", "s3.jsonl"]
    os.utime(paths[3], (1, 1))
    live_keep._sweep(keep=paths[0])
    assert "s3.jsonl" not in os.listdir(folder)


def test_clear_deletes_everything_and_usage_counts_it(folder):
    (folder / "a.jsonl").write_text("{}\n")
    (folder / "b.jsonl").write_text("{}\n")
    assert svc.live_keep_usage()["sessions"] == 2
    assert svc.clear_live_keep() == {"deleted": 2}
    assert svc.live_keep_usage() == {"sessions": 0, "bytes": 0}


def test_routes_toggle_usage_and_clear(client, folder):
    out = client.post("/api/developer-mode", json={"developer_mode": True, "live_keep_captions": True})
    assert out.json()["live_keep_captions"] is True
    (folder / "a.jsonl").write_text("{}\n")
    assert client.get("/api/developer-mode/live-keep").json()["sessions"] == 1
    assert client.delete("/api/developer-mode/live-keep").json() == {"deleted": 1}
