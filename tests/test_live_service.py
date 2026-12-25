"""Tests for services/live_service.py (Live capture L-1). Fully mocked:
no ffmpeg, yt-dlp, Whisper or network."""
import os
import re
import socket
import threading
import time

import pytest

import background_jobs
from jobs import job_launch, job_runner
from live import live_pipeline
from live import live_translate
from services import live_service, translate_service
from lib.errors import (ConflictError, DependencyUnavailableError, ForbiddenError,
                                     InvalidInputError, NotFoundError)

_REAL_CAPTURE = live_translate.start_segment_capture
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class FakeProc:
    error = None

    def __init__(self):
        self.stopped = False

    def poll(self):
        return 0 if self.stopped else None


@pytest.fixture
def live(monkeypatch, isolated_db):
    background_jobs.clear_all_jobs()
    live_service._sessions.clear()
    monkeypatch.setattr(job_launch, "get_gpu_limit_enabled", lambda: False)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: PUBLIC)
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: "sk-test")
    monkeypatch.setattr(live_translate, "resolve_stream_url", lambda url, **k: "http://media")
    calls = {"process": [], "procs": []}

    def fake_capture(source_url, out_dir, segment_seconds, proxy=None, **kw):
        calls["out_dir"] = out_dir
        calls["proxy"] = proxy
        p = FakeProc()
        calls["procs"].append(p)
        return p

    monkeypatch.setattr(live_translate, "start_segment_capture", fake_capture)
    monkeypatch.setattr(live_translate, "stop_capture", lambda proc, **kw: setattr(proc, "stopped", True))
    yield calls
    for sid in list(live_service._sessions):
        live_translate.bump_generation(sid)
        background_jobs.request_cancel(sid)
    _wait(lambda: not any(background_jobs.is_running(s) for s in live_service._sessions))
    background_jobs.clear_all_jobs()
    live_service._sessions.clear()


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _start(**kw):
    args = dict(url="https://www.youtube.com/watch?v=abc", engine="fake")
    args.update(kw)
    return live_service.start_session(**args)["session_id"]


def _terminal(sid):
    return _wait(lambda: live_service.get_session(sid)["status"] in ("done", "error", "cancelled")
                 and not background_jobs.is_running(sid))


# --- URL / input validation ------------------------------------------------

@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x",
                                 "javascript:alert(1)", "", "https://user:pw@example.com/"])
def test_bad_urls_rejected(live, url):
    with pytest.raises(InvalidInputError):
        live_service.start_session(url, engine="fake")
    assert live_service._sessions == {}


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"])
def test_private_hosts_rejected(live, monkeypatch, ip):
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda *a, **k: [(fam, socket.SOCK_STREAM, 6, "", (ip, 443))])
    with pytest.raises(InvalidInputError):
        live_service.start_session("https://internal.example/", engine="fake")


def test_url_check_does_not_fetch(live, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("fetched"))
    _start()


@pytest.mark.parametrize("kw", [{"source_language": "xx"}, {"whisper_size": "huge"},
                                {"segment_seconds": "abc"}, {"max_minutes": "abc"},
                                {"engine": "nope"}])
def test_bad_options_rejected(live, kw):
    with pytest.raises(InvalidInputError):
        _start(**kw)


def test_the_japanese_model_is_for_japanese_streams_only(live):
    seen = []
    live_translate_run = live_translate.run_live_job
    try:
        live_translate.run_live_job = lambda job_id, url, out_dir, seg, lang, size, *a, **k: seen.append((lang, size))
        sid = _start(whisper_size="ja-1.5b", source_language="ja")
        assert _terminal(sid)
    finally:
        live_translate.run_live_job = live_translate_run
    assert seen == [("ja", "ja-1.5b")]
    for language in ("zh", "ko"):
        with pytest.raises(InvalidInputError, match="Japanese"):
            _start(whisper_size="ja-1.5b", source_language=language)


def test_form_options_start_chinese_on_a_shorter_chunk_only():
    options = live_service.form_options()
    assert options["language_chunk_defaults"] == {"zh": {"segment_seconds": 6, "overlap_seconds": 1.5}}
    assert options["defaults"]["segment_seconds"] == 10


def test_form_options_carry_the_language_rules():
    options = live_service.form_options()
    assert "ja-1.5b" in options["whisper_sizes"]
    assert set(options["whisper_exclusions"]["ja-1.5b"]) == {"zh", "ko", "id", "th"}


def test_missing_key_is_dependency_error(live, monkeypatch):
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: None)
    with pytest.raises(DependencyUnavailableError):
        _start(engine="claude")


@pytest.mark.parametrize("ffmpeg, ytdlp, message", [
    (None, True, live_service.FFMPEG_MISSING),
    ("/usr/bin/ffmpeg", False, live_service.YTDLP_MISSING),
    ("/usr/bin/ffmpeg", True, None),
])
def test_missing_tool_names_the_tool(monkeypatch, ffmpeg, ytdlp, message):
    import shutil
    from services import url_media_service
    monkeypatch.setattr(shutil, "which", lambda name: ffmpeg if name == "ffmpeg" else None)
    monkeypatch.setattr(url_media_service, "yt_dlp_installed", lambda: ytdlp)
    assert live_service.missing_tool.real() == message


def test_a_missing_tool_refuses_start_before_any_job(live, monkeypatch):
    monkeypatch.setattr(live_service, "missing_tool", lambda: live_service.FFMPEG_MISSING)
    with pytest.raises(DependencyUnavailableError, match="needs ffmpeg"):
        _start()
    assert live_service._sessions == {}


def test_a_capture_error_reads_as_its_own_message(live, monkeypatch):
    def boom(*a, **k):
        raise live_translate.LiveCaptureError(
            "Couldn't resolve that stream URL: This live event will begin in 2 hours.\n\nmore")
    monkeypatch.setattr(live_translate, "run_live_job", boom)
    sid = _start()
    assert _terminal(sid)
    assert live_service.get_session(sid)["message"] == \
        "Couldn't resolve that stream URL: This live event will begin in 2 hours."


def test_a_refused_stream_address_reads_without_the_error_class(live, monkeypatch):
    def refused(*a, **k):
        raise DependencyUnavailableError("The address could not be resolved. Check the URL and your connection.")
    monkeypatch.setattr(live_translate, "run_live_job", refused)
    sid = _start()
    assert _terminal(sid)
    assert live_service.get_session(sid)["message"] == \
        "The address could not be resolved. Check the URL and your connection."


