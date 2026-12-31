"""services/ytdlp_child.py with a real child process. The child imports a fake
`yt_dlp` module from a temp folder put first on PYTHONPATH, so nothing is
downloaded and the real yt-dlp is never loaded."""
import json
import os
import sys
import time
import types

import pytest

import background_jobs
from jobs import job_launch
from services import url_media_service as svc
from services import ytdlp_child

FAKE_YT_DLP = '''
import os, sys, time

class YoutubeDL:
    def __init__(self, opts):
        self.opts = opts
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def prepare_filename(self, info):
        return self.opts["outtmpl"].replace("%(ext)s", "m4a")
    def extract_info(self, url, download=True):
        mode = os.environ["FAKE_YTDLP_MODE"]
        if mode == "silent":
            # What ffmpeg fetching a section looks like: no progress, no output.
            time.sleep(120)
        for hook in self.opts["progress_hooks"]:
            hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100})
        if mode == "hang":
            # A grandchild proves the whole tree is killed, not just the child.
            import subprocess
            grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            with open(os.environ["FAKE_YTDLP_PIDFILE"], "w") as f:
                f.write(str(os.getpid()) + " " + str(grand.pid))
            time.sleep(120)
        if mode in ("forge", "forge_nonce"):
            out_dir = os.path.dirname(self.opts["outtmpl"])
            spec = os.path.join(out_dir, "ytdlp_spec.json")
            part = os.path.join(out_dir, "downloaded_audio.m4a.part")
            open(part, "wb").write(b"x")
            sys.stderr.write("ERROR: site said\\n@@ytdlp " + '{"path": "%s"}' % spec.replace("\\\\", "/") + "\\n")
            sys.stderr.write('@@ytdlp {"progress": "x"}\\n@@ytdlp-0000 {"path": "%s"}\\n' % part.replace("\\\\", "/"))
            if mode == "forge_nonce":
                import json
                nonce = json.load(open(spec))["nonce"]
                for bad in ({"path": spec}, {"path": part}, {"progress": "x"}):
                    sys.stdout.write("\\n@@ytdlp-%s %s\\n" % (nonce, json.dumps(bad)))
                sys.stdout.flush()
            raise RuntimeError("boom")
        if mode == "error":
            raise RuntimeError("HTTP Error 429: Too Many Requests for " + url)
        if mode == "crash":
            os._exit(3)
        info = {"title": "Clip", "ext": "m4a"}
        path = self.prepare_filename(info)
        path = os.path.splitext(path)[0] + (".flac" if self.opts.get("postprocessors") else ".m4a")
        with open(path, "wb") as f:
            f.write(b"x")
        return info
'''
URL = "https://video.example/watch?v=abc&sig=sk-abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.fixture
def child_env(tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "yt_dlp.py").write_text(FAKE_YT_DLP, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
        [str(fake)] + [p for p in [os.environ.get("PYTHONPATH")] if p]))
    pidfile = tmp_path / "child.pid"
    monkeypatch.setenv("FAKE_YTDLP_PIDFILE", str(pidfile))
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: {})
    work = tmp_path / "work"
    work.mkdir()
    return type("Env", (), {"work": str(work), "pidfile": pidfile, "mode":
                            staticmethod(lambda m: monkeypatch.setenv("FAKE_YTDLP_MODE", m))})


def _alive(pid):
    if os.name == "nt":
        # os.kill(pid, 0) terminates the process on Windows.
        psutil = pytest.importorskip("psutil")
        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _pids(pidfile):
    return [int(p) for p in pidfile.read_text().split()]