def test_stop_on_a_finished_session_leaves_no_generation_behind(live, monkeypatch):
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: None)
    sid = _start()
    assert _terminal(sid)
    live_translate.drop_generation(sid)
    live_service.stop_session(sid)
    assert sid not in live_translate._generations


def test_stop_on_a_queued_session_leaves_no_generation_behind(live, monkeypatch):
    monkeypatch.setattr(job_launch, "get_gpu_limit_enabled", lambda: True)
    monkeypatch.setattr(job_launch, "_gpu_slot_available_locked", lambda *a: False)
    monkeypatch.setattr(job_runner, "_gpu_slot_available_locked", lambda *a: False)
    sid = _start(use_gpu=True)
    assert background_jobs.get_status(sid)["status"] == "queued"
    assert live_service.stop_session(sid)["finishing"] is False
    assert background_jobs.get_status(sid)["status"] == "cancelled"
    assert sid not in live_translate._generations


def test_status_carries_the_session_language(live):
    sid = _start(source_language="ja")
    assert live_service.get_session(sid)["source_language"] == "ja"


def test_start_passes_the_ticked_languages_on_and_status_says_auto(live, monkeypatch):
    seen = {}
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: seen.update(a=a, k=k))
    sid = _start(source_language="auto", auto_languages=["ko", "ja"])
    assert _terminal(sid)
    assert seen["k"]["auto_languages"] == ["ja", "ko"] and seen["a"][4] == "auto"
    assert live_service.get_session(sid)["source_language"] == "auto"


def test_numbers_clamped(live, monkeypatch):
    seen = {}
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: seen.update(a=a, k=k))
    sid = _start(segment_seconds=999, overlap_seconds=50, max_minutes=100000)
    assert _terminal(sid)
    assert seen["a"][3] == 60
    assert seen["k"]["overlap_seconds"] == 8
    assert seen["k"]["max_seconds"] == live_service.MAX_MINUTES_RANGE[1] * 60


# --- sessions, temp dirs, use_gpu -------------------------------------------

def test_each_start_gets_own_session_and_dir(live, monkeypatch):
    seen = []
    monkeypatch.setattr(live_translate, "run_live_job",
                        lambda *a, **k: seen.append((a[0], a[2], os.path.isdir(a[2]))))
    a = _start()
    assert _terminal(a)   # one session at a time: the second starts after the first ends
    b = _start()
    assert a != b and a.startswith("live_") and b.startswith("live_")
    assert _terminal(b)
    assert {s[0] for s in seen} == {a, b}
    assert seen[0][1] != seen[1][1] and all(s[2] for s in seen)
    assert all(not os.path.exists(s[1]) for s in seen)  # removed on finish


def test_two_streams_run_together_and_a_third_is_a_conflict(live):
    from lib.errors import ConflictError
    a = _start()
    assert _wait(lambda: "out_dir" in live)
    b = _start(url="https://www.youtube.com/watch?v=other")
    with pytest.raises(ConflictError):
        _start(url="https://www.youtube.com/watch?v=third")
    assert set(live_service._sessions) == {a, b}


def test_a_second_gpu_session_is_refused_when_one_gpu_job_runs_at_a_time(live, monkeypatch):
    from jobs import job_settings
    from lib.errors import ConflictError
    monkeypatch.setattr(job_settings, "get_gpu_max_parallel", lambda: 1)
    _start(use_gpu=True)
    assert _wait(lambda: "out_dir" in live)
    with pytest.raises(ConflictError, match="GPU jobs at once"):
        _start(url="https://www.youtube.com/watch?v=other", use_gpu=True)
    monkeypatch.setattr(job_settings, "get_gpu_max_parallel", lambda: 2)
    assert _start(url="https://www.youtube.com/watch?v=other", use_gpu=True)


def test_same_stream_start_joins_the_running_session(live):
    a = _start(url="https://www.youtube.com/watch?v=abcdefghijk")
    assert _wait(lambda: "out_dir" in live)
    again = live_service.start_session("https://youtu.be/abcdefghijk", engine="fake")
    assert again == {"session_id": a, "joined": True, "gpu": False}
    assert list(live_service._sessions) == [a]


def test_joining_a_gpu_session_says_it_runs_on_the_gpu_whatever_the_form_asked(live):
    a = _start(url="https://www.youtube.com/watch?v=abcdefghijk", use_gpu=True)
    assert _wait(lambda: "out_dir" in live)
    again = live_service.start_session("https://youtu.be/abcdefghijk", engine="fake", use_gpu=False)
    assert again == {"session_id": a, "joined": True, "gpu": True}


def test_viewer_sees_the_session_and_stop_only_leaves(live):
    owner, viewer, other = {"user_id": 1}, {"user_id": 2}, {"user_id": 3}
    live_service._sessions.clear()
    a = live_service.start_session("https://www.youtube.com/watch?v=abcdefghijk", engine="fake",
                                   principal=owner)["session_id"]
    assert _wait(lambda: "out_dir" in live)
    live_service._sessions[a]["owner_user_id"] = 1
    with pytest.raises(NotFoundError):
        live_service.get_session(a, principal=viewer)
    assert live_service.start_session("https://www.youtube.com/watch?v=abcdefghijk", engine="fake",
                                      principal=viewer)["joined"]
    assert live_service.get_session(a, principal=viewer)["session_id"] == a
    with pytest.raises(NotFoundError):
        live_service.get_session(a, principal=other)
    assert live_service.stop_session(a, principal=viewer)["stopping"] is False
    assert background_jobs.is_running(a)
    with pytest.raises(NotFoundError):
        live_service.get_session(a, principal=viewer)
    assert live_service.get_session(a, principal=owner)["session_id"] == a


def test_session_on_saved_cookies_is_not_joined_by_another_account(live, monkeypatch):
    monkeypatch.setattr(live_service.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": "firefox", "cookies_file": None})
    a = _start(url="https://www.youtube.com/watch?v=abcdefghijk", use_saved_cookies=True)
    assert _wait(lambda: "out_dir" in live)
    live_service._sessions[a]["owner_user_id"] = 1
    other = live_service.start_session("https://www.youtube.com/watch?v=abcdefghijk", engine="fake",
                                       principal={"user_id": 2})
    assert other["session_id"] != a and "joined" not in other


def test_capture_runs_through_a_guarded_proxy_closed_when_the_session_ends(live):
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    port = int(live["proxy"].rsplit(":", 1)[1])
    # A per-session secret in the userinfo, the proxy's only credential.
    assert re.fullmatch(rf"http://baihe:[A-Za-z0-9_-]{{20,}}@127\.0\.0\.1:{port}", live["proxy"])
    # socket.socket, not create_connection: the fixture fakes getaddrinfo.
    with socket.socket() as s:
        s.connect(("127.0.0.1", port))  # serving
    live_service.stop_session(sid)
    assert _terminal(sid)
    with pytest.raises(OSError), socket.socket() as s:
        s.connect(("127.0.0.1", port))


def test_refused_third_start_builds_no_engine(live, monkeypatch):
    from lib.errors import ConflictError
    _start()
    assert _wait(lambda: "out_dir" in live)
    _start(url="https://www.youtube.com/watch?v=other")
    built = []
    monkeypatch.setattr(live_service, "_build_engine", lambda *a: built.append(a))
    with pytest.raises(ConflictError):
        _start(url="https://www.youtube.com/watch?v=third")
    assert built == []


def test_dir_removed_on_error_and_message_clean(live, monkeypatch):
    dirs = []

    def boom(job_id, url, out_dir, *a, **k):
        dirs.append(out_dir)
        raise RuntimeError(f"ffmpeg failed reading {out_dir}/chunk_00001.wav key sk-ant-abcdefghijklmnopqrstu")

    monkeypatch.setattr(live_translate, "run_live_job", boom)
    sid = _start()
    assert _terminal(sid)
    s = live_service.get_session(sid)
    assert s["status"] == "error"
    assert not os.path.exists(dirs[0])
    blob = repr(s)
    assert dirs[0] not in blob and "sk-ant" not in blob and "Traceback" not in blob
    assert "/tmp" not in blob and "chunk_00001" not in blob


def test_clean_message_keeps_words_containing_the_os_username(monkeypatch):
    import getpass
    monkeypatch.setattr(getpass, "getuser", lambda: "li")
    shown = live_service.clean_message(
        "Likely a timeout: https://cdn.example/live.m3u8?token=abc failed, "
        "key sk-ant-abcdefghijklmnopqrstu, file /home/li/chunks/chunk_00001.wav")
    assert shown.startswith("Likely a timeout: [URL] failed")
    assert "[USER]" not in shown
    assert "cdn.example" not in shown and "token" not in shown
    assert "sk-ant" not in shown and "/home" not in shown and "chunk_00001" not in shown


def test_dir_removed_when_stop_finishes_a_running_session(live):
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    out_dir = live["out_dir"]
    assert os.path.isdir(out_dir)
    assert live_service.stop_session(sid)["finishing"] is True
    assert _terminal(sid)
    assert live_service.get_session(sid)["status"] == "done"
    assert not os.path.exists(out_dir)


def test_dir_removed_on_stop_now_while_running(live):
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    out_dir = live["out_dir"]
    live_service.stop_session(sid)
    assert live_service.stop_session(sid)["finishing"] is False   # Stop now
    assert _terminal(sid)
    assert live_service.get_session(sid)["status"] == "cancelled"
    assert not os.path.exists(out_dir)


def test_status_names_the_stage_and_what_a_stop_does(live, monkeypatch):
    release = threading.Event()
    inside = threading.Event()

    def blocked_chunk(path, idx, seg, lang, size, engine, on_stage=None, **k):
        on_stage("transcribing")
        inside.set()
        release.wait(10)
        return []

    monkeypatch.setattr(live_translate, "process_chunk", blocked_chunk)
    sid = _start(overlap_seconds=0)
    assert _wait(lambda: "out_dir" in live)
    for i in range(2):
        open(os.path.join(live["out_dir"], f"chunk_{i:05d}.wav"), "wb").close()
    assert inside.wait(8)
    assert "Chunk 0: transcribing 0 s of audio with Whisper small" in \
        live_service.get_session(sid)["message"]

    # The first Stop lets chunk 0 finish and says how to stop at once.
    assert live_service.stop_session(sid)["finishing"] is True
    status = live_service.get_session(sid)
    assert "Chunk 0: transcribing" in status["message"]
    assert any("Press Stop now" in n for n in status["notes"]), status["notes"]
    live_service.stop_session(sid)
    message = live_service.get_session(sid)["message"]
    assert "stopping Whisper on chunk 0" in message
    assert "cannot be interrupted" not in message
    assert "finishes the current step first" not in message
    release.set()
    assert _terminal(sid)


def test_dir_removed_on_cancel_while_queued(live, monkeypatch):
    monkeypatch.setattr(job_launch, "get_gpu_limit_enabled", lambda: True)
    monkeypatch.setattr(job_launch, "_gpu_slot_available_locked", lambda *a: False)
    monkeypatch.setattr(job_runner, "_gpu_slot_available_locked", lambda *a: False)
    sid = _start(use_gpu=True)
    out_dir = live_service._sessions[sid]["dir"]
    assert background_jobs.get_status(sid)["status"] == "queued"
    live_service.stop_session(sid)
    assert not os.path.exists(out_dir)
    assert live_service.get_session(sid)["status"] == "cancelled"


def test_use_gpu_reaches_pipeline(live, monkeypatch, tmp_path):
    seen = []

    def fake_process(path, idx, seg, lang, size, engine, use_gpu=False, **k):
        seen.append(use_gpu)
        return []

    monkeypatch.setattr(live_translate, "process_chunk", fake_process)
    sid = _start(use_gpu=True, overlap_seconds=0)
    assert _wait(lambda: "out_dir" in live)
    for i in range(2):
        open(os.path.join(live["out_dir"], f"chunk_{i:05d}.wav"), "wb").close()
    assert _wait(lambda: seen, timeout=8)
    assert seen[0] is True
    live_service.stop_session(sid)


def test_job_is_gpu_touching_only_when_gpu_is_on(live):
    sid = _start(use_gpu=True)
    assert background_jobs.get_status(sid)["gpu_touching"] is True
    live_service.stop_session(sid)
    assert _terminal(sid)
    sid = _start()
    assert background_jobs.get_status(sid)["gpu_touching"] is False


# --- live_translate fixes ---------------------------------------------------

def test_stale_chunks_never_processed(live, monkeypatch, tmp_path):
    for i in range(3):
        (tmp_path / f"chunk_{i:05d}.wav").write_bytes(b"old")
    (tmp_path / "padded_00001.wav").write_bytes(b"old")
    seen = []
    monkeypatch.setattr(live_translate, "process_chunk",
                        lambda path, idx, *a, **k: seen.append(idx) or [])
    # The real capture starter (it does the clearing), with ffmpeg and the
    # stream fetcher mocked.
    monkeypatch.setattr(live_translate.subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr(live_translate.live_fetch.StreamPump, "start", lambda self: self)
    monkeypatch.setattr(live_translate, "start_segment_capture", _REAL_CAPTURE)
    job_launch.start_job("live_stale", live_translate.run_live_job, "live_stale", "u",
                              str(tmp_path), 10, "zh", "tiny", object(), poll_interval=0.01,
                              overlap_seconds=0, max_seconds=0.2)
    assert _wait(lambda: background_jobs.get_status("live_stale")["status"] != "running")
    assert seen == []
    assert not list(tmp_path.glob("*.wav"))


def test_a_blank_time_limit_runs_until_the_stream_ends(live, monkeypatch):
    seen = {}
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: seen.update(k=k))
    assert _terminal(_start(max_minutes=None))
    assert seen["k"]["max_seconds"] is None


def test_max_minutes_stops_job(live, monkeypatch):
    monkeypatch.setattr(live_service, "_num",
                        lambda name, v, lo, hi, cast=float: 0.001 if name == "max_minutes"
                        else max(lo, min(hi, cast(v))))
    sid = _start()
    assert _terminal(sid)
    s = live_service.get_session(sid)
    assert s["status"] == "done"
    assert live["procs"][0].stopped


def _short_limit(monkeypatch, minutes):
    monkeypatch.setattr(live_service, "_num",
                        lambda name, v, lo, hi, cast=float: minutes if name == "max_minutes"
                        else max(lo, min(hi, cast(v))))


def test_more_time_keeps_a_session_running_past_its_first_limit(live, monkeypatch):
    _short_limit(monkeypatch, 0.02)   # 1.2 s
    sid = _start()
    assert _wait(lambda: live_service.get_session(sid)["time_left_seconds"] is not None)
    s = live_service.get_session(sid)
    assert s["can_extend"] is True and s["time_left_seconds"] <= 2
    out = live_service.extend_session(sid)
    assert 3590 <= out["time_left_seconds"] <= 3602
    time.sleep(2)
    s = live_service.get_session(sid)
    assert s["status"] == "running" and len(live["procs"]) == 1   # nothing restarted
    assert s["time_left_seconds"] > 3500
    assert any(n.startswith("Time limit moved: stops in about 60 min") for n in s["notes"])


def test_more_time_never_puts_the_stop_past_the_longest_limit(live, monkeypatch):
    sid = _start(max_minutes=200)
    assert _wait(lambda: live_service.get_session(sid)["time_left_seconds"] is not None)
    assert live_service.extend_session(sid)["time_left_seconds"] <= live_service.MAX_MINUTES_RANGE[1] * 60
    assert live_service.extend_session(sid)["time_left_seconds"] >= live_service.MAX_MINUTES_RANGE[1] * 60 - 2


def test_more_time_is_refused_once_the_session_is_finishing(live, monkeypatch):
    # The tail is held so the session is still finishing, not already ended, when asked.
    tail, release = threading.Event(), threading.Event()

    def slow_tail(out_dir, last):
        tail.set()
        release.wait(5)
        return []

    monkeypatch.setattr(live_translate, "list_remaining_chunks", slow_tail)
    sid = _start(max_minutes=60)
    try:
        assert _wait(lambda: "out_dir" in live and live_service.get_session(sid)["time_left_seconds"] is not None)
        assert live_service.stop_session(sid)["finishing"] is True
        assert tail.wait(5)
        assert live_service.get_session(sid)["can_extend"] is False
        with pytest.raises(ConflictError, match="already finishing"):
            live_service.extend_session(sid)
    finally:
        release.set()
    assert _terminal(sid)


def test_more_time_is_refused_once_the_time_is_up_and_the_tail_is_captioned(live, monkeypatch):
    _short_limit(monkeypatch, 0.02)   # 1.2 s
    tail, release = threading.Event(), threading.Event()

    def slow_tail(out_dir, last):
        tail.set()
        release.wait(5)
        return []

    monkeypatch.setattr(live_translate, "list_remaining_chunks", slow_tail)
    sid = _start()
    try:
        assert tail.wait(5)
        s = live_service.get_session(sid)
        assert s["status"] == "running" and s["can_extend"] is False
        with pytest.raises(ConflictError, match="already finishing"):
            live_service.extend_session(sid)
    finally:
        release.set()
    assert _terminal(sid)
    assert not live_translate.is_finishing(sid)


def test_only_the_starter_may_give_more_time(live):
    sid = _start(max_minutes=60)
    assert _wait(lambda: live_service.get_session(sid)["time_left_seconds"] is not None)
    live_service._sessions[sid]["owner_user_id"] = 1
    starter = {"user_id": 1, "permissions": ["media.import_url"]}
    for other in ({"user_id": None, "is_admin": True, "is_local_owner": True},
                  {"user_id": 3, "is_admin": True, "admin_override": True}):
        assert live_service.get_session(sid, principal=other)["can_extend"] is False
        with pytest.raises(ForbiddenError):
            live_service.extend_session(sid, principal=other)
    with pytest.raises(NotFoundError):
        live_service.extend_session(sid, principal={"user_id": 4})
    assert live_service.get_session(sid, principal=starter)["can_extend"] is True
    assert live_service.extend_session(sid, principal=starter)["time_left_seconds"] > 3600


def test_a_session_the_pc_started_is_extended_only_at_the_pc(live):
    sid = _start(max_minutes=60)
    assert _wait(lambda: live_service.get_session(sid)["time_left_seconds"] is not None)
    assert live_service._sessions[sid]["owner_user_id"] is None
    remote_admin = {"user_id": 3, "is_admin": True, "admin_override": False}
    assert live_service.get_session(sid, principal=remote_admin)["can_extend"] is False
    with pytest.raises(ForbiddenError):
        live_service.extend_session(sid, principal=remote_admin)
    pc_admin = {"user_id": 3, "is_admin": True, "admin_override": True}
    assert live_service.get_session(sid, principal=pc_admin)["can_extend"] is True
    assert live_service.extend_session(sid, principal=pc_admin)["time_left_seconds"] > 3600


def test_more_time_is_refused_without_a_limit_or_for_a_viewer(live):
    sid = _start(max_minutes=None)
    assert _wait(lambda: background_jobs.is_running(sid))
    assert live_service.get_session(sid)["time_left_seconds"] is None
    with pytest.raises(ConflictError):
        live_service.extend_session(sid)
    live_service._sessions[sid]["owner_user_id"] = 1
    live_service._sessions[sid]["viewers"].add(2)
    assert live_service.get_session(sid, principal={"user_id": 2})["can_extend"] is False
    with pytest.raises(ForbiddenError):
        live_service.extend_session(sid, principal={"user_id": 2})


def test_a_finished_session_has_no_time_left_or_limit_to_move(live, monkeypatch):
    _short_limit(monkeypatch, 0.001)
    sid = _start()
    assert _terminal(sid)
    assert live_service.get_session(sid)["time_left_seconds"] is None
    assert live_translate.time_left(sid) is None
    with pytest.raises(ConflictError):
        live_service.extend_session(sid)


def test_time_limit_reason_outlives_the_final_status(live, monkeypatch):
    # The job's last message is replaced by "Stopped." and the page says only
    # "Finished", so why it ended has to survive as a note.
    monkeypatch.setattr(live_service, "_num",
                        lambda name, v, lo, hi, cast=float: 0.001 if name == "max_minutes"
                        else max(lo, min(hi, cast(v))))
    sid = _start()
    assert _terminal(sid)
    assert "Stopped: time limit reached." in live_service.get_session(sid)["notes"]


def test_stream_end_reason_outlives_the_final_status(live):
    sid = _start()
    assert _wait(lambda: live["procs"])
    live["procs"][0].stopped = True     # ffmpeg exits cleanly: the stream ended
    assert _terminal(sid)
    s = live_service.get_session(sid)
    assert s["status"] == "done"
    assert "Capture stopped (stream likely ended)." in s["notes"]


def test_stop_now_bumps_generation_before_cancel(live, monkeypatch):
    sid = _start()
    # run_live_job bumps first thing in its worker thread; let that land so
    # only stop_session's bump is recorded.
    assert _wait(lambda: sid in live_pipeline._controls)
    order = []
    real_bump = live_translate.bump_generation
    monkeypatch.setattr(live_translate, "bump_generation",
                        lambda j: order.append("bump") or real_bump(j))
    real_cancel = background_jobs.request_cancel
    monkeypatch.setattr(background_jobs, "request_cancel",
                        lambda j: order.append("cancel") or real_cancel(j))
    monkeypatch.setattr(background_jobs, "cancel_queued",
                        lambda j: order.append("cancel_queued") or False)
    live_service.stop_session(sid)
    assert order == []   # the first Stop only asks the loop to finish
    live_service.stop_session(sid)
    assert order == ["bump", "cancel_queued", "cancel"]


def test_stop_before_capture_starts_is_stop_now(live, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(live_translate, "resolve_stream_url", lambda url, **k: release.wait(5) and "http://media")
    sid = _start()
    assert _wait(lambda: background_jobs.is_running(sid))
    assert live_service.stop_session(sid)["finishing"] is False
    release.set()
    assert _terminal(sid)
    assert live_service.get_session(sid)["status"] == "cancelled"


def test_whisper_large_v3_turbo_is_offered_and_small_stays_the_default(live, monkeypatch):
    import inspect
    seen = []
    monkeypatch.setattr(live_translate, "run_live_job",
                        lambda job_id, url, out_dir, seg, lang, size, *a, **k: seen.append(size))
    sid = _start(whisper_size="large-v3-turbo")
    assert _terminal(sid)
    assert seen == ["large-v3-turbo"]
    assert {"large-v3-turbo", "large-v3", "medium"} <= set(live_service.WHISPER_SIZES)
    assert inspect.signature(live_service.start_session).parameters["whisper_size"].default == "small"


def test_lag_figures_reach_the_status_as_numbers_only(live, monkeypatch):
    dirs = []

    def fake_run(job_id, url, out_dir, *a, report_stats=None, **k):
        dirs.append(out_dir)
        report_stats({"lag_seconds": 27.5, "processing_seconds": 7.25, "translations_skipped": 3,
                      "translate_queue": 1, "chunks_measured": 4, "reconnect_attempt": 2,
                      "path": out_dir})
    monkeypatch.setattr(live_translate, "run_live_job", fake_run)
    sid = _start(segment_seconds=12)
    assert _terminal(sid)
    s = live_service.get_session(sid)
    assert (s["lag_seconds"], s["processing_seconds"], s["translations_skipped"],
            s["translate_queue"], s["chunks_measured"], s["segment_seconds"],
            s["reconnect_attempt"]) == (27.5, 7.25, 3, 1, 4, 12, 2)
    assert "path" not in s and dirs and dirs[0] not in repr(s)


def test_a_new_session_starts_with_zero_figures(live, monkeypatch):
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: None)
    sid = _start()
    assert _terminal(sid)
    s = live_service.get_session(sid)
    assert (s["lag_seconds"], s["processing_seconds"], s["translations_skipped"],
            s["chunks_measured"], s["reconnect_attempt"]) == (0.0, 0.0, 0, 0, 0)


# --- get / list ----------------------------------------------------------------

def test_cue_slicing(live, monkeypatch):
    cues = [{"start": i, "end": i + 1, "text": f"t{i}", "translated": f"e{i}"} for i in range(5)]
    monkeypatch.setattr(live_translate, "run_live_job",
                        lambda job_id, *a, **k: background_jobs.set_result(job_id, cues))
    sid = _start()
    assert _terminal(sid)
    s = live_service.get_session(sid, after=3)
    assert [c["text"] for c in s["cues"]] == ["t3", "t4"] and s["next_index"] == 5
    assert live_service.get_session(sid)["next_index"] == 5
    assert live_service.get_session(sid, after=9)["cues"] == []
    with pytest.raises(InvalidInputError):
        live_service.get_session(sid, after="x")


def test_cues_carry_id_and_translation_state(live, monkeypatch):
    cues = [{"id": 0, "start": 0, "end": 1, "text": "a", "translated": "A", "translation": "done"},
            {"id": 1, "start": 1, "end": 2, "text": "b", "translated": "", "translation": "pending"},
            {"start": 2, "end": 3, "text": "c", "translated": "[translation failed: x]"}]
    monkeypatch.setattr(live_translate, "run_live_job",
                        lambda job_id, *a, **k: background_jobs.set_result(job_id, cues))
    sid = _start()
    assert _terminal(sid)
    got = live_service.get_session(sid, after=1)["cues"]
    assert [(c["id"], c["translation"]) for c in got] == [(1, "pending"), (2, "failed")]


def test_translation_failure_cue_is_cleaned(live, monkeypatch):
    cues = [{"start": 0, "end": 1, "text": "and/or 你好",
             "translated": "[translation failed: /home/k/.env sk-ant-abcdefghijklmnopqrstu]"}]
    monkeypatch.setattr(live_translate, "run_live_job",
                        lambda job_id, *a, **k: background_jobs.set_result(job_id, cues))
    sid = _start()
    assert _terminal(sid)
    c = live_service.get_session(sid)["cues"][0]
    assert c["text"] == "and/or 你好"
    assert "/home" not in c["translated"] and "sk-ant" not in c["translated"]


def test_unknown_session_404(live):
    with pytest.raises(NotFoundError):
        live_service.get_session("live_nope")
    with pytest.raises(NotFoundError):
        live_service.stop_session("live_nope")
    with pytest.raises(NotFoundError):
        live_service.get_session("diarize_1")  # a non-live job id is not a session


def test_list_sessions(live, monkeypatch):
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: None)
    sid = _start()
    assert _terminal(sid)
    listed = live_service.list_sessions()
    assert [s["session_id"] for s in listed] == [sid]
    assert set(listed[0]) == {"session_id", "status", "engine", "model", "cue_count", "source_language", "stream",
                              "started_by_me"}