def _wait_for(pred, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_progress_title_and_path_events_come_back(child_env):
    child_env.mode("ok")
    items = list(ytdlp_child.run_download(
        child_env.work, {"url": URL, "audio_only": True}, 60, lambda: False))
    events = [i["event"] for i in items if "event" in i]
    assert {"progress": 0.5, "bytes": 50} in events and {"title": "Clip"} in events
    path = next(e["path"] for e in events if "path" in e)
    assert os.path.dirname(path) == child_env.work and os.path.basename(path).startswith("downloaded_audio")
    assert items[-1]["returncode"] == 0 and not items[-1]["timed_out"]


def test_download_returns_path_and_title_and_reports_progress(child_env, isolated_db, monkeypatch):
    child_env.mode("ok")
    seen = []
    monkeypatch.setattr(background_jobs, "update_progress", lambda jid, f, m="": seen.append(f))
    path, title, _link = svc._download("urlmedia_1", URL, child_env.work, True)
    assert os.path.isfile(path) and title == "Clip"
    assert seen == [pytest.approx(0.05 + 0.8 * 0.5)]


def _run_job(job_id, tmp):
    def target():
        svc._download(job_id, URL, tmp, True)
    assert job_launch.start_job(job_id, target, description="test")
    return job_id


def _finish(job_id, timeout=20.0):
    assert _wait_for(lambda: (background_jobs.get_status(job_id) or {}).get("status")
                     not in ("running", "queued"), timeout)
    return background_jobs.get_status(job_id)


def test_cancel_mid_download_kills_the_child_and_ends_the_job_cancelled(child_env, isolated_db):
    child_env.mode("hang")
    job_id = _run_job("urlmedia_cancel", child_env.work)
    try:
        assert _wait_for(child_env.pidfile.exists)
        assert _wait_for(lambda: len(child_env.pidfile.read_text().split()) == 2)
        pid, grand = _pids(child_env.pidfile)
        assert _alive(pid) and _alive(grand)
        started = time.monotonic()
        background_jobs.request_cancel(job_id)
        st = _finish(job_id, 15)
        assert st["status"] == "cancelled"
        assert time.monotonic() - started < 15
        assert _wait_for(lambda: not _alive(pid), 5)
        assert _wait_for(lambda: not _alive(grand), 5)
    finally:
        background_jobs.clear_job(job_id)


def test_the_time_cap_kills_the_child(child_env, isolated_db, monkeypatch):
    child_env.mode("hang")
    monkeypatch.setattr(svc, "MAX_WALL_SECONDS", 3)
    # This child reports bytes once and then hangs: past the limit that is a stall.
    monkeypatch.setattr(svc, "STALL_SECONDS", 1)
    job_id = _run_job("urlmedia_slow", child_env.work)
    try:
        st = _finish(job_id)
        assert st["status"] == "error" and svc._STALLED in st["error"]
        assert _wait_for(lambda: len(child_env.pidfile.read_text().split()) == 2)
        assert all(_wait_for(lambda p=p: not _alive(p), 5) for p in _pids(child_env.pidfile))
    finally:
        background_jobs.clear_job(job_id)


@pytest.mark.parametrize("mode, sentence", [("error", "rate-limiting"), ("crash", None)])
def test_a_failing_child_gives_a_plain_failed_reason(child_env, isolated_db, mode, sentence):
    child_env.mode(mode)
    job_id = _run_job(f"urlmedia_{mode}", child_env.work)
    try:
        st = _finish(job_id)
        assert st["status"] == "error" and st["error"].endswith(svc._FAILED)
        if sentence:
            assert sentence in st["error"]
        for leak in ("video.example", "sk-abc", "429", "Traceback", child_env.work):
            assert leak not in st["error"]
    finally:
        background_jobs.clear_job(job_id)


@pytest.mark.parametrize("mode", ["forge", "forge_nonce"])
def test_forged_event_lines_never_become_a_path(child_env, isolated_db, mode):
    child_env.mode(mode)
    events = [i["event"] for i in ytdlp_child.run_download(
        child_env.work, {"url": URL, "audio_only": True}, 60, lambda: False) if "event" in i]
    assert not any("path" in e for e in events)
    job_id = _run_job(f"urlmedia_{mode}", child_env.work)
    try:
        st = _finish(job_id)
        assert st["status"] == "error" and st["error"].endswith(svc._FAILED) and "boom" not in st["error"]
    finally:
        background_jobs.clear_job(job_id)


def test_the_child_gets_no_proxy_settings_that_could_route_ffmpeg_around_the_guard(tmp_path, monkeypatch):
    for name, value in (("no_proxy", "*"), ("NO_PROXY", "*"), ("HTTPS_PROXY", "http://proxy.example:3128"),
                        ("all_proxy", "socks5://proxy.example:1080"), ("DBUS_SESSION_BUS_ADDRESS", "unix:path=/x")):
        monkeypatch.setenv(name, value)
    seen = {}

    def fake_stream_tree(cmd, timeout, **kw):
        seen.update(kw["env"])
        yield {"returncode": 0, "timed_out": False}
    monkeypatch.setattr(ytdlp_child.proc, "stream_tree", fake_stream_tree)
    list(ytdlp_child.run_download(str(tmp_path), {"url": URL, "proxy": "http://127.0.0.1:9"}, 60, lambda: False))
    assert not {k for k in seen if k.lower() in ("no_proxy", "https_proxy", "http_proxy", "all_proxy")}
    assert seen["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/x"


@pytest.mark.parametrize("kwargs", [{}, {"audio_only": False}, {"audio_only": False, "part": (10, 40)},
                                    {"audio_only": False, "part": (10, 40), "exact_cuts": True}])
def test_every_format_choice_is_limited_to_web_protocols(kwargs, monkeypatch):
    utils = types.ModuleType("yt_dlp.utils")
    setattr(utils, "download_range_func", lambda chapters, ranges: ranges)
    monkeypatch.setitem(sys.modules, "yt_dlp", types.ModuleType("yt_dlp"))
    monkeypatch.setitem(sys.modules, "yt_dlp.utils", utils)
    spec = ytdlp_child.ydl_options("/t", None, None, **kwargs)["format"]
    atoms = [atom for choice in spec.split("/") for atom in choice.split("+")]
    assert atoms and all(atom.endswith(ytdlp_child._WEB_PROTOCOLS) for atom in atoms)


def test_yt_dlp_never_picks_a_format_that_connects_around_the_guard_proxy():
    yt_dlp = pytest.importorskip("yt_dlp")
    formats = [{"format_id": "rtmp", "url": "rtmp://media.example.com/a", "acodec": "aac", "vcodec": "none", "abr": 999},
               {"format_id": "ftp", "url": "ftp://media.example.com/a.m4a", "acodec": "aac", "vcodec": "none", "abr": 900},
               {"format_id": "web", "url": "https://media.example.com/a.m3u8", "acodec": "aac", "vcodec": "none", "abr": 64}]

    def pick(offered):
        ydl = yt_dlp.YoutubeDL({"format": ytdlp_child.ydl_options("/t", None, None)["format"], "quiet": True})
        info = {"id": "x", "title": "t", "extractor": "test", "webpage_url": "https://media.example.com/",
                "formats": [dict(f) for f in offered]}
        return ydl.process_ie_result(info, download=False)["format_id"]

    assert pick(formats) == "web"
    # yt-dlp labels any address ending .m3u8 as HLS, whatever its scheme, and ffmpeg would open it as given.
    assert pick([{"format_id": "rtsp", "url": "rtsp://media.example.com/s.m3u8", "acodec": "aac",
                  "vcodec": "none", "abr": 999}, formats[2]]) == "web"
    with pytest.raises(yt_dlp.utils.ExtractorError, match="Requested format is not available"):
        pick(formats[:2])


def test_captions_keep_only_tracks_with_a_web_address():
    tracks = {"ja": {"url": "https://media.example.com/ja.vtt", "ext": "vtt"},
              "ko": {"url": "tcp://media.example.com:6379/x.m3u8", "ext": "vtt"},
              "en": {"url": "rtmp://media.example.com/en", "ext": "vtt"},
              "zh": {"data": "WEBVTT", "ext": "vtt"}}
    _, info = ytdlp_child.WebCaptionsOnly().run({"requested_subtitles": tracks})
    assert sorted(info["requested_subtitles"]) == ["ja", "zh"]
    _, info = ytdlp_child.WebCaptionsOnly().run({"requested_subtitles": {"ko": tracks["ko"]}})
    assert info["requested_subtitles"] is None


def test_dropped_events_are_counted(child_env):
    child_env.mode("forge_nonce")
    items = list(ytdlp_child.run_download(
        child_env.work, {"url": URL, "audio_only": True}, 60, lambda: False))
    assert items[-1]["dropped"] == 3


def test_the_spec_file_is_removed_when_the_run_is_cancelled(child_env, isolated_db):
    child_env.mode("hang")
    job_id = _run_job("urlmedia_spec_cancel", child_env.work)
    spec = os.path.join(child_env.work, ytdlp_child._SPEC_NAME)
    try:
        assert _wait_for(lambda: child_env.pidfile.exists()
                         and len(child_env.pidfile.read_text().split()) == 2)
        assert os.path.exists(spec)
        background_jobs.request_cancel(job_id)
        assert _finish(job_id, 15)["status"] == "cancelled"
        assert not os.path.exists(spec)
    finally:
        background_jobs.clear_job(job_id)


def test_a_second_path_event_is_ignored_and_logged_once(child_env, monkeypatch):
    first, second = "/work/downloaded_a.m4a", "/work/downloaded_b.m4a"
    events = [{"event": {"path": first}}, {"event": {"path": second}},
              {"event": {"path": second}}, {"returncode": 0}]
    monkeypatch.setattr(ytdlp_child, "run_download", lambda *a, **k: (e for e in events))
    warnings = []

    class _Log:
        def warning(self, msg, *args):
            warnings.append(msg % args)

        def info(self, *args):
            pass
    monkeypatch.setattr(svc.applog, "get_logger", lambda: _Log())
    monkeypatch.setattr(svc.os.path, "realpath", lambda p: p)
    monkeypatch.setattr(svc.os.path, "isfile", lambda p: True)
    path, _, _ = svc._download("urlmedia_two", URL, "/work", True)
    assert path == first
    assert len(warnings) == 1 and "downloaded_" not in warnings[0]


def test_nonce_in_other_lines_and_wrong_nonce_events_are_ignored(tmp_path, monkeypatch):
    media = str(tmp_path / "downloaded_a.m4a")

    def fake_stream(cmd, timeout, cwd=None, env=None, cancel=None, on_start=None):
        nonce = json.load(open(cmd[-1]))["nonce"]
        good = f"@@ytdlp-{nonce} " + json.dumps({"path": media})
        yield {"line": f"WARNING: reading {cmd[-1]} nonce {nonce}"}  # echoed, not an event
        yield {"line": f" {good}"}  # not at column 0
        yield {"line": f"x{good}"}
        yield {"line": good + " trailing"}  # not one JSON object
        yield {"line": f"@@ytdlp-{nonce} " + json.dumps({"path": media, "extra": 1})}
        yield {"line": f"@@ytdlp-{nonce} " + json.dumps([1])}
        yield {"line": f"@@ytdlp-{nonce} {{}}"}
        yield {"line": "@@ytdlp-" + "0" * 32 + " " + json.dumps({"path": media})}  # forged
        yield {"line": good}
        yield {"returncode": 0, "timed_out": False, "cancelled": False}

    monkeypatch.setattr(ytdlp_child.proc, "stream_tree", fake_stream)
    items = list(ytdlp_child.run_download(str(tmp_path), {"url": URL}, 60, lambda: False))
    assert [i["event"] for i in items if "event" in i] == [{"path": media}]
    # Only right-nonce lines with a bad body count; the rest are not events at all.
    assert items[-1]["dropped"] == 4


# ---- which rule refused a link, and how big it would be ---------------------------

@pytest.mark.parametrize("info, reason", [
    ({"_type": "playlist"}, "playlist"),
    ({"_type": "multi_video"}, "playlist"),
    ({"is_live": True}, "live"),
    ({"live_status": "is_live"}, "live"),
    ({"live_status": "is_upcoming"}, "upcoming"),
    ({"duration": 6 * 3600 + 1}, "too_long"),
])
def test_refusal_detail_names_the_rule(info, reason):
    assert ytdlp_child.refusal_detail(info)["reason"] == reason


def test_a_playlist_that_is_also_marked_live_is_a_playlist():
    assert ytdlp_child.refusal_detail({"_type": "playlist", "is_live": True})["reason"] == "playlist"


def test_refusal_detail_allows_exactly_the_cap_and_a_normal_video():
    assert ytdlp_child.refusal_detail({"duration": 6 * 3600}) is None
    assert ytdlp_child.refusal_detail({"duration": 90}) is None
    assert ytdlp_child.refusal_detail({}) is None and ytdlp_child.refusal_detail(None) is None


def test_the_cap_can_be_raised_but_never_past_twelve_hours():
    info = {"duration": 7 * 3600}
    assert ytdlp_child.refusal_detail(info, 12 * 3600) is None
    over = ytdlp_child.refusal_detail({"duration": 13 * 3600}, 99 * 3600)
    assert over == {"reason": "too_long", "duration": 13 * 3600, "limit": 12 * 3600}


def test_a_part_is_measured_by_its_own_length():
    info = {"duration": 10 * 3600}
    assert ytdlp_child.refusal_detail(info, part=(3600, 7200)) is None
    assert ytdlp_child.refusal_detail(info, part=(3600, None))["duration"] == 9 * 3600
    assert ytdlp_child.refusal_detail(info, part=(0, 20 * 3600))["duration"] == 10 * 3600
    assert ytdlp_child.refusal_detail({"duration": 100}, part=(100, None))["reason"] == "part_outside"


def test_estimate_bytes_uses_the_bitrates_and_is_none_without_them():
    formats = [{"vcodec": "avc1", "tbr": 2000}, {"vcodec": "none", "abr": 128}]
    video = ytdlp_child.estimate_bytes({"formats": formats}, False, 3600)
    audio = ytdlp_child.estimate_bytes({"formats": formats}, True, 3600)
    assert video > audio > 192_000 * 3600          # the WAV is the bulk of an audio-only download
    assert ytdlp_child.estimate_bytes({"formats": []}, False, 3600) is None
    assert ytdlp_child.estimate_bytes({"formats": formats}, False, 0) is None


def test_estimate_bytes_counts_only_the_pictures_the_chosen_quality_allows():
    formats = [{"vcodec": "avc1", "tbr": 8000, "height": 2160}, {"vcodec": "avc1", "tbr": 1000, "height": 720},
               {"vcodec": "none", "abr": 128}]
    best = ytdlp_child.estimate_bytes({"formats": formats}, False, 3600)
    capped = ytdlp_child.estimate_bytes({"formats": formats}, False, 3600, max_height=720)
    assert capped < best
    # Nothing that small: yt-dlp takes a taller picture, so the estimate must not shrink to nothing.
    assert ytdlp_child.estimate_bytes({"formats": formats}, False, 3600, max_height=360) == best


@pytest.mark.parametrize("event, ok", [
    ({"rejected": {"reason": "too_long", "duration": 5, "limit": 6, "estimated_bytes": 7}}, True),
    ({"rejected": {"reason": "live"}}, True),
    ({"rejected": True}, False),
    ({"rejected": {"reason": "bogus"}}, False),
    ({"rejected": {"reason": "live", "text": "https://x.example/?sig=1"}}, False),
    ({"rejected": {"reason": "too_long", "duration": "5"}}, False),
    ({"estimate": 10}, True), ({"estimate": -1}, False), ({"estimate": True}, False),
])
def test_refusal_and_estimate_events_are_shape_checked(event, ok):
    assert ytdlp_child._valid_event(event) is ok


def test_a_download_that_prints_nothing_still_stops_at_the_free_disk_floor(child_env, isolated_db, monkeypatch):
    """A section is fetched by ffmpeg: no progress events reach the parent, so the
    space check has to run on the reader's timer, not per progress event."""
    child_env.mode("silent")
    monkeypatch.setattr(svc.shutil, "disk_usage", lambda path: type(
        "U", (), {"free": svc.MIN_FREE_BYTES - 1})())
    monkeypatch.setattr(svc.background_jobs, "is_cancel_requested", lambda job_id: False)
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="almost full"):
        svc._download("urlmedia_9", URL, child_env.work, False,
                      {"part_start": 0, "part_end": 60})
    assert time.monotonic() - t0 < 15


def test_probe_strips_the_session_fields_from_the_info_dict(monkeypatch):
    """Audit gap G3: the child reads its fields from a dict that has already
    lost yt-dlp's `cookies` and every `http_headers`, so neither can reach
    the parent through a field added later."""
    info = {"live_status": "is_live", "title": "Now", "id": "abcdefghijk",
            "cookies": "SESSDATA=secret", "http_headers": {"Cookie": "a=b"},
            "formats": [{"url": "https://cdn.example/f", "http_headers": {"Cookie": "a=b"}}]}

    class YoutubeDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True):
            return info

    fake = types.ModuleType("yt_dlp")
    fake.YoutubeDL = YoutubeDL
    monkeypatch.setitem(sys.modules, "yt_dlp", fake)
    out = []
    ytdlp_child.run_probe_worker({"url": "https://video.example/live", "mode": "live_status"}, out.append)
    assert out and "live" in out[0]
    assert "cookies" not in info and "http_headers" not in info
    assert "http_headers" not in info["formats"][0]
    assert "secret" not in json.dumps(out)


def test_progress_event_accepts_speed_and_eta_only_as_counts():
    assert ytdlp_child._valid_event({"progress": 0.2, "speed": 800_000, "eta": 11_000})
    for bad in ({"progress": 0.2, "speed": -1}, {"progress": 0.2, "eta": "soon"},
                {"progress": 0.2, "speed": True}):
        assert not ytdlp_child._valid_event(bad)


def test_progress_text_shows_speed_and_time_left():
    from services import url_media_service as ums
    assert ums._progress_text({"progress": 0.1}) == "Downloading..."
    assert ums._progress_text({"speed": 1_048_576, "eta": 90}) == "Downloading... 1.0 MB/s, 1 min left"
    assert ums._progress_text({"speed": 800_000, "eta": 11_520}) == "Downloading... 0.8 MB/s, 3 h 12 min left"


def test_progress_and_finished_events_are_shape_checked():
    assert ytdlp_child._valid_event({"progress": 0.2, "bytes": 5}) and ytdlp_child._valid_event({"finished": True})
    assert not ytdlp_child._valid_event({"finished": 1}) and not ytdlp_child._valid_event({"bytes": -1})