def test_started_by_me_marks_only_the_starters_sessions(live, monkeypatch):
    """The header's LIVE pill: an admin who sees another account's session, or a viewer who joined
    it, did not start it."""
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: None)
    sid = _start()
    assert _terminal(sid)
    live_service._sessions[sid]["owner_user_id"] = 1
    live_service._sessions[sid]["viewers"].add(2)
    mine = lambda principal, everyone=False: [  # noqa: E731
        s["started_by_me"] for s in live_service.list_sessions(principal, everyone)]
    assert mine({"user_id": 1}) == [True]
    assert mine({"user_id": 2}) == [False]
    assert mine({"user_id": 3, "is_admin": True, "admin_override": True}, everyone=True) == [False]
    live_service._sessions[sid]["owner_user_id"] = None
    assert mine({"user_id": 3, "is_admin": True, "admin_override": True}) == [True]


def test_url_guard_is_the_one_policy(live, monkeypatch):
    """Both the typed URL and the resolved stream URL go through
    lib.url_guard.resolve_public (the B-25 policy)."""
    from lib import url_guard
    called = []
    monkeypatch.setattr(url_guard, "resolve_public", lambda u: called.append(u) or "93.184.216.34")
    sid = _start()
    assert _wait(lambda: len(called) >= 2)
    assert called[0] == "https://www.youtube.com/watch?v=abc" and called[1] == "http://media"
    live_service.stop_session(sid)


def test_reap_keeps_a_session_that_is_still_starting(live, monkeypatch):
    """L3: between the reservation and start_job there is no job record;
    a concurrent _reap must not remove that session's directory."""
    real_start = job_launch.start_job
    seen = {}

    def start_after_reap(job_id, *a, **k):
        live_service._reap()                       # another request's reap, mid-start
        seen["dir"] = live_service._sessions[job_id].get("dir")
        return real_start(job_id, *a, **k)
    monkeypatch.setattr(job_launch, "start_job", start_after_reap)
    sid = _start()
    assert seen["dir"] and _wait(lambda: "out_dir" in live)
    assert "starting" not in live_service._sessions[sid]


def test_reap_removes_the_dir_of_a_session_cancelled_while_queued(live, monkeypatch):
    """A queued job cancelled elsewhere (jobs page, shutdown) keeps its
    'cancelled' record, so only its status says the folder is orphaned."""
    monkeypatch.setattr(job_launch, "get_gpu_limit_enabled", lambda: True)
    monkeypatch.setattr(job_launch, "_gpu_slot_available_locked", lambda *a: False)
    monkeypatch.setattr(job_runner, "_gpu_slot_available_locked", lambda *a: False)
    sid = _start(use_gpu=True)
    out_dir = live_service._sessions[sid]["dir"]
    assert background_jobs.cancel_queued(sid)
    assert background_jobs.get_status(sid)["status"] == "cancelled"
    live_service._reap()
    assert not os.path.exists(out_dir)


def test_reap_keeps_the_dir_of_a_queued_session(live, monkeypatch):
    monkeypatch.setattr(job_launch, "get_gpu_limit_enabled", lambda: True)
    monkeypatch.setattr(job_launch, "_gpu_slot_available_locked", lambda *a: False)
    monkeypatch.setattr(job_runner, "_gpu_slot_available_locked", lambda *a: False)
    sid = _start(use_gpu=True)
    live_service._reap()
    assert os.path.isdir(live_service._sessions[sid]["dir"])


def test_reap_keeps_the_dir_of_a_running_session(live):
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    assert background_jobs.get_status(sid)["status"] == "running"
    live_service._reap()
    assert os.path.isdir(live_service._sessions[sid]["dir"])


def test_reap_tolerates_a_finished_session_that_removed_its_own_dir(live):
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    live_service.stop_session(sid)
    assert _terminal(sid)
    assert not live_service._sessions[sid].get("dir")
    live_service._reap()
    assert not live_service._sessions[sid].get("dir")


def test_work_dir_lives_in_library_tmp_owned_by_the_session(live):
    import storage
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    out_dir = live["out_dir"]
    assert os.path.dirname(out_dir) == storage.temp_root()
    assert os.path.basename(out_dir).startswith(sid + "~")
    live_service.stop_session(sid)
    assert _terminal(sid)
    assert not os.path.exists(out_dir)


def test_running_session_dir_survives_the_sweep(live):
    import storage
    sid = _start()
    assert _wait(lambda: "out_dir" in live)
    out_dir = live["out_dir"]
    os.utime(out_dir, (0, 0))
    assert storage.sweep_library_temp(max_age=0)["removed"] == 0
    assert os.path.isdir(out_dir)
    live_service.stop_session(sid)
    assert _terminal(sid)


def _capture_engine(live, monkeypatch):
    seen = {}

    def fake_run(job_id, url, out_dir, seg, lang, size, engine, **k):
        seen["engine"] = engine

    monkeypatch.setattr(live_translate, "run_live_job", fake_run)
    return seen


def test_chosen_model_reaches_the_engine_and_shows_in_status(live, monkeypatch):
    seen = _capture_engine(live, monkeypatch)
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: "sk-test")
    sid = _start(engine="claude", model=next(iter(translate_service.ENGINE_MODEL_DICTS["claude"])))
    assert _terminal(sid)
    model = next(iter(translate_service.ENGINE_MODEL_DICTS["claude"]))
    assert seen["engine"].model == model
    assert live_service.get_session(sid)["model"] == model
    assert live_service.list_sessions()[0]["model"] == model
    assert model in background_jobs.get_status(sid)["description"]


def test_model_not_offered_for_the_engine_is_refused(live, monkeypatch):
    seen = _capture_engine(live, monkeypatch)
    with pytest.raises(InvalidInputError):
        _start(engine="claude", model="gemma4:31b-cloud")
    with pytest.raises(InvalidInputError):
        _start(engine="ollama", model="not-a-real-model:1b")
    assert seen == {} and live_service._sessions == {}




def test_ollama_model_must_be_pulled_at_start(live, monkeypatch):
    from engine_backends import local as engine_local
    seen = _capture_engine(live, monkeypatch)
    monkeypatch.setattr(engine_local, "check_ollama_model_installed",
                        lambda base, model: (_ for _ in ()).throw(engine_local.OllamaUnavailableError(
                            "ollama_model_missing", f'Ollama doesn\'t have the model {model}. Run "ollama pull {model}" first.')))
    with pytest.raises(DependencyUnavailableError) as exc:
        _start(engine="ollama", model="gemma4:31b-cloud")
    assert 'ollama pull gemma4:31b-cloud' in str(exc.value)
    assert seen == {} and live_service._sessions == {}


def test_ollama_default_model_is_hosted_gemma_31b_whatever_the_card(live, monkeypatch):
    import memory_headroom
    from engine_backends import local as engine_local
    monkeypatch.setattr(memory_headroom, "total_mb", lambda memory: 24 * 1024)
    seen = _capture_engine(live, monkeypatch)
    checked = []
    monkeypatch.setattr(engine_local, "check_ollama_model_installed",
                        lambda base, model: checked.append(model))
    sid = _start(engine="ollama")
    assert _terminal(sid)
    assert checked == ["gemma4:31b-cloud"]
    assert seen["engine"].model == "gemma4:31b-cloud"
    assert live_service.form_options()["default_model"] == "gemma4:31b-cloud"


def test_a_model_picked_in_settings_beats_the_graphics_memory_default(live, monkeypatch):
    import memory_headroom
    from engine_backends import engine_registry, local as engine_local
    monkeypatch.setattr(memory_headroom, "total_mb", lambda memory: 8 * 1024)
    monkeypatch.setattr(engine_registry, "model_override_for_default",
                        lambda name: "gemma4:31b-cloud" if name == "ollama" else None)
    seen = _capture_engine(live, monkeypatch)
    monkeypatch.setattr(engine_local, "check_ollama_model_installed", lambda base, model: None)
    sid = _start(engine="ollama")
    assert _terminal(sid)
    assert seen["engine"].model == "gemma4:31b-cloud"
    assert live_service.form_options()["default_model"] == "gemma4:31b-cloud"




def test_session_folder_is_held_until_the_job_is_registered(live, monkeypatch):
    import storage
    real_start = job_launch.start_job
    swept = {}

    def start_after_a_clean_now(*a, **kw):
        swept["removed"] = storage.sweep_library_temp(max_age=0)["removed"]
        return real_start(*a, **kw)

    monkeypatch.setattr(job_launch, "start_job", start_after_a_clean_now)
    sid = _start()
    assert swept["removed"] == 0
    assert os.path.isdir(live_service._sessions[sid]["dir"])


def test_the_live_form_offers_what_the_service_accepts():
    """frontend/src/api/live.ts keeps its own copy of these so the form renders
    before any request; this keeps the copies from drifting."""
    import inspect
    import re as _re
    import core
    from live import live_player
    import whisper_models
    src = open(os.path.join(os.path.dirname(__file__), "..", "frontend", "src", "api", "live.ts"),
               encoding="utf-8").read()

    def const(name):
        return _re.search(rf"export const {name}\b[^=]*=\s*([^\n]+)", src).group(1)

    def pair(name):
        return tuple(int(n) for n in _re.findall(r"\d+", const(name)))

    assert pair("SEGMENT_RANGE") == live_service.SEGMENT_RANGE
    assert pair("OVERLAP_RANGE") == live_service.OVERLAP_RANGE
    assert pair("MAX_MINUTES_RANGE") == live_service.MAX_MINUTES_RANGE
    assert int(const("MAX_URL_LEN")) == live_service.MAX_URL_LEN
    assert pair("PLAYER_HEIGHTS") == live_player.HEIGHTS
    assert tuple(_re.findall(r"'([^']+)'", const("WHISPER_SIZES"))) == whisper_models.LIVE_WHISPER_SIZES
    languages = _re.search(r"LIVE_LANGUAGES = \[(.*?)\]", src, _re.S).group(1)
    assert tuple(_re.findall(r"code: '(\w+)'", languages)) == core.SOURCE_LANGUAGES
    assert _re.findall(r"'([^']*)'", const("LIVE_DEFAULT_ENGINE")) == [live_service.LIVE_DEFAULT_ENGINE]
    assert _re.findall(r"'([^']*)'", const("LIVE_DEFAULT_MODEL")) == ["gemma4:31b-cloud"]
    from services import live_spend_service
    assert tuple(float(n) for n in _re.findall(r"[\d.]+", const("SPEND_LIMIT_RANGE"))) == \
        live_spend_service.SESSION_LIMIT_RANGE
    defaults = _re.search(r"DEFAULT_FORM: LiveForm = \{(.*?)\n\}", src, _re.S).group(1)
    params = inspect.signature(live_service.start_session).parameters
    for key in ("source_language", "whisper_size", "segment_seconds", "overlap_seconds",
                "max_minutes", "player_height", "spend_limit_usd"):
        shown = _re.search(rf"\b{key}: '?([^',\n]+)'?,", defaults).group(1)
        assert (float(shown) if key == "spend_limit_usd" else shown) == (
            params[key].default if key == "spend_limit_usd" else str(params[key].default)), key


@pytest.mark.parametrize("url, ref", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", {"kind": "youtube", "id": "dQw4w9WgXcQ"}),
    ("https://youtu.be/dQw4w9WgXcQ?t=5", {"kind": "youtube", "id": "dQw4w9WgXcQ"}),
    ("https://www.twitch.tv/some_streamer", {"kind": "twitch-channel", "id": "some_streamer"}),
    ("https://www.twitch.tv/videos/123456789", {"kind": "twitch-video", "id": "123456789"}),
    ("https://www.twitch.tv/some_streamer/clip/abc", None),
    ("https://www.bilibili.com/video/BV1xx", None),
    ("not a url", None),
])
def test_stream_ref_names_only_the_video(url, ref):
    assert live_service.stream_ref(url) == ref


def test_another_device_gets_the_video_id_but_never_the_link(live):
    sid = _start(url="https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLsecret")
    s = live_service.get_session(sid)
    assert s["stream"] == {"kind": "youtube", "id": "dQw4w9WgXcQ"}
    assert "PLsecret" not in repr(s) and "youtube.com" not in repr(s)


def test_drop_name_list_echo_removes_only_a_bare_run_of_primed_names():
    names = "阿洛、希妮·亞里絲、瓦西瓦瓦。"
    segs = [{"text": "阿洛、希妮·亞里絲、瓦西瓦瓦"}, {"text": "阿洛，你好"}, {"text": "阿洛 瓦西瓦瓦"}]
    kept = live_translate.drop_name_list_echo(segs, names)
    assert [s["text"] for s in kept] == ["阿洛，你好", "阿洛 瓦西瓦瓦"]
    assert live_translate.drop_name_list_echo(segs, "") is segs


def test_the_session_glossary_primes_whisper_with_its_names_in_front_of_the_chunk_tail(live, monkeypatch):
    seen = {}
    monkeypatch.setattr(live_translate, "run_live_job", lambda *a, **k: seen.update(k=k))
    hints = live_service._hint_function(None, None, "zh", glossary_title={"id": 1})
    assert hints.names == ""
    monkeypatch.setattr(live_service.db, "list_run_glossary_terms",
                        lambda title: [{"term_original": "阿洛", "term_translation": "RLuo", "aliases": "阿羅"}])
    hints = live_service._hint_function(None, None, "zh", glossary_title={"id": 1})
    assert hints.names == "阿洛、阿羅。"
    assert hints(["阿洛来了"]) == [("阿洛", "RLuo", "")]
    assert hints(["阿羅来了"]) == [("阿洛", "RLuo", "")]
    # Live keeps exact matching: the other script's spelling is not looked for.
    assert hints(["阿罗来了"]) == []


def test_admin_viewer_stop_only_leaves_and_glossary_session_is_not_shared(live):
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    owner, admin = {"user_id": 1}, {"user_id": 2, "is_admin": True}
    a = live_service.start_session(url, engine="fake", principal=owner)["session_id"]
    assert _wait(lambda: "out_dir" in live)
    live_service._sessions[a]["owner_user_id"] = 1
    live_service.start_session(url, engine="fake", principal=admin)
    assert live_service.stop_session(a, principal=admin)["stopping"] is False
    assert background_jobs.is_running(a)
    live_service._sessions[a]["private"] = True
    other = live_service.start_session(url, engine="fake", principal={"user_id": 3})
    assert other["session_id"] != a and "joined" not in other


def test_a_start_at_the_pc_is_joinable_unless_saved_cookies_are_really_set(live, monkeypatch):
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    owner, member = {"user_id": 1}, {"user_id": 3}
    monkeypatch.setattr(live_service.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": None, "cookies_file": None})
    a = live_service.start_session(url, engine="fake", principal=owner, use_saved_cookies=True)["session_id"]
    assert _wait(lambda: "out_dir" in live)
    assert live_service._sessions[a]["private"] is False
    joined = live_service.start_session(url, engine="fake", principal=member)
    assert joined == {"session_id": a, "joined": True, "gpu": False}
    monkeypatch.setattr(live_service.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": "firefox", "cookies_file": None})
    assert live_service._reads_saved_cookies(True) and not live_service._reads_saved_cookies(False)


def test_a_pc_started_session_on_the_saved_cookie_login_is_hidden_from_members(live, monkeypatch):
    url = "https://www.twitch.tv/example_channel"
    member, admin = {"user_id": 3}, {"user_id": 1, "is_admin": True}
    monkeypatch.setattr(live_service.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": "firefox", "cookies_file": None})
    sid = live_service.start_session(url, engine="fake", principal=None, use_saved_cookies=True)["session_id"]
    assert _wait(lambda: "out_dir" in live)
    assert live_service._sessions[sid]["private"] is True
    ids = lambda **kw: {s["session_id"] for s in live_service.list_sessions(**kw)}
    assert ids(principal=member, everyone=True) == set()
    assert ids(principal=admin) == {sid}
    other = live_service.start_session(url, engine="fake", principal=member)
    assert other["session_id"] != sid and "joined" not in other


def test_list_shows_only_your_own_sessions_unless_an_admin_asks_for_everyone(live):
    member, admin, other = {"user_id": 4}, {"user_id": 1, "is_admin": True}, {"user_id": 5}
    sid = live_service.start_session("https://www.youtube.com/watch?v=abcdefghijk", engine="fake",
                                     principal=member)["session_id"]
    assert _wait(lambda: "out_dir" in live)
    live_service._sessions[sid]["owner_user_id"] = 4
    ids = lambda **kw: {s["session_id"] for s in live_service.list_sessions(**kw)}
    assert ids(principal=member) == {sid}
    assert ids(principal=admin) == set()
    assert ids(principal=admin, everyone=True) == {sid}
    assert ids(principal=other, everyone=True) == set()
    assert live_service.is_listed(sid, member) and not live_service.is_listed(sid, admin)
    # By id an admin still opens it, as before.
    assert live_service.get_session(sid, principal=admin)["session_id"] == sid


def test_twitch_gets_a_delayed_player_when_asked(live, monkeypatch):
    # The player's stream fetch would otherwise connect to the faked address.
    monkeypatch.setattr(live_translate.live_fetch.StreamPump, "start", lambda self: self)
    sid = _start(url="https://www.twitch.tv/some_streamer", delayed_player=True)
    assert live_service.get_session(sid)["delayed_player"] is True


def test_a_keyed_note_with_no_text_is_taken_down(live):
    sid = _start()
    live_service.add_note(sid, "first", key="k")
    live_service.add_note(sid, "other")
    live_service.add_note(sid, None, key="k")
    assert live_service.get_session(sid)["notes"] == ["other"]
    live_service.add_note(sid, None, key="never-set")   # nothing to take down, no error


def test_a_channels_own_words_lead_and_replace_a_glossary_entry_for_the_same_text(live, monkeypatch):
    monkeypatch.setattr(live_service.db, "list_run_glossary_terms", lambda title: [
        {"term_original": "云朵", "term_translation": "Yundo"},
        {"term_original": "阿洛", "term_translation": "RLuo"}])
    own = [{"original": "云朵", "translation": "Yunduo"}]
    hints = live_service._hint_function(None, None, "zh", glossary_title={"id": 1}, own_terms=own)
    assert hints(["云朵和阿洛"]) == [("云朵", "Yunduo", ""), ("阿洛", "RLuo", "")]
    # Without any glossary the list alone still hints, and primes Whisper.
    alone = live_service._hint_function(None, None, "zh", own_terms=own)
    assert alone(["云朵"]) == [("云朵", "Yunduo", "")] and alone.names == "云朵。"
