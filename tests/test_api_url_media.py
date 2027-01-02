"""Workspace video-URL download: POST /api/media/dramas/{id}/download-url
(a member needs media.import_url and jobs.start). yt_dlp is a fake module in sys.modules, ffmpeg is a fake
run_cancellable and DNS is patched: no network, no real yt-dlp or ffmpeg."""
from lib import http
import errno
import importlib.machinery
import os
import sys
import threading
import time
import types

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from jobs import job_launch
import db
from core import Line
import storage
import video_download
import video_export
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service, media_upload_service
from jobs import job_results
from lib import url_guard
from services import site_captions_service
from services import url_media_service as svc
from services import ytdlp_child

SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
URL = f"https://video.example/watch?v=abc&sig={SECRET}"
LOCAL_HEADERS = {"X-Baihe-Local": "1"}


class FakeYDL:
    """yt_dlp.YoutubeDL stand-in. `script` (class attr) decides what one
    extract_info does: info fields, hook events to emit, and whether a
    file is written."""
    script = {}
    last_opts = None
    last_steps = []
    calls = []

    def __init__(self, opts):
        self.opts = opts
        FakeYDL.last_opts = opts
        FakeYDL.last_steps = []

    def add_post_processor(self, step, when="post_process"):
        FakeYDL.last_steps.append((when, type(step).__name__))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def prepare_filename(self, info):
        return self.opts["outtmpl"].replace("%(ext)s", info["ext"])

    def extract_info(self, url, download=True):
        FakeYDL.calls.append(url)
        s = FakeYDL.script
        info = {"title": s.get("title", "Clip Title"), "ext": s.get("ext", "mp4"),
                "duration": s.get("duration", 60), "is_live": s.get("is_live", False)}
        if s.get("_type"):
            info["_type"] = s["_type"]
        for key in ("live_status", "formats", "channel", "upload_date", "availability", "extractor_key"):
            if s.get(key):
                info[key] = s[key]
        if s.get("before"):
            s["before"]()
        if self.opts["match_filter"](info, incomplete=False):
            return info   # filtered out: nothing downloaded
        for event in s.get("events", [{"status": "downloading", "downloaded_bytes": 10,
                                       "total_bytes": 100},
                                      {"status": "finished", "downloaded_bytes": 100}]):
            for hook in self.opts["progress_hooks"]:
                hook(event)
        path = self.prepare_filename(info)
        if self.opts.get("postprocessors"):
            path = os.path.splitext(path)[0] + ".flac"
        with open(path, "wb") as f:
            f.write(b"x" * s.get("size", 100))
        # yt-dlp saves each wanted caption track beside the media as <name>.<lang>.vtt.
        for lang, text in s.get("captions", {}).items():
            if lang in self.opts.get("subtitleslangs", []):
                with open(f"{os.path.splitext(self.prepare_filename(info))[0]}.{lang}.vtt", "w",
                          encoding="utf-8") as f:
                    f.write(text)
        return info


@pytest.fixture
def env(isolated_db, monkeypatch):
    fake = types.ModuleType("yt_dlp")
    fake.__spec__ = importlib.machinery.ModuleSpec("yt_dlp", None)
    fake.YoutubeDL = FakeYDL
    fake.utils = types.ModuleType("yt_dlp.utils")
    fake.utils.download_range_func = lambda chapters, ranges, from_info=False: ("ranges", list(ranges))
    monkeypatch.setitem(sys.modules, "yt_dlp", fake)
    monkeypatch.setitem(sys.modules, "yt_dlp.utils", fake.utils)
    monkeypatch.setattr(url_guard.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))])
    monkeypatch.setattr(svc.shutil, "disk_usage",
                        lambda path: types.SimpleNamespace(total=10**13, used=0, free=10**13))
    # No stagger unless a test asks for one; module state must not leak between tests.
    monkeypatch.setattr(svc, "START_SPACING_SECONDS", 0.0)
    monkeypatch.setattr(svc, "RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(svc, "_last_start", float("-inf"))
    monkeypatch.setattr(svc, "_waiting", [])
    monkeypatch.setattr(svc, "_running", set())
    monkeypatch.setattr(svc, "YOUTUBE_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(svc, "_bot_blocked_until", float("-inf"))
    monkeypatch.setattr(svc, "_youtube_jobs", set())
    monkeypatch.setattr(svc, "_youtube_last_end", float("-inf"))
    ffmpeg = []

    def fake_run(job_id, cmd, cwd=None, timeout=None, **kw):
        ffmpeg.append(cmd)
        with open(cmd[-1], "wb") as f:
            f.write(b"RIFFwav")
    monkeypatch.setattr(background_jobs, "run_cancellable", fake_run)

    def fake_child(tmp_dir, spec, timeout, cancel, on_start=None):
        """ytdlp_child.run_download without the process: the real worker runs
        in-process against FakeYDL and its events are replayed. The real
        process is covered by tests/test_ytdlp_child.py."""
        if timeout <= 0:
            yield {"returncode": None, "timed_out": True, "cancelled": False}
            return
        events = []
        ytdlp_child.run_worker(dict(spec, tmp=tmp_dir), events.append)
        for event in events:
            if cancel():
                yield {"returncode": None, "timed_out": False, "cancelled": True}
                return
            yield {"event": event}
        yield {"returncode": 0, "timed_out": False, "cancelled": False}
    monkeypatch.setattr(ytdlp_child, "run_download", fake_child)
    writes = []
    real_update = db.update_drama
    monkeypatch.setattr(db, "update_drama",
                        lambda did, **kw: (writes.append(dict(kw)), real_update(did, **kw)))
    FakeYDL.script, FakeYDL.last_opts, FakeYDL.calls = {}, None, []
    yield types.SimpleNamespace(ffmpeg=ffmpeg, writes=writes)
    for jid in list(background_jobs.list_all_jobs()):
        if jid.startswith("urlmedia_"):
            wait_for_job(jid, missing_ok=True)
            background_jobs.clear_job(jid)


@pytest.fixture
def client(env):
    return TestClient(create_app(ApiSettings()), base_url="http://127.0.0.1:8600",
                      client=("127.0.0.1", 5000), raise_server_exceptions=False,
                      headers=LOCAL_HEADERS)


def _has_captions(drama_id):
    return os.path.isfile(os.path.join(db.drama_dir(drama_id), site_captions_service.FILE_NAME))


def _drama(**kw):
    return db.create_drama(content_mode=kw.pop("content_mode", "audio_drama"), **kw)


def _start(client, did, **body):
    return client.post(f"/api/media/dramas/{did}/download-url",
                       json={"url": URL, "audio_only": True, **body})


def _run(client, did, **body):
    r = _start(client, did, **body)
    assert r.status_code == 200 and r.json() == {"job_id": f"urlmedia_{did}"}, r.text
    return wait_for_job(f"urlmedia_{did}", missing_ok=True)


def _no_tmp(did):
    assert os.listdir(storage.temp_root()) == []


def test_audio_only_download(client, env):
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "done", st
    ddir = db.drama_dir(did)
    assert os.path.exists(os.path.join(ddir, "source.flac"))
    assert env.writes == [{"audio_filename": "source.flac", "source_video_filename": None,
                           "transcript_mode": "whisper", "external_video_id": None, "title_zh": "Clip Title"}]
    # The link is stored cleaned; the raw one (it needs ?v=) only in the PC-only column.
    stored = db.get_drama(did)
    assert stored["source_url"] == "https://video.example/watch"
    assert stored["source_url_full"] == URL
    assert env.ffmpeg == []
    _no_tmp(did)
    # the job view carries no URL, title or path
    j = client.get(f"/api/jobs/urlmedia_{did}")
    assert j.status_code == 200
    assert SECRET not in j.text and "video.example" not in j.text and "Clip" not in j.text
    assert job_results.project_result(st["result"]) == {}


_VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n你好，小明\n\n00:00:04.000 --> 00:00:06.000\n再见\n"


def test_the_sites_captions_are_asked_for_and_kept_as_hints(client, env):
    FakeYDL.script = {"captions": {"zh": _VTT, "ja": _VTT.replace("你好", "こんにちは")}}
    did = _drama(source_language="zh")
    st = _run(client, did)
    assert st["status"] == "done", st
    assert FakeYDL.last_opts["subtitleslangs"][0] == "zh" and FakeYDL.last_opts["writesubtitles"]
    assert FakeYDL.last_steps == [("pre_process", "WebCaptionsOnly")]
    assert site_captions_service.hint_text(did, 100) == "你好，小明 再见"
    assert not db.load_line_ids(did)
    assert st["result"]["site_captions"] is True and st["result"]["site_captions_used"] is False
    _no_tmp(did)


def test_a_title_without_site_captions_downloads_as_before(client, env):
    did = _drama(source_language="zh")
    assert _run(client, did)["status"] == "done"
    assert not _has_captions(did)


def test_use_site_captions_makes_them_the_lines_of_a_title_with_none(client, env):
    FakeYDL.script = {"captions": {"zh": _VTT}}
    did = _drama(source_language="zh")
    st = _run(client, did, use_site_captions=True)
    assert st["status"] == "done", st
    assert [(ln.start, ln.zh) for ln in db.load_line_objects(did)] == [(1.0, "你好，小明"), (4.0, "再见")]
    assert db.get_drama(did)["status"] == "aligned" and st["result"]["site_captions_used"] is True


def test_use_site_captions_leaves_existing_lines_alone(client, env):
    FakeYDL.script = {"captions": {"zh": _VTT}}
    did = _drama(source_language="zh")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="mine")])
    st = _run(client, did, use_site_captions=True, confirm_replace_audio=True)
    assert st["status"] == "done"
    assert [ln.zh for ln in db.load_line_objects(did)] == ["mine"]
    assert st["result"]["site_captions"] is True and st["result"]["site_captions_used"] is False


def test_a_part_or_download_again_does_not_take_captions(client, env):
    FakeYDL.script = {"captions": {"zh": _VTT}}
    did = _drama(source_language="zh")
    assert _run(client, did, part_start="0:00:01")["status"] == "done"
    assert "writesubtitles" not in FakeYDL.last_opts and not _has_captions(did)
    r = _start(client, did, keep_lines=True, use_site_captions=True)
    assert r.status_code == 422


def test_a_download_fills_blank_author_and_date_from_the_video(client, env):
    FakeYDL.script = {"channel": "Some Channel", "upload_date": "20260301"}
    typed = _drama(title_en="Mine", author="Typed")
    blank = _drama()
    for did in (typed, blank):
        st = _run(client, did)
        assert st["status"] == "done", st
    assert (db.get_drama(typed)["author"], db.get_drama(typed)["release_date"]) == \
        ("Typed", "2026-03-01")
    assert (db.get_drama(blank)["author"], db.get_drama(blank)["release_date"]) == \
        ("Some Channel", "2026-03-01")


def test_video_download_extracts_audio_and_keeps_title(client, env):
    did = _drama(title_en="Mine")
    st = _run(client, did, audio_only=False)
    assert st["status"] == "done", st
    ddir = db.drama_dir(did)
    assert os.path.exists(os.path.join(ddir, "source.mp4"))
    assert os.path.exists(os.path.join(ddir, "audio.flac"))
    assert env.writes == [{"audio_filename": "audio.flac", "source_video_filename": "source.mp4",
                           "transcript_mode": "whisper", "external_video_id": None}]
    assert db.get_drama(did)["source_url"] == "https://video.example/watch"
    assert db.get_drama(did)["title_en"] == "Mine" and not db.get_drama(did)["title_zh"]
    cmd = env.ffmpeg[0]
    assert cmd[0] == "ffmpeg" and os.path.dirname(os.path.dirname(cmd[-1])) == storage.temp_root()
    i = cmd.index("-i")
    assert cmd[i - 4:i] == video_export.local_input()
    _no_tmp(did)


def test_ydl_options_caps_filters_and_no_cookies(client, env):
    did = _drama()
    _run(client, did)
    o = FakeYDL.last_opts
    assert o["noplaylist"] is True and o["playlistend"] == 1
    assert "max_filesize" not in o
    assert o["socket_timeout"] == 30 and o["retries"] == 3
    assert o["concurrent_fragment_downloads"] == 1
    assert o["external_downloader"] == {"default": "native"}
    assert o["restrictfilenames"] is True
    # yt-dlp's own thumbnail writer has no size or time limit; video_download.save_thumbnail reads it instead.
    assert "writethumbnail" not in o and "thumbnail" not in o["paths"]
    assert not [k for k in o if "cookie" in k.lower()]
    tmp = o["paths"]["home"]
    assert o["paths"]["temp"] == tmp and os.path.dirname(tmp) == storage.temp_root()
    assert os.path.basename(tmp).startswith("urlmedia_")
    assert os.path.dirname(o["outtmpl"]) == tmp
    assert o["allowed_extractors"] == ["default", "-generic"]
    mf = o["match_filter"]
    assert mf({"duration": 60}) is None
    assert mf({"is_live": True}) and mf({"live_status": "is_upcoming"})
    assert mf({"_type": "playlist"}) and mf({"duration": 6 * 3600 + 1})
    assert len(o["progress_hooks"]) == 3
    assert video_download.require_local_media in o["progress_hooks"]


@pytest.mark.parametrize("script, shown", [
    ({"is_live": True}, "still live"),
    ({"live_status": "is_live"}, "still live"),
    ({"live_status": "is_upcoming"}, "hasn't started yet"),
    ({"_type": "playlist"}, "playlist or channel"),
    ({"duration": 7 * 3600 + 42 * 60}, "This video is 7 h 42 m; the limit is 6 h."),
])
def test_filtered_out_links_say_which_rule_applied(client, env, script, shown):
    FakeYDL.script = script
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and shown in st["error"], st["error"]
    assert SECRET not in st["error"] and "video.example" not in st["error"]
    assert env.writes == []
    _no_tmp(did)


def test_a_large_download_is_not_stopped_for_its_size(client, env, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 1000)
    FakeYDL.script = {"events": [{"status": "downloading", "downloaded_bytes": 5 * 10**9,
                                  "total_bytes_estimate": 9 * 10**9}]}
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "done", st
    _no_tmp(did)


def test_download_stops_before_filling_the_drive(client, env, monkeypatch):
    calls = []

    def usage(path):
        calls.append(path)  # the first look is the check before the start
        free = 10**13 if len(calls) == 1 else svc.MIN_FREE_BYTES - 1
        return types.SimpleNamespace(total=10**13, used=0, free=free)
    monkeypatch.setattr(svc.shutil, "disk_usage", usage)
    FakeYDL.script = {"events": [{"status": "downloading", "downloaded_bytes": 10}]}
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and "drive is almost full" in st["error"]
    assert env.writes == [] and not os.path.exists(os.path.join(db.drama_dir(did), "source.flac"))
    _no_tmp(did)


def test_time_cap_aborts(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_WALL_SECONDS", -1)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and "4 hours" in st["error"]
    _no_tmp(did)


def test_a_child_stopped_at_its_hard_cap_names_the_hard_cap_not_the_normal_limit(client, env, monkeypatch):
    # A hard cap of 0 makes the fake child report that it stopped itself on its own clock.
    monkeypatch.setattr(svc, "MAX_WALL_SECONDS_LONG", 0)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and "4 hours" not in st["error"] and "took longer than" in st["error"]


def test_cancel_aborts(client, env):
    did = _drama()
    FakeYDL.script = {"before": lambda: background_jobs.request_cancel(f"urlmedia_{did}")}
    st = _run(client, did)
    assert st["status"] == "cancelled"
    assert env.writes == []
    _no_tmp(did)


def test_the_download_child_is_noted_in_a_held_folder_for_the_next_start(client, env, monkeypatch):
    # A server killed mid-download leaves yt-dlp writing; the next start can
    # only stop it (storage.stop_orphaned_job_children) through this note.
    from lib import proc_kill
    if proc_kill.process_identity(os.getpid()) is None:
        pytest.skip("this platform can't identify a process")
    fake = ytdlp_child.run_download
    seen = []

    def noting(tmp_dir, spec, timeout, cancel, on_start=None):
        on_start(os.getpid())
        seen.append({n for n in os.listdir(tmp_dir) if n.startswith(".baihe-")})
        yield from fake(tmp_dir, spec, timeout, cancel)
    monkeypatch.setattr(ytdlp_child, "run_download", noting)
    did = _drama()
    assert _run(client, did)["status"] == "done"
    assert seen == [{storage.HOLD_MARKER, f"{storage.CHILD_MARKER_PREFIX}{os.getpid()}"}]
    _no_tmp(did)


def test_the_download_goes_through_the_guarded_egress_proxy(client, env):
    # yt-dlp resolves DNS itself after check_public_url, so its requests must
    # reach the network only through the proxy that re-checks every connect.
    did = _drama()
    assert _run(client, did)["status"] == "done"
    proxy_url = FakeYDL.last_opts["proxy"]
    assert proxy_url.startswith("http://baihe:") and "@127.0.0.1:" in proxy_url
    _no_tmp(did)


def test_a_failed_download_says_where_to_update_yt_dlp(client, env, monkeypatch):
    def boom(self, url, download=True):
        raise RuntimeError("something nobody recognises")
    monkeypatch.setattr(FakeYDL, "extract_info", boom)
    st = _run(client, _drama())
    assert st["status"] == "error"
    assert "Diagnostics > Packages" in st["error"]


def test_download_failure_hides_raw_text(client, env, monkeypatch):
    def boom(self, url, download=True):
        raise RuntimeError(f"HTTP 403 for {URL} at C:\\Users\\alex\\x")
    monkeypatch.setattr(FakeYDL, "extract_info", boom)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error"
    assert SECRET not in st["error"] and "video.example" not in st["error"]
    assert "alex" not in st["error"] and "403" not in st["error"]
    assert SECRET not in (st.get("traceback") or "")
    _no_tmp(did)


def test_validation(client, env, monkeypatch):
    did = _drama()
    novel = _drama(content_mode="novel_narration")
    r = client.post(f"/api/media/dramas/{novel}/download-url",
                    json={"url": URL, "audio_only": True})
    assert r.status_code == 422
    assert client.post("/api/media/dramas/99999/download-url",
                       json={"url": URL, "audio_only": True}).status_code == 404
    for body in ({"url": URL}, {"url": URL, "audio_only": "yes"},
                 {"url": URL, "audio_only": True, "confirm_replace_audio": 1},
                 {"url": URL, "audio_only": True, "cookies_file": "/x"},
                 {"url": "ftp://video.example/x", "audio_only": True},
                 {"url": "https://u:p@video.example/x", "audio_only": True},
                 {"url": "https://video.example/" + "a" * 2000, "audio_only": True}):
        r = client.post(f"/api/media/dramas/{did}/download-url", json=body)
        assert r.status_code == 422, body
        assert SECRET not in r.text
    monkeypatch.setattr(url_guard.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("::ffff:10.0.0.1", port))])
    r = _start(client, did)
    assert r.status_code == 422 and "video.example" not in r.text
    assert FakeYDL.calls == []


def test_replace_audio_needs_confirm(client, env):
    did = _drama()
    with open(os.path.join(db.drama_dir(did), "old.wav"), "wb") as f:
        f.write(b"old")
    db.update_drama(did, audio_filename="old.wav")
    env.writes.clear()
    r = _start(client, did)
    assert r.status_code == 422
    assert r.json()["error"]["details"]["reason"] == "confirm_replace_audio"
    assert FakeYDL.calls == []
    st = _run(client, did, confirm_replace_audio=True)
    assert st["status"] == "done"
    assert db.get_drama(did)["audio_filename"] == "source.flac"


def test_an_existing_source_video_also_needs_confirm(client, env):
    # The same rule as an upload: a video without audio is still media to replace.
    did = _drama()
    with open(os.path.join(db.drama_dir(did), "source.mp4"), "wb") as f:
        f.write(b"old video")
    db.update_drama(did, source_video_filename="source.mp4")
    r = _start(client, did)
    assert r.status_code == 422
    assert r.json()["error"]["details"]["reason"] == "confirm_replace_audio"
    assert FakeYDL.calls == []


def test_ytdlp_missing_503(client, env, monkeypatch):
    monkeypatch.setattr(svc, "yt_dlp_installed", lambda: False)
    assert _start(client, _drama()).status_code == 503


def test_a_second_press_for_the_same_title_and_delete_are_refused(client, env):
    from services import drama_service
    from lib.errors import ConflictError
    gate = threading.Event()
    FakeYDL.script = {"before": lambda: gate.wait(5)}
    a = _drama()
    assert _start(client, a).status_code == 200
    assert _start(client, a).status_code == 409
    with pytest.raises(ConflictError):
        drama_service.delete_drama(a, confirm=True, confirm_text="DELETE")
    gate.set()
    wait_for_job(f"urlmedia_{a}", missing_ok=True)
    assert "urlmedia_" in background_jobs.DRAMA_JOB_PREFIXES


def _away(email, *perms):
    u = auth_service.add_user(email)
    for p in perms:
        auth_service.grant_permission(u["id"], p)
    s = auth_service.create_session(u["id"])
    return u, {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
               api_auth.CSRF_HEADER: s["csrf_token"]}


def _remote():
    return TestClient(create_app(ApiSettings(auth_mode="on")),
                      base_url="https://baihe.example.com", raise_server_exceptions=False)


def test_remote_start_needs_import_from_a_link_and_leaves_out_the_pcs_cookies(env, monkeypatch):
    seen = []
    real = svc.start_url_download
    monkeypatch.setattr(svc, "start_url_download",
                        lambda *a, **kw: seen.append(kw["use_saved_cookies"]) or real(*a, **kw))
    path = lambda did: f"/api/media/dramas/{did}/download-url"
    body = {"url": URL, "audio_only": True}
    _, plain = _away("plain@example.com")
    did = _drama()
    assert _remote().post(path(did), json=body, headers=plain).status_code == 403
    assert seen == [] and FakeYDL.calls == []

    u, allowed = _away("ok@example.com", "media.import_url")
    mine = _drama(owner_user_id=u["id"])
    r = _remote().post(path(mine), json=body, headers=allowed)
    assert r.status_code == 200 and r.json() == {"job_id": f"urlmedia_{mine}"}, r.text
    wait_for_job(f"urlmedia_{mine}", missing_ok=True)
    assert seen == [False]
    # A title made at the PC, or another member's shared one, is visible but not theirs to replace.
    shared = _drama(owner_user_id=auth_service.add_user("sharer@example.com")["id"])
    assert _remote().post(path(did), json=body, headers=allowed).status_code == 403
    assert _remote().post(path(shared), json=body, headers=allowed).status_code == 403
    theirs = _drama(owner_user_id=auth_service.add_user("other@example.com")["id"], is_private=1)
    assert _remote().post(path(theirs), json=body, headers=allowed).status_code == 404


def test_cross_site_refused_and_the_pc_keeps_its_cookies(env, monkeypatch):
    seen = []
    real = svc.start_url_download
    monkeypatch.setattr(svc, "start_url_download",
                        lambda *a, **kw: seen.append(kw["use_saved_cookies"]) or real(*a, **kw))
    did = _drama()
    path = f"/api/media/dramas/{did}/download-url"
    local = TestClient(create_app(ApiSettings()), base_url="http://127.0.0.1:8600",
                       client=("127.0.0.1", 5000), raise_server_exceptions=False)
    other = {"Origin": "http://127.0.0.1:5173"}
    assert local.post(path, content=b'{"url": "x"}',
                      headers={**other, "Content-Type": "text/plain"}).status_code == 403
    assert local.post(path, json={"url": URL, "audio_only": True},
                      headers={"Origin": "https://evil.example"}).status_code == 403
    assert FakeYDL.calls == [] and seen == []
    assert local.post(path, json={"url": URL, "audio_only": True}, headers=LOCAL_HEADERS).status_code == 200
    wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert seen == [True]


# ---------------------------------------------------------------------------
# Security review LOW-1: no generic extractor; direct media links are
# fetched by our own guarded downloader instead
# ---------------------------------------------------------------------------

DIRECT = f"https://cdn.example/media/ep1.mp3?sig={SECRET}"


class _Raw:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def read1(self, n, decode_content=True):
        return self.chunks.pop(0) if self.chunks else b""


class _Resp:
    def __init__(self, status=200, headers=None, chunks=(b"ID3data",)):
        self.status_code, self.headers, self.raw = status, dict(headers or {}), _Raw(chunks)
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def direct(env, monkeypatch):
    hops, sent = [], []
    script = {}

    def fake_get(url, ip, headers):
        hops.append((url, ip))
        sent.append(dict(headers))
        return script.get(url) or _Resp()
    monkeypatch.setattr(http, "pinned_get", fake_get)
    return types.SimpleNamespace(hops=hops, script=script, sent=sent)


def test_direct_audio_link_skips_ytdlp(client, env, direct, monkeypatch):
    monkeypatch.delitem(sys.modules, "yt_dlp")   # not needed for a direct link
    monkeypatch.setattr(svc, "yt_dlp_installed", lambda: False)
    did = _drama()
    r = client.post(f"/api/media/dramas/{did}/download-url",
                    json={"url": DIRECT, "audio_only": True})
    assert r.status_code == 200, r.text
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done", st
    assert FakeYDL.calls == [] and direct.hops == [(DIRECT, "93.184.216.34")]
    cmd = env.ffmpeg[0]
    i = cmd.index("-i")
    assert cmd[i - 4:i] == video_export.local_input()
    assert os.path.exists(os.path.join(db.drama_dir(did), "source.flac"))
    assert env.writes == [{"audio_filename": "source.flac", "source_video_filename": None,
                           "transcript_mode": "whisper", "external_video_id": None}]
    assert db.get_drama(did)["source_url"] == "https://cdn.example/media/ep1.mp3"
    assert db.get_drama(did)["source_url_full"] == DIRECT
    _no_tmp(did)


def test_direct_audio_link_with_audio_only_off_still_installs_audio_only(client, env, direct):
    did = _drama()
    r = client.post(f"/api/media/dramas/{did}/download-url",
                    json={"url": DIRECT, "audio_only": False})
    assert r.status_code == 200, r.text
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    assert env.writes == [{"audio_filename": "source.flac", "source_video_filename": None,
                           "transcript_mode": "whisper", "external_video_id": None}]
    assert db.get_drama(did)["source_url"] == "https://cdn.example/media/ep1.mp3"


def test_direct_video_link_keeps_video(client, env, direct):
    url = "https://cdn.example/v/clip.mp4"
    did = _drama()
    r = client.post(f"/api/media/dramas/{did}/download-url",
                    json={"url": url, "audio_only": False})
    assert r.status_code == 200
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done", st
    ddir = db.drama_dir(did)
    assert os.path.exists(os.path.join(ddir, "source.mp4"))
    assert os.path.exists(os.path.join(ddir, "audio.flac"))
    assert FakeYDL.calls == []


def test_direct_link_redirect_to_private_address_refused(client, env, direct, monkeypatch):
    direct.script[DIRECT] = _Resp(302, {"Location": "http://inside.example:8756/x.mp3"})

    def dns(host, port, **kw):
        ip = "127.0.0.1" if host == "inside.example" else "93.184.216.34"
        return [(2, 1, 6, "", (ip, port))]
    monkeypatch.setattr(url_guard.socket, "getaddrinfo", dns)
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._FAILED)
    assert [h[0] for h in direct.hops] == [DIRECT]   # never connected to the private hop
    assert env.writes == [] and env.ffmpeg == []
    _no_tmp(did)
    # The reason is in the server log, scrubbed: no link or address of the hop.
    import applog
    for h in applog.get_logger().handlers:
        h.flush()
    with open(os.path.join(db.LIBRARY_DIR, "logs", "app.log"), encoding="utf-8") as f:
        log_text = f.read()
    assert f"job urlmedia_{did}: download failed:" in log_text
    assert "inside.example:8756" not in log_text


@pytest.mark.parametrize("status, shown", [
    (404, "private or unavailable"), (410, "private or unavailable"),
    (403, "refused"), (429, "rate-limiting"), (500, ""),
])
def test_direct_link_http_failure_names_the_reason(client, env, direct, status, shown):
    direct.script[DIRECT] = _Resp(status)
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._FAILED)
    assert shown in st["error"] and SECRET not in st["error"]
    assert env.writes == [] and env.ffmpeg == []
    _no_tmp(did)


def test_direct_link_that_answers_with_a_web_page_is_refused_before_saving(client, env, direct):
    direct.script[DIRECT] = _Resp(headers={"Content-Type": "text/html; charset=utf-8"},
                                  chunks=[b"<html>preview</html>"])
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._WEB_PAGE)
    assert env.writes == [] and env.ffmpeg == []
    _no_tmp(did)


def test_direct_link_with_ffmpeg_missing_says_so(client, env, direct, monkeypatch):
    def missing(job_id, cmd, cwd=None, **kw):
        raise FileNotFoundError(2, "No such file or directory", cmd[0])
    monkeypatch.setattr(background_jobs, "run_cancellable", missing)
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(media_upload_service.FFMPEG_MISSING)
    assert env.writes == []
    _no_tmp(did)


def test_direct_link_byte_cap(client, env, direct, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 100)
    direct.script[DIRECT] = _Resp(chunks=[b"x" * 60] * 5)
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_LARGE)
    direct.script[DIRECT] = _Resp(headers={"Content-Length": "101"})
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_LARGE)
    assert env.writes == []
    _no_tmp(did)


def test_a_members_direct_link_is_held_to_their_upload_limit(env, direct, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 10_000)
    monkeypatch.setattr(media_upload_service, "member_upload_bytes", lambda: 100)
    direct.script[DIRECT] = _Resp(chunks=[b"x" * 60] * 5)
    u, h = _away("lim@example.com", "media.import_url")
    did = _drama(owner_user_id=u["id"])
    r = _remote().post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True}, headers=h)
    assert r.status_code == 200, r.text
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_LARGE)
    assert env.writes == []


def test_a_queued_download_stops_when_the_starters_right_or_title_is_gone(env):
    u, _ = _away("wait@example.com", "media.import_url")
    mine = _drama(owner_user_id=u["id"])
    svc._recheck_at_start(f"urlmedia_{mine}", mine, URL, True, False, u["id"])
    auth_service.revoke_permission(u["id"], "media.import_url")
    with pytest.raises(RuntimeError, match="can no longer do this"):
        svc._recheck_at_start(f"urlmedia_{mine}", mine, URL, True, False, u["id"])
    auth_service.grant_permission(u["id"], "media.import_url")
    db.update_drama(mine, owner_user_id=None)
    with pytest.raises(RuntimeError):
        svc._recheck_at_start(f"urlmedia_{mine}", mine, URL, True, False, u["id"])
    # No starter (the PC owner, or another feature's job) is not checked.
    svc._recheck_at_start(f"urlmedia_{mine}", mine, URL, True, False, None)


def test_direct_media_ext():
    assert svc.direct_media_ext("https://a.example/x/ep.MP3?t=1") == ".mp3"
    assert svc.direct_media_ext("https://a.example/watch?v=x.mp4") is None
    assert svc.direct_media_ext("https://a.example/page.html") is None


# ---------------------------------------------------------------------------
# Security review M-1/L-3: the direct download reads raw bytes and decodes
# them itself, so cancel, the wall clock and both byte caps are checked
# even on a deflate body of endless empty blocks
# ---------------------------------------------------------------------------

import gzip  # noqa: E402
import io  # noqa: E402
from tests.job_helpers import wait_for_job

EMPTY_BLOCK = b"\x00\x00\x00\xff\xff"


class _EndlessEmptyBlocks(io.RawIOBase):
    def __init__(self):
        self.pos = 0

    def readable(self):
        return True

    def readinto(self, b):
        n = min(len(b), 8192)
        k = self.pos % len(EMPTY_BLOCK)
        b[:n] = (EMPTY_BLOCK * (n // len(EMPTY_BLOCK) + 2))[k:k + n]
        self.pos += n
        return n


class _RealRaw:
    """A real urllib3 HTTPResponse over an endless empty-block stream."""

    def __init__(self, on_read=None):
        import urllib3
        self.resp = urllib3.HTTPResponse(body=io.BufferedReader(_EndlessEmptyBlocks()),
                                         headers={"Content-Encoding": "deflate"},
                                         preload_content=False, decode_content=False)
        self.on_read, self.reads = on_read, 0

    def read1(self, n, decode_content=None):
        assert decode_content is False
        self.reads += 1
        if self.on_read:
            self.on_read(self)
        return self.resp.read1(n, decode_content=decode_content)


def _endless(on_read=None):
    r = _Resp(headers={"Content-Encoding": "deflate"})
    r.raw = _RealRaw(on_read)
    return r


def test_direct_link_cancelled_mid_stream(client, env, direct, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 10**12)
    did = _drama()

    def on_read(raw):
        if raw.reads == 3:
            background_jobs.request_cancel(f"urlmedia_{did}")
        time.sleep(0.002)
    resp = _endless(on_read)
    direct.script[DIRECT] = resp
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "cancelled", st
    assert resp.closed and resp.raw.reads < 10
    assert direct.sent[0]["Accept-Encoding"] == "identity"
    assert env.writes == [] and env.ffmpeg == []
    _no_tmp(did)


def test_direct_link_wall_clock_limit(client, env, direct, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 10**12)
    monkeypatch.setattr(svc, "MAX_WALL_SECONDS", 0.2)
    resp = _endless(lambda raw: time.sleep(0.01))
    direct.script[DIRECT] = resp
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_SLOW), st
    assert resp.closed and env.writes == []
    _no_tmp(did)


def test_direct_link_endless_empty_blocks_hit_the_raw_cap(client, env, direct, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 100_000)
    resp = _endless()
    direct.script[DIRECT] = resp
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_LARGE), st
    assert resp.closed and resp.raw.reads <= 100_000 // 8192 + 2
    _no_tmp(did)


def test_direct_link_compressed_body_decoded_bytes_capped(client, env, direct, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 10_000)
    bomb = gzip.compress(b"\0" * 2_000_000)
    assert len(bomb) < 10_000
    direct.script[DIRECT] = _Resp(headers={"Content-Encoding": "gzip"}, chunks=[bomb])
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_LARGE), st
    assert env.writes == []
    _no_tmp(did)


def test_direct_link_gzip_decoded_and_other_encoding_refused(client, env, direct):
    direct.script[DIRECT] = _Resp(headers={"Content-Encoding": "gzip"},
                                  chunks=[gzip.compress(b"ID3data")])
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    background_jobs.clear_job(f"urlmedia_{did}")
    direct.script[DIRECT] = _Resp(headers={"Content-Encoding": "br"})
    did2 = _drama()
    client.post(f"/api/media/dramas/{did2}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did2}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._FAILED), st
    _no_tmp(did2)


def test_ogv_download_is_remuxed_to_mkv(client, env):
    FakeYDL.script = {"ext": "ogv"}
    did = _drama()
    st = _run(client, did, audio_only=False)
    assert st["status"] == "done", st
    remux = [c for c in env.ffmpeg if c[-1].endswith("remuxed.mkv")]
    assert len(remux) == 1 and remux[0][remux[0].index("-i") + 1].endswith(".ogv")
    assert env.writes[0]["source_video_filename"].endswith(".mkv")


def test_direct_link_more_than_five_redirects_refused(client, env, direct):
    chain = [f"https://cdn.example/r{i}/ep.mp3" for i in range(8)]
    direct.script[DIRECT] = _Resp(302, {"Location": chain[0]})
    for a, b in zip(chain, chain[1:]):
        direct.script[a] = _Resp(302, {"Location": b})
    did = _drama()
    client.post(f"/api/media/dramas/{did}/download-url", json={"url": DIRECT, "audio_only": True})
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._FAILED), st
    assert len(direct.hops) == svc.MAX_DIRECT_REDIRECTS + 1
    assert env.writes == [] and env.ffmpeg == []
    _no_tmp(did)


def _caused_by(text):
    try:
        try:
            raise Exception(text)
        except Exception as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as e:
        return e


@pytest.mark.parametrize("raw, shown", [
    ("ERROR: [youtube] R4s4PY92bMM: Sign in to confirm you're not a bot.", "sign in"),
    ("Requested format is not available. Use --list-formats", "No downloadable format"),
    ("HTTP Error 429: Too Many Requests", "rate-limiting"),
    ("Unsupported URL: https://example.test/x", "doesn't support"),
    ("This video is not available in your country", "region"),
])
def test_failure_reason_is_a_fixed_sentence_for_known_causes(raw, shown):
    reason = svc._failure_reason(_caused_by(raw))
    assert shown.lower() in reason.lower()
    assert reason.endswith(".") and "R4s4PY92bMM" not in reason and "example.test" not in reason


@pytest.mark.parametrize("raw, shown", [
    ("ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video",
     "private"),
    ("ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some "
     "users.", "age-restricted"),
    ("ERROR: [youtube] abc: Join this channel to get access to members-only content. Sign in",
     "members-only"),
])
def test_a_specific_cause_wins_over_the_sign_in_it_also_mentions(raw, shown):
    assert shown in svc._failure_reason(_caused_by(raw)).lower()


def test_failure_reason_is_empty_for_anything_unrecognised_and_never_echoes_it():
    assert svc._failure_reason(_caused_by("boom at C:\\Users\\alex\\x with sk-ant-api03-" + "a" * 40)) == ""
    assert svc._failure_reason(RuntimeError("")) == ""


def test_a_recognised_failure_shows_the_sentence_before_the_generic_text(client, env, monkeypatch):
    def boom(self, url, download=True):
        raise RuntimeError("ERROR: [youtube] abc: The video is not available in your country.")
    monkeypatch.setattr(FakeYDL, "extract_info", boom)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and st["error"].endswith(svc._FAILED)
    assert "region" in st["error"].lower() and "abc" not in st["error"]
    _no_tmp(did)


def _refused_sign_in(monkeypatch):
    def boom(self, url, download=True):
        raise RuntimeError("ERROR: [youtube] abc: Sign in to confirm you're not a bot.")
    monkeypatch.setattr(FakeYDL, "extract_info", boom)


@pytest.mark.parametrize("saved,away,advice", [
    ({"cookies_browser": None, "cookies_file": "cookies.txt"}, False, "_SIGN_IN_USED_COOKIES"),
    ({"cookies_browser": None, "cookies_file": "cookies.txt"}, True, "_SIGN_IN_AWAY"),
    ({"cookies_browser": None, "cookies_file": None}, False, "_SIGN_IN_NO_COOKIES"),
    ({"cookies_browser": None, "cookies_file": None}, True, "_SIGN_IN_NO_COOKIES")])
def test_a_sign_in_refusal_says_what_the_saved_login_did(client, env, monkeypatch, saved, away, advice):
    import logging

    import applog
    lines = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())
    grab = Grab(level=logging.INFO)
    applog.get_logger().addHandler(grab)
    monkeypatch.setattr(applog.get_logger(), "level", logging.INFO)
    _refused_sign_in(monkeypatch)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: saved)
    did = _drama()
    try:
        svc.start_url_download(did, URL, True, use_saved_cookies=not away)
        st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    finally:
        applog.get_logger().removeHandler(grab)
    assert st["status"] == "error" and st["error"].endswith(f"{svc._SIGN_IN} {getattr(svc, advice)}")
    assert "abc" not in st["error"] and svc._FAILED not in st["error"]
    expected = ("held back for the first try (used only if the site refuses without it)"
                if advice == "_SIGN_IN_USED_COOKIES" else
                "not used (started away from the PC)" if away else "not used (none saved)")
    assert any(f"saved cookies {expected}." in line for line in lines)
    _no_tmp(did)


def test_a_temporary_refusal_is_retried_once_and_then_succeeds(client, env, monkeypatch):
    real = FakeYDL.extract_info
    attempts = []

    def flaky(self, url, download=True):
        attempts.append(url)
        if len(attempts) == 1:
            raise RuntimeError("ERROR: unable to download video data: HTTP Error 403: Forbidden")
        return real(self, url, download)
    monkeypatch.setattr(FakeYDL, "extract_info", flaky)
    did = _drama()
    st = _run(client, did)
    assert st["status"] != "error", st
    assert len(attempts) >= 2


def test_a_temporary_refusal_that_keeps_failing_says_to_try_again(client, env, monkeypatch):
    attempts = []

    def always(self, url, download=True):
        attempts.append(url)
        raise RuntimeError("ERROR: unable to download video data: HTTP Error 403: Forbidden")
    monkeypatch.setattr(FakeYDL, "extract_info", always)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and "try again" in st["error"].lower()
    assert len(attempts) == 2
    _no_tmp(did)


_HLS_REFUSED = "ERROR: Initialization fragment found after media fragments, unable to download"


def test_a_stream_the_native_downloader_refuses_is_fetched_with_ffmpeg(client, env, monkeypatch):
    """Twitch highlights serve fMP4 HLS that yt-dlp's native downloader stops on; ffmpeg reads it."""
    real = FakeYDL.extract_info
    downloaders = []

    def native_refuses(self, url, download=True):
        downloaders.append(dict(self.opts["external_downloader"]))
        if self.opts["external_downloader"].get("m3u8") != "ffmpeg":
            raise RuntimeError(_HLS_REFUSED)
        return real(self, url, download)
    monkeypatch.setattr(FakeYDL, "extract_info", native_refuses)
    did = _drama()
    st = _run(client, did)
    assert st["status"] != "error", st
    assert downloaders == [{"default": "native"}, {"default": "native", "m3u8": "ffmpeg"}]
    # The guard proxy still carries every request ffmpeg makes.
    assert FakeYDL.last_opts.get("proxy")


def test_a_refused_stream_is_fetched_by_ffmpeg_without_the_saved_login(client, env, monkeypatch):
    opts_seen = []
    real = FakeYDL.extract_info

    def native_refuses(self, url, download=True):
        opts_seen.append(dict(self.opts))
        if self.opts["external_downloader"].get("m3u8") != "ffmpeg":
            raise RuntimeError(_HLS_REFUSED)
        return real(self, url, download)
    monkeypatch.setattr(FakeYDL, "extract_info", native_refuses)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": None, "cookies_file": "cookies.txt"})
    did = _drama()
    assert _run(client, did)["status"] == "done"
    assert len(opts_seen) == 2 and all("cookiefile" not in o for o in opts_seen)


def test_a_stream_ffmpeg_cannot_fetch_either_says_so(client, env, monkeypatch):
    def always(self, url, download=True):
        if self.opts["external_downloader"].get("m3u8") == "ffmpeg":
            raise RuntimeError("ERROR: ffmpeg exited with code 1")
        raise RuntimeError(_HLS_REFUSED)
    monkeypatch.setattr(FakeYDL, "extract_info", always)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and svc._HLS_FFMPEG_FAILED in st["error"]
    _no_tmp(did)


def test_a_permanent_failure_is_not_retried(client, env, monkeypatch):
    attempts = []

    def private(self, url, download=True):
        attempts.append(url)
        raise RuntimeError("ERROR: [youtube] abc: Private video. Sign in if you've been granted access")
    monkeypatch.setattr(FakeYDL, "extract_info", private)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and len(attempts) == 1


def test_error_snippet_can_keep_the_end_where_ffmpeg_names_the_failure():
    stderr = "ffmpeg version 7 banner " * 40 + "\nin.part: Invalid data found when processing input"
    snippet = svc._error_snippet(stderr, keep_end=True)
    assert snippet.endswith("Invalid data found when processing input")
    assert len(snippet) <= svc.ERROR_SNIPPET_MAX


def test_error_snippet_scrubs_links_paths_and_tokens_and_is_capped():
    hostile = ("ERROR: [youtube] abc: unable to open https://rr1.googlevideo.com/v?sig=SECRETSIG&key=xyz "
               "at C:\\Users\\alex\\AppData\\Local\\Temp\\x.part with sk-ant-api03-" + "a" * 40
               + " \x1b[31mred\x1b[0m\n" + "long " * 200)
    snippet = svc._error_snippet(hostile)
    assert 0 < len(snippet) <= svc.ERROR_SNIPPET_MAX
    for leaked in ("googlevideo", "SECRETSIG", "alex", "sk-ant", "\x1b", "\n", "ERROR:"):
        assert leaked not in snippet
    assert svc._error_snippet(None) == "" and svc._error_snippet("  ") == ""


def test_a_failed_download_shows_the_scrubbed_yt_dlp_error_in_details_only(client, env, monkeypatch):
    def boom(self, url, download=True):
        raise RuntimeError("ERROR: [youtube] abc: HTTP Error 403: Forbidden for https://x.test/v?sig=SECRETSIG")
    monkeypatch.setattr(FakeYDL, "extract_info", boom)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and "403" not in st["error"] and "SECRETSIG" not in st["error"]
    detail = st["result"]["error_detail"]
    assert "403" in detail and "SECRETSIG" not in detail and "x.test" not in detail


def _kept(did):
    kept = os.path.join(db.drama_dir(did), "kept_media")
    out = {}
    for name in sorted(os.listdir(kept)) if os.path.isdir(kept) else []:
        with open(os.path.join(kept, name), "rb") as f:
            out[name] = f.read()
    return out


def test_a_confirmed_video_download_keeps_the_old_originals(client, env):
    did = _drama()
    ddir = db.drama_dir(did)
    for name, data in (("source.mp4", b"old video"), ("audio.flac", b"old wav")):
        with open(os.path.join(ddir, name), "wb") as f:
            f.write(data)
    db.update_drama(did, audio_filename="audio.flac", source_video_filename="source.mp4")
    st = _run(client, did, audio_only=False, confirm_replace_audio=True)
    assert st["status"] == "done", st
    drama = db.get_drama(did)
    assert (drama["source_video_filename"], drama["audio_filename"]) == ("source-2.mp4", "audio-2.flac")
    kept = _kept(did)
    assert sorted(kept.values()) == [b"old video", b"old wav"]
    assert all(n.startswith("replaced-") for n in kept)
    _no_tmp(did)


def test_a_download_that_cannot_be_saved_leaves_the_title_as_it_was(client, env, monkeypatch):
    did = _drama()
    ddir = db.drama_dir(did)
    with open(os.path.join(ddir, "source.flac"), "wb") as f:
        f.write(b"old")
    db.update_drama(did, audio_filename="source.flac")
    env.writes.clear()

    def no_names(*a):
        return iter([])
    monkeypatch.setattr(media_upload_service, "_in_place_names", no_names)
    st = _run(client, did, confirm_replace_audio=True)
    assert st["status"] == "error" and st["error"].endswith(svc._SAVE_FAILED)
    assert env.writes == [] and db.get_drama(did)["audio_filename"] == "source.flac"
    assert sorted(os.listdir(ddir)) == ["source.flac"]
    _no_tmp(did)


def test_an_audio_only_download_sets_an_old_video_aside(client, env):
    did = _drama()
    ddir = db.drama_dir(did)
    for name, data in (("source.mp4", b"old video"), ("audio.flac", b"old wav")):
        with open(os.path.join(ddir, name), "wb") as f:
            f.write(data)
    db.update_drama(did, audio_filename="audio.flac", source_video_filename="source.mp4")
    st = _run(client, did, confirm_replace_audio=True)
    assert st["status"] == "done", st
    drama = db.get_drama(did)
    assert (drama["audio_filename"], drama["source_video_filename"]) == ("source.flac", None)
    assert sorted(_kept(did).values()) == [b"old video", b"old wav"]
    assert sorted(os.listdir(ddir)) == [".media_origin.json", "kept_media", "source.flac"]
    _no_tmp(did)


# ---- queue: up to 3 at once, spaced starts, cancel, re-checks -------------------

def _link(n):
    return f"https://video.example/watch?v={n}"


def _until(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached")


def _message(did):
    return (background_jobs.get_status(f"urlmedia_{did}") or {}).get("message")


class Gate:
    """Holds every FakeYDL download until opened and records when each began."""

    def __init__(self):
        self.event = threading.Event()
        self.starts = []
        FakeYDL.script = {"before": self.hold}

    def hold(self):
        self.starts.append((time.monotonic(), FakeYDL.calls[-1]))
        self.event.wait(10)

    def open(self):
        self.event.set()


def test_up_to_three_run_at_once_and_the_fourth_waits_in_line(client, env):
    gate = Gate()
    ids = [_drama() for _ in range(5)]
    for n, did in enumerate(ids):
        assert _start(client, did, url=_link(n)).status_code == 200
    _until(lambda: len(gate.starts) == 3)
    _until(lambda: _message(ids[3]) == "Queued: 1st in line" and _message(ids[4]) == "Queued: 2nd in line")
    time.sleep(0.2)
    assert len(gate.starts) == 3 and svc._queued_total() == 5
    assert _message(ids[1]) != "Queued: 1st in line"
    gate.open()
    for did in ids:
        assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    # Slots are taken first come, first served; the order the fake yt-dlp is
    # reached in after that depends on thread scheduling, so only the split holds.
    assert set(FakeYDL.calls[:3]) == {_link(n) for n in range(3)}
    assert set(FakeYDL.calls[3:]) == {_link(3), _link(4)}
    assert svc._queued_total() == 0


def _yt(n):
    return f"https://www.youtube.com/watch?v=abcdefghi{n:02d}"


def test_youtube_links_run_one_at_a_time_and_say_why_they_wait(client, env):
    gate = Gate()
    a, b = _drama(), _drama()
    assert _start(client, a, url=_yt(1)).status_code == 200
    assert _start(client, b, url=_yt(2)).status_code == 200
    _until(lambda: len(gate.starts) == 1)
    _until(lambda: "YouTube videos download one at a time" in (_message(b) or ""))
    time.sleep(0.2)
    assert len(gate.starts) == 1
    gate.open()
    for did in (a, b):
        assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"


def test_a_waiting_youtube_link_does_not_hold_other_sites_back(client, env):
    gate = Gate()
    a, b, c = _drama(), _drama(), _drama()
    assert _start(client, a, url=_yt(1)).status_code == 200
    assert _start(client, b, url=_yt(2)).status_code == 200    # waits for a
    assert _start(client, c, url=_link(3)).status_code == 200  # another site: starts at once
    _until(lambda: {call for _, call in gate.starts} >= {_yt(1), _link(3)})
    assert _yt(2) not in {call for _, call in gate.starts}
    gate.open()
    for did in (a, b, c):
        assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"


def test_the_next_youtube_link_waits_for_the_pause_after_the_last_one_ended(client, env, monkeypatch):
    now = [svc._clock() + 1000.0]
    monkeypatch.setattr(svc, "_clock", lambda: now[0])
    monkeypatch.setattr(svc, "YOUTUBE_PAUSE_SECONDS", 120.0)
    a, b = _drama(), _drama()
    assert _run(client, a, url=_yt(1))["status"] == "done"     # nothing before it: starts right away
    assert _start(client, b, url=_yt(2)).status_code == 200
    _until(lambda: "pause" in (_message(b) or ""))
    time.sleep(0.7)
    assert _yt(2) not in FakeYDL.calls
    now[0] += 121
    assert wait_for_job(f"urlmedia_{b}", missing_ok=True)["status"] == "done"
    assert _yt(2) in FakeYDL.calls


def test_only_youtube_addresses_count_as_youtube():
    assert svc._is_youtube("https://www.youtube.com/watch?v=x") and svc._is_youtube("https://youtu.be/x")
    assert svc._is_youtube("https://m.youtube.com/watch?v=x")
    assert not svc._is_youtube("https://notyoutube.com/x") and not svc._is_youtube("https://video.example/youtube.com")


class _TakesRecorded(set):
    """The slot set, noting when each job took its slot: the spacing is kept
    between slot takes, and what a job does after (the URL recheck, reaching
    yt-dlp) takes a varying time on a busy runner."""

    def __init__(self):
        super().__init__()
        self.takes = []

    def add(self, job_id):
        self.takes.append(svc._clock())
        super().add(job_id)


def test_starts_are_spaced_apart(client, env, monkeypatch):
    # The clock moves only when the test moves it: on the real clock a runner
    # that reached the second job late found the spacing already over, and it
    # never showed as queued.
    now = [svc._clock() + 100.0]
    monkeypatch.setattr(svc, "_clock", lambda: now[0])
    monkeypatch.setattr(svc, "START_SPACING_SECONDS", 0.5)
    running = _TakesRecorded()
    monkeypatch.setattr(svc, "_running", running)
    gate = Gate()
    a, b = _drama(), _drama()
    assert _start(client, a, url=_link(1)).status_code == 200
    assert _start(client, b, url=_link(2)).status_code == 200
    _until(lambda: len(gate.starts) == 1)
    _until(lambda: _message(b) == "Queued: 1st in line")
    now[0] += 0.4
    time.sleep(0.6)  # longer than one wait in the queue loop
    assert len(running.takes) == 1
    now[0] += 0.1
    _until(lambda: len(gate.starts) == 2)
    assert running.takes[1] - running.takes[0] == pytest.approx(0.5)
    gate.open()
    assert wait_for_job(f"urlmedia_{b}", missing_ok=True)["status"] == "done"


def test_cancelling_a_queued_download_never_starts_it_and_moves_the_line_up(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_PARALLEL_DOWNLOADS", 1)
    gate = Gate()
    a, b, c = _drama(), _drama(), _drama()
    for n, did in enumerate((a, b, c)):
        assert _start(client, did, url=_link(n)).status_code == 200
    _until(lambda: _message(c) == "Queued: 2nd in line")
    r = client.post(f"/api/jobs/urlmedia_{b}/cancel")
    assert r.status_code == 200, r.text
    assert wait_for_job(f"urlmedia_{b}", missing_ok=True)["status"] == "cancelled"
    _until(lambda: _message(c) == "Queued: 1st in line")
    gate.open()
    assert wait_for_job(f"urlmedia_{c}", missing_ok=True)["status"] == "done"
    assert _link(1) not in FakeYDL.calls
    assert wait_for_job(f"urlmedia_{a}", missing_ok=True)["status"] == "done"


def test_a_failed_download_does_not_block_the_line(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_PARALLEL_DOWNLOADS", 1)
    real = FakeYDL.extract_info
    seen = []

    def flaky(self, url, download=True):
        seen.append(url)
        if len(seen) == 1:
            raise RuntimeError("ERROR: [youtube] abc: Private video. Sign in if you have been granted access")
        return real(self, url, download)
    monkeypatch.setattr(FakeYDL, "extract_info", flaky)
    a, b = _drama(), _drama()
    assert _start(client, a, url=_link(1)).status_code == 200
    assert _start(client, b, url=_link(2)).status_code == 200
    assert wait_for_job(f"urlmedia_{a}", missing_ok=True)["status"] == "error"
    assert wait_for_job(f"urlmedia_{b}", missing_ok=True)["status"] == "done"


def test_the_same_title_cannot_queue_twice_but_another_title_can(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_PARALLEL_DOWNLOADS", 1)
    gate = Gate()
    a, b = _drama(), _drama()
    assert _start(client, a, url=_link(1)).status_code == 200
    assert _start(client, b, url=_link(2)).status_code == 200
    assert _start(client, b, url=_link(3)).status_code == 409
    gate.open()
    wait_for_job(f"urlmedia_{a}", missing_ok=True)
    wait_for_job(f"urlmedia_{b}", missing_ok=True)


def test_the_queue_has_a_size_limit(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_PARALLEL_DOWNLOADS", 1)
    monkeypatch.setattr(svc, "MAX_QUEUED_DOWNLOADS", 2)
    gate = Gate()
    ids = [_drama() for _ in range(3)]
    assert _start(client, ids[0], url=_link(0)).status_code == 200
    assert _start(client, ids[1], url=_link(1)).status_code == 200
    assert _start(client, ids[2], url=_link(2)).status_code == 409
    gate.open()
    for did in ids[:2]:
        wait_for_job(f"urlmedia_{did}", missing_ok=True)


def test_a_queued_download_fails_with_the_busy_text_when_its_title_got_a_job(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_PARALLEL_DOWNLOADS", 1)
    gate = Gate()
    a, b = _drama(), _drama()
    assert _start(client, a, url=_link(1)).status_code == 200
    assert _start(client, b, url=_link(2)).status_code == 200
    # b's own download counts as its job; this stands in for a job that begins after it queued.
    other = threading.Event()
    job_launch.start_job(f"translate_{b}", lambda: other.wait(10))
    try:
        gate.open()
        st = wait_for_job(f"urlmedia_{b}", missing_ok=True)
        assert st["status"] == "error" and st["error"].endswith(svc._BUSY)
        assert _link(2) not in FakeYDL.calls
    finally:
        other.set()
        wait_for_job(f"translate_{b}", missing_ok=True)
        background_jobs.clear_job(f"translate_{b}")


def test_a_queued_download_rechecks_replace_confirmation_at_start(client, env, monkeypatch):
    monkeypatch.setattr(svc, "MAX_PARALLEL_DOWNLOADS", 1)
    gate = Gate()
    a, b = _drama(), _drama()
    assert _start(client, a, url=_link(1)).status_code == 200
    assert _start(client, b, url=_link(2)).status_code == 200
    monkeypatch.setattr(media_upload_service, "has_media", lambda drama, did: did == b)
    gate.open()
    st = wait_for_job(f"urlmedia_{b}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._NOW_BUSY)


def test_the_free_disk_floor_counts_the_downloads_already_running(client, env, monkeypatch):
    gate = Gate()
    monkeypatch.setattr(svc.shutil, "disk_usage", lambda path: types.SimpleNamespace(
        total=10**13, used=0, free=int(svc.MIN_FREE_BYTES * 1.5)))
    a, b = _drama(), _drama()
    assert _start(client, a, url=_link(1)).status_code == 200
    _until(lambda: len(gate.starts) == 1)
    assert _start(client, b, url=_link(2)).status_code == 200
    st = wait_for_job(f"urlmedia_{b}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._NO_ROOM)
    assert FakeYDL.calls == [_link(1)]
    gate.open()
    assert wait_for_job(f"urlmedia_{a}", missing_ok=True)["status"] == "done"


@pytest.mark.parametrize("n, word", [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (11, "11th"),
                                     (12, "12th"), (21, "21st"), (22, "22nd")])
def test_ordinals(n, word):
    assert svc._ordinal(n) == word


# ---- long videos and parts ------------------------------------------------------

LONG = 7 * 3600 + 42 * 60
FORMATS = [{"vcodec": "avc1", "tbr": 2000}, {"vcodec": "none", "abr": 128, "tbr": 128}]


def test_a_refused_long_video_says_its_length_the_size_and_the_options(client, env):
    FakeYDL.script = {"duration": LONG, "formats": FORMATS}
    did = _drama()
    st = _run(client, did, audio_only=False)
    assert st["status"] == "error"
    assert "7 h 42 m; the limit is 6 h" in st["error"] and "GB of free disk" in st["error"]
    assert "only part of it, or all of it anyway" in st["error"]
    assert st["result"] == {"kind": "url_media", "failed_reason": "too_long"}


def test_download_anyway_raises_the_cap_for_that_download_only(client, env):
    FakeYDL.script = {"duration": LONG, "formats": FORMATS}
    did = _drama()
    st = _run(client, did, allow_long=True)
    assert st["status"] == "done", st
    background_jobs.clear_job(f"urlmedia_{did}")
    other = _drama()
    assert _run(client, other)["status"] == "error"   # the next one is capped again


def test_even_download_anyway_stops_at_twelve_hours(client, env):
    FakeYDL.script = {"duration": 13 * 3600, "formats": FORMATS}
    did = _drama()
    st = _run(client, did, allow_long=True)
    assert st["status"] == "error" and "13 h; the limit is 12 h" in st["error"]
    assert "Download only part" in st["error"] and "anyway" not in st["error"]
    assert st["result"]["failed_reason"] == "too_long_max"


def test_download_anyway_checks_free_disk_against_the_estimate_first(client, env, monkeypatch):
    FakeYDL.script = {"duration": LONG, "formats": FORMATS}
    monkeypatch.setattr(svc.shutil, "disk_usage", lambda path: types.SimpleNamespace(
        total=10**13, used=0, free=svc.MIN_FREE_BYTES * 3))
    did = _drama()
    st = _run(client, did, audio_only=False, allow_long=True)
    assert st["status"] == "error" and st["error"].endswith(svc._NO_ROOM)
    assert env.writes == []
    _no_tmp(did)


def test_a_part_downloads_only_that_section_with_a_fast_copy_by_default(client, env):
    FakeYDL.script = {"duration": 3 * 3600}
    did = _drama()
    st = _run(client, did, audio_only=False, part_start="1:00:00", part_end="1:30:00")
    assert st["status"] == "done", st
    opts = FakeYDL.last_opts
    assert opts["download_ranges"] == ("ranges", [(3600, 5400)])
    assert opts["force_keyframes_at_cuts"] is False
    assert opts["format"].startswith("bestvideo[vcodec^=avc1]")


def test_exact_cuts_is_opt_in_and_allows_the_longer_wall_clock(client, env, monkeypatch):
    seen = []
    real = ytdlp_child.run_download
    monkeypatch.setattr(ytdlp_child, "run_download",
                        lambda tmp, spec, timeout, cancel, on_start=None: (seen.append(timeout), real(tmp, spec, timeout, cancel))[1])
    did = _drama()
    st = _run(client, did, audio_only=False, part_start="0:10", part_end="0:40", exact_cuts=True)
    assert st["status"] == "done", st
    assert FakeYDL.last_opts["force_keyframes_at_cuts"] is True
    assert "avc1" not in FakeYDL.last_opts.get("format", "")
    assert seen == [svc.MAX_WALL_SECONDS_LONG]


def test_a_part_of_a_long_video_is_measured_by_the_part(client, env):
    FakeYDL.script = {"duration": 10 * 3600}
    did = _drama()
    assert _run(client, did, part_start="2:00:00", part_end="3:00:00")["status"] == "done"
    background_jobs.clear_job(f"urlmedia_{did}")
    other = _drama()
    st = _run(client, other, part_start="0:00:00")   # to the end: 10 h
    assert st["status"] == "error" and "This part is 10 h; the limit is 6 h" in st["error"]


def test_a_part_starting_after_the_video_ends_says_how_long_the_video_is(client, env):
    FakeYDL.script = {"duration": 3600}
    did = _drama()
    st = _run(client, did, part_start="2:00:00")
    assert st["status"] == "error" and "which is 1 h long" in st["error"]


@pytest.mark.parametrize("body", [
    {"part_start": "abc"}, {"part_start": "1:75:00"}, {"part_start": "5", "part_end": "5"},
    {"part_start": "10:00", "part_end": "5:00"}, {"part_start": "0:00", "part_end": "13:00:01"},
    {"exact_cuts": True}, {"part_start": "x" * 13},
])
def test_bad_part_times_are_refused_before_anything_starts(client, env, body):
    did = _drama()
    r = _start(client, did, **body)
    assert r.status_code == 422, r.text
    assert background_jobs.get_status(f"urlmedia_{did}") is None


def test_a_part_of_a_direct_file_link_is_refused(client, env):
    did = _drama()
    r = _start(client, did, url="https://cdn.example/a.mp3", part_start="1:00")
    assert r.status_code == 422


def test_parse_clock():
    assert svc.parse_clock("1:02:30", "start") == 3750
    assert svc.parse_clock("2:30", "start") == 150
    assert svc.parse_clock("45", "start") == 45
    assert svc.parse_clock("  ", "start") is None and svc.parse_clock(None, "end") is None


# ---- DNS-blocked ----------------------------------------------------------------

def test_a_blocked_video_server_says_so_and_never_shows_the_link(client, env, monkeypatch):
    raw = ("ERROR: unable to download video data: <urllib3.connection.HTTPSConnection object>: "
           "Failed to resolve 'rr3---sn-abc.googlevideo.com' ([Errno -3] Temporary failure in "
           "name resolution) https://rr3---sn-abc.googlevideo.com/videoplayback?expire=1&ip=203.0.113.7"
           f"&sig={SECRET}")

    def boom(self, url, download=True):
        raise RuntimeError(raw)
    monkeypatch.setattr(FakeYDL, "extract_info", boom)
    did = _drama()
    st = _run(client, did)
    assert st["status"] == "error" and st["error"].endswith(svc._DNS_BLOCKED)
    assert "Pi-hole" in st["error"] and "googlevideo.com" in st["error"]
    assert "203.0.113.7" not in st["error"] and SECRET not in st["error"] and "videoplayback" not in st["error"]


def test_another_host_that_does_not_resolve_gets_the_general_sentence():
    reason = svc._failure_reason(_caused_by("[Errno -2] Name or service not known: cdn.other.example"))
    assert reason == svc._DNS_BLOCKED_OTHER and "other.example" not in reason


# ---- review fixes: parts need no cookies, idle disk floor, narrow long clock ----------

def test_a_part_starts_without_the_login_even_while_cookie_login_is_on(client, env, monkeypatch):
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": "firefox", "cookies_file": None})
    did = _drama()
    assert _run(client, did, part_start="0:00:01")["status"] == "done"
    assert "cookiesfrombrowser" not in FakeYDL.last_opts


def test_a_part_that_needs_the_login_says_it_cannot_use_it(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True, part_start="0:00:01", part_end="0:00:09")
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._PART_NO_LOGIN)
    assert {t["login"] for t in tries} == {False}


@pytest.mark.parametrize("saved", [True, False])
def test_the_saved_cookie_login_is_used_only_when_asked(client, env, monkeypatch, saved):
    """One-click translate from another device passes use_saved_cookies=False: the login is the PC owner's."""
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": "firefox", "cookies_file": None})
    did = _drama()
    svc.start_url_download(did, URL, True, use_saved_cookies=saved)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    # Even at the PC the login is held back until the site refuses without it.
    assert "cookiesfrombrowser" not in FakeYDL.last_opts


def test_a_section_with_no_progress_events_still_stops_at_the_floor(client, env, monkeypatch):
    FakeYDL.script = {"duration": 3 * 3600, "events": []}
    calls = []

    def usage(path):
        calls.append(path)
        return types.SimpleNamespace(total=10**13, used=0,
                                     free=10**13 if len(calls) == 1 else svc.MIN_FREE_BYTES - 1)
    monkeypatch.setattr(svc.shutil, "disk_usage", usage)
    did = _drama()
    st = _run(client, did, audio_only=False, part_start="0:10", part_end="0:40")
    assert st["status"] == "error" and "drive is almost full" in st["error"]
    assert env.writes == []
    _no_tmp(did)


def test_the_size_cap_counts_every_file_in_the_download_folder(tmp_path):
    clock = FakeClock()
    watch = svc._SpaceWatch(str(tmp_path), clock=clock, cap=100)
    (tmp_path / "a.part").write_bytes(b"x" * 60)
    assert not watch.over_cap()
    (tmp_path / "b.part").write_bytes(b"x" * 60)
    assert not watch.over_cap()   # polled again only after SPACE_CHECK_SECONDS
    clock.now += svc.SPACE_CHECK_SECONDS + 1
    assert watch.over_cap()
    assert not svc._SpaceWatch(str(tmp_path), clock=FakeClock(), cap=None).over_cap()


def test_the_limits_follow_the_starters_role_when_the_download_runs(env, monkeypatch):
    monkeypatch.setattr(media_upload_service, "max_upload_bytes", lambda: 10_000)
    monkeypatch.setattr(media_upload_service, "member_upload_bytes", lambda: 100)
    u, _ = _away("role@example.com")
    assert svc._starter_limits(u["id"]) == (100, 100 * svc.FOLDER_ALLOWANCE)
    assert svc._starter_limits(None) == (10_000, None)
    assert svc._starter_limits(10**6) == (100, 100 * svc.FOLDER_ALLOWANCE)   # a deleted starter is a member
    auth_service.grant_admin_local("role@example.com")
    assert svc._starter_limits(u["id"]) == (10_000, None)


def test_a_members_video_site_download_stops_at_their_limit_but_an_admins_has_none(env, monkeypatch):
    monkeypatch.setattr(media_upload_service, "member_upload_bytes", lambda: 100)
    monkeypatch.setattr(svc._SpaceWatch, "over_cap", lambda self: self.cap == 100 * svc.FOLDER_ALLOWANCE)
    u, h = _away("cap@example.com", "media.import_url")
    mine = _drama(owner_user_id=u["id"])
    r = _remote().post(f"/api/media/dramas/{mine}/download-url", json={"url": URL, "audio_only": True}, headers=h)
    assert r.status_code == 200, r.text
    st = wait_for_job(f"urlmedia_{mine}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._TOO_LARGE)
    admin = _drama()
    svc.start_url_download(admin, URL, True, principal=api_auth.local_owner_principal())
    done = wait_for_job(f"urlmedia_{admin}", missing_ok=True)
    assert done["status"] == "done", done


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_the_wall_clock_is_long_only_for_real_long_work():
    clock = FakeClock()
    normal = svc._WallClock(extended=False, may_extend=False, clock=clock)
    assert normal.allowed == svc.MAX_WALL_SECONDS
    clock.now = svc.MAX_WALL_SECONDS + 1
    assert normal.expired()
    # "Download anyway" may extend, but only once the child reports a clip past the cap.
    clock = FakeClock()
    maybe = svc._WallClock(extended=False, may_extend=True, clock=clock)
    assert maybe.allowed == svc.MAX_WALL_SECONDS
    clock.now = svc.MAX_WALL_SECONDS + 1
    assert maybe.expired()
    maybe.extend()
    assert not maybe.expired() and maybe.allowed == svc.MAX_WALL_SECONDS_LONG


def test_a_download_still_receiving_bytes_outlives_the_normal_limit_until_it_stalls():
    clock = FakeClock()
    wall = svc._WallClock(extended=False, may_extend=False, clock=clock)
    clock.now = svc.MAX_WALL_SECONDS - 1
    wall.note_bytes(1000)
    clock.now = svc.MAX_WALL_SECONDS + 3000
    wall.note_bytes(2000)                     # same percent, more bytes
    assert not wall.expired()
    clock.now += svc.STALL_SECONDS + 1        # nothing since
    assert wall.expired() and svc._too_slow(wall) == svc._STALLED


def test_joining_and_extracting_after_the_download_is_not_a_stall():
    clock = FakeClock()
    wall = svc._WallClock(extended=False, may_extend=False, clock=clock)
    wall.note_bytes(5)
    clock.now = svc.MAX_WALL_SECONDS + 1
    wall.note_finished()
    clock.now += 3 * svc.STALL_SECONDS
    assert not wall.expired()
    clock.now = svc.MAX_WALL_SECONDS_LONG + 1   # the hard cap still applies
    assert wall.expired() and "12 hours" in svc._too_slow(wall)


def test_a_download_that_never_reports_bytes_stops_at_the_normal_limit():
    clock = FakeClock()
    wall = svc._WallClock(extended=False, may_extend=False, clock=clock)
    clock.now = svc.MAX_WALL_SECONDS + 1
    assert wall.expired() and svc._too_slow(wall) == svc._TOO_SLOW


def test_the_child_gets_the_hard_cap_for_every_request(client, env, monkeypatch):
    seen = []
    real = ytdlp_child.run_download
    monkeypatch.setattr(ytdlp_child, "run_download",
                        lambda tmp, spec, timeout, cancel, on_start=None: (seen.append(timeout), real(tmp, spec, timeout, cancel))[1])
    did = _drama()
    FakeYDL.script = {"duration": 3600}
    assert _run(client, did, audio_only=False)["status"] == "done"
    assert seen == [svc.MAX_WALL_SECONDS_LONG]


def test_a_clip_past_the_normal_cap_extends_the_wall_clock(client, env, monkeypatch):
    extended = []
    real = svc._WallClock.extend
    monkeypatch.setattr(svc._WallClock, "extend", lambda self: (extended.append(1), real(self))[1])
    FakeYDL.script = {"duration": 7 * 3600, "formats": FORMATS}
    did = _drama()
    assert _run(client, did, allow_long=True)["status"] == "done"
    assert extended == [1]
    background_jobs.clear_job(f"urlmedia_{did}")
    extended.clear()
    FakeYDL.script = {"duration": 600}
    other = _drama()
    assert _run(client, other, allow_long=True)["status"] == "done"
    assert extended == []   # asked for "anyway" on a short video: still the normal clock


# --- video quality ---------------------------------------------------------------

def test_video_quality_sorts_by_the_chosen_height_and_default_is_the_best(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False, max_height=720)["status"] == "done"
    assert FakeYDL.last_opts["format_sort"] == ["res:720"]
    background_jobs.clear_job(f"urlmedia_{did}")
    other = _drama()
    assert _run(client, other, audio_only=False)["status"] == "done"
    assert "format_sort" not in FakeYDL.last_opts


def test_video_quality_means_nothing_for_audio_only(client, env):
    did = _drama()
    assert _run(client, did, audio_only=True, max_height=480)["status"] == "done"
    assert "format_sort" not in FakeYDL.last_opts


@pytest.mark.parametrize("bad", [500, 0, "720", True])
def test_an_unknown_video_quality_is_refused_before_anything_starts(client, env, bad):
    r = _start(client, _drama(), audio_only=False, max_height=bad)
    assert r.status_code == 422 and FakeYDL.calls == []


# --- downloading the same link again ---------------------------------------------

def _kept_media(did):
    kept = os.path.join(db.drama_dir(did), "kept_media")
    return sorted(os.listdir(kept)) if os.path.isdir(kept) else []


def _again(client, did, url=URL, **body):
    background_jobs.clear_job(f"urlmedia_{did}")
    r = client.post(f"/api/media/dramas/{did}/download-url",
                    json={"url": url, "audio_only": False, "confirm_replace_audio": True, **body})
    assert r.status_code == 200, r.text
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done", st
    return db.get_drama(did)


def test_the_same_link_again_replaces_its_earlier_download_without_keeping_it(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    first = db.get_drama(did)
    after = _again(client, did, max_height=480)
    folder = db.drama_dir(did)
    assert os.path.isfile(os.path.join(folder, after["source_video_filename"]))
    assert os.path.isfile(os.path.join(folder, after["audio_filename"]))
    for old in (first["source_video_filename"], first["audio_filename"]):
        assert old not in (after["source_video_filename"], after["audio_filename"])
        assert not os.path.exists(os.path.join(folder, old))
    assert _kept_media(did) == []
    # And a third time: the record follows the files now in place.
    _again(client, did)
    assert _kept_media(did) == []


def test_audio_only_from_the_same_link_keeps_the_video(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    first = db.get_drama(did)
    with open(os.path.join(db.drama_dir(did), first["source_video_filename"]), "rb") as f:
        video = f.read()
    after = _again(client, did, audio_only=True)
    assert after["source_video_filename"] is None and after["audio_filename"] != first["audio_filename"]
    kept = os.path.join(db.drama_dir(did), "kept_media")
    assert [open(os.path.join(kept, n), "rb").read() for n in _kept_media(did)] == [video]


def test_a_download_reaches_a_title_folder_on_another_drive(client, env, monkeypatch):
    """`library/dramas` can be a link to another drive, and a file can't be renamed across drives."""
    did = _drama()

    def same_drive_only(move):
        def moved(src, dst, *args, **kwargs):
            if len({os.path.realpath(p).startswith(os.path.realpath(db.DRAMAS_DIR)) for p in (src, dst)}) > 1:
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return move(src, dst, *args, **kwargs)
        return moved
    for name in ("link", "rename", "replace"):
        monkeypatch.setattr(os, name, same_drive_only(getattr(os, name)))
    st = _run(client, did, audio_only=False)
    assert st["status"] == "done", st
    drama, folder = db.get_drama(did), db.drama_dir(did)
    assert all(os.path.getsize(os.path.join(folder, drama[f])) for f in ("source_video_filename", "audio_filename"))
    assert not [n for n in os.listdir(folder) if n.startswith(".part-")]


def test_the_download_record_never_holds_the_link_itself(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    with open(os.path.join(db.drama_dir(did), ".media_origin.json"), encoding="utf-8") as f:
        text = f.read()
    assert SECRET not in text and "video.example" not in text


def test_a_different_link_keeps_the_media_it_replaces(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    _again(client, did, url=URL + "-other")
    assert len(_kept_media(did)) == 2


def test_an_upload_made_after_a_link_download_is_kept_when_that_link_is_downloaded_again(client, env):
    # The title's link still names the first download, but the file there now is the owner's.
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    background_jobs.clear_job(f"urlmedia_{did}")
    r = client.post(f"/api/media/dramas/{did}/upload", files={"file": ("mine.mp3", b"my own copy")},
                    data={"confirm_replace_audio": "true"})
    assert r.status_code == 200, r.text
    mine = db.get_drama(did)["audio_filename"]
    before = len(_kept_media(did))
    _again(client, did)
    kept = os.path.join(db.drama_dir(did), "kept_media")
    assert len(_kept_media(did)) == before + 1
    assert any(open(os.path.join(kept, n), "rb").read() == b"my own copy" for n in _kept_media(did))
    assert not os.path.exists(os.path.join(db.drama_dir(did), mine))


def test_a_link_typed_into_the_title_does_not_make_its_media_replaceable(client, env):
    did = _drama()
    with open(os.path.join(db.drama_dir(did), "source.mp4"), "wb") as f:
        f.write(b"my own upload")
    db.update_drama(did, source_video_filename="source.mp4", source_url=URL, source_url_full=URL)
    _again(client, did)
    kept = os.path.join(db.drama_dir(did), "kept_media")
    assert [open(os.path.join(kept, n), "rb").read() for n in _kept_media(did)] == [b"my own upload"]


def test_a_downloaded_file_changed_since_is_kept(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    video = os.path.join(db.drama_dir(did), db.get_drama(did)["source_video_filename"])
    with open(video, "wb") as f:
        f.write(b"swapped by hand for a better copy")
    _again(client, did)
    kept = os.path.join(db.drama_dir(did), "kept_media")
    assert any(open(os.path.join(kept, n), "rb").read() == b"swapped by hand for a better copy"
               for n in _kept_media(did))


def test_a_part_download_is_never_replaced_without_keeping_it(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False, part_start="0:10", part_end="0:40")["status"] == "done"
    _again(client, did)
    assert len(_kept_media(did)) == 2


def test_the_same_link_again_still_keeps_the_old_files_of_a_title_that_keeps_originals(client, env):
    did = _drama()
    assert _run(client, did, audio_only=False)["status"] == "done"
    db.update_drama(did, keep_original=1)
    _again(client, did)
    assert len(_kept_media(did)) == 2


def test_a_link_download_offers_the_site_thumbnail_before_installing(client, env, monkeypatch):
    from services import cover_art_service
    seen = []
    monkeypatch.setattr(cover_art_service, "use_site_thumbnail", lambda did, path: seen.append((did, path)))
    did = _drama()
    assert _run(client, did)["status"] == "done"
    assert [d for d, _ in seen] == [did]
    assert os.path.basename(seen[0][1]) == ytdlp_child.THUMBNAIL_NAME


def test_a_failed_install_takes_back_the_cover_this_download_made(client, env, monkeypatch):
    from services import cover_art_service, media_upload_service
    did = _drama()
    monkeypatch.setattr(cover_art_service, "use_site_thumbnail", lambda d, path: True)
    monkeypatch.setattr(cover_art_service, "cover_stamp", lambda d: ("cover.jpg", 1))
    removed = []
    monkeypatch.setattr(cover_art_service, "remove_cover", lambda d, only_if_stamp=None: removed.append(d))

    def failing_install(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(media_upload_service, "install_media", failing_install)
    st = _run(client, did)
    assert st["status"] == "error", st
    assert removed == [did]


def test_a_cover_the_download_did_not_make_survives_a_failed_install(client, env, monkeypatch):
    from services import cover_art_service, media_upload_service
    did = _drama()
    monkeypatch.setattr(cover_art_service, "use_site_thumbnail", lambda d, path: False)
    removed = []
    monkeypatch.setattr(cover_art_service, "remove_cover", lambda d, only_if_stamp=None: removed.append(d))
    monkeypatch.setattr(media_upload_service, "install_media",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
    assert _run(client, did)["status"] == "error"
    assert removed == []


# ---- download again at another quality, keeping the lines -------------------

def _with_lines(audio=b"old audio"):
    from core import Line
    did = _drama()
    ddir = db.drama_dir(did)
    with open(os.path.join(ddir, "audio.flac"), "wb") as f:
        f.write(audio)
    db.update_drama(did, audio_filename="audio.flac")
    db.save_lines(did, [Line(idx=0, start=0, end=2, zh="你好", en="Hello"),
                        Line(idx=1, start=3, end=5, zh="再见", en="Bye")])
    return did, _texts(did)


def _texts(did):
    return [(ln["zh"], ln["en"]) for ln in db.load_lines(did)]


def _lengths(monkeypatch, old, new):
    """ffprobe stand-in: the title's current file is `old` seconds, the download (still in
    the job's temp folder) `new`."""
    import media_inspect
    temp = os.path.realpath(storage.temp_root())
    monkeypatch.setattr(media_inspect, "duration_seconds", lambda path, timeout=30:
                        new if os.path.realpath(path).startswith(temp) else old)


def test_download_again_replaces_only_the_media_and_keeps_the_lines(client, env, monkeypatch):
    did, lines = _with_lines()
    _lengths(monkeypatch, 1420.0, 1420.4)
    st = _run(client, did, audio_only=False, keep_lines=True, max_height=720)
    assert st["status"] == "done", st
    assert st["message"] == "Downloaded again. The lines were kept."
    drama = db.get_drama(did)
    assert (drama["audio_filename"], drama["source_video_filename"]) == ("audio-2.flac", "source.mp4")
    assert _texts(did) == lines
    assert FakeYDL.last_opts["format_sort"] == ["res:720"]


def test_download_again_refuses_a_different_video_and_changes_nothing(client, env, monkeypatch):
    did, lines = _with_lines()
    _lengths(monkeypatch, 1420.0, 1500.0)
    st = _run(client, did, audio_only=False, keep_lines=True)
    assert st["status"] == "error"
    assert st["error"].endswith("This looks like a different video (25:00 vs 23:40), so the lines "
                                "were kept and the new file was not used.")
    drama = db.get_drama(did)
    assert (drama["audio_filename"], drama["source_video_filename"]) == ("audio.flac", None)
    assert _texts(did) == lines
    assert sorted(os.listdir(db.drama_dir(did))) == ["audio.flac"]
    _no_tmp(did)


def test_download_again_refuses_when_a_length_cannot_be_read(client, env, monkeypatch):
    import media_inspect
    did, lines = _with_lines()
    monkeypatch.setattr(media_inspect, "duration_seconds", lambda path, timeout=30: None)
    st = _run(client, did, keep_lines=True)
    assert st["status"] == "error" and st["error"].endswith(svc._UNMEASURED)
    assert db.get_drama(did)["audio_filename"] == "audio.flac"
    assert _texts(did) == lines


def test_download_again_uses_the_titles_own_link_when_none_is_given(client, env, monkeypatch):
    did, _ = _with_lines()
    _lengths(monkeypatch, 60.0, 60.0)
    db.update_drama(did, source_url="https://video.example/watch", source_url_full=URL)
    st = _run(client, did, url="", keep_lines=True)
    assert st["status"] == "done", st
    assert FakeYDL.calls and FakeYDL.calls[-1] == URL


def test_download_again_refusals(client, env):
    empty = _drama()
    r = _start(client, empty, keep_lines=True)
    assert r.status_code == 422 and r.json()["error"]["message"] == svc._NOTHING_TO_REDOWNLOAD
    did, _ = _with_lines()
    r = _start(client, did, url="", keep_lines=True)
    assert r.status_code == 422 and r.json()["error"]["message"] == svc._NO_LINK_TO_REDOWNLOAD
    r = _start(client, did, keep_lines=True, audio_only=False, part_start="0:10")
    assert r.status_code == 422 and r.json()["error"]["message"] == svc._REDOWNLOAD_PART
    # Without keep_lines an empty link is refused as before.
    assert _start(client, did, url="", confirm_replace_audio=True).status_code == 422
    assert FakeYDL.calls == []


def test_a_caption_failure_does_not_fail_the_download(client, env):
    did = _drama(source_language="zh")
    real = FakeYDL.extract_info

    def extract(self, url, download=True):
        if self.opts.get("writesubtitles"):
            raise RuntimeError("Unable to download video subtitles for 'zh': HTTP Error 429")
        return real(self, url, download=download)
    FakeYDL.extract_info = extract
    try:
        st = _run(client, did)
    finally:
        FakeYDL.extract_info = real
    assert st["status"] == "done", st
    assert "writesubtitles" not in FakeYDL.last_opts


def test_new_media_without_captions_drops_the_old_ones(client, env):
    FakeYDL.script = {"captions": {"zh": _VTT}}
    did = _drama(source_language="zh")
    assert _run(client, did)["status"] == "done"
    assert _has_captions(did)
    FakeYDL.script = {}
    assert _run(client, did, confirm_replace_audio=True)["status"] == "done"
    assert not _has_captions(did)


YOUTUBE = "https://www.youtube.com/watch?v=abc123XYZ_-"
SAVED = {"cookies_browser": None, "cookies_file": "cookies.txt"}


def _bot_check_without_login(monkeypatch, availability="public", extractor="Youtube"):
    """Refuses as a bot check unless the saved login is passed; yields what each try was given."""
    tries = []
    real = FakeYDL.extract_info

    def refuse(self, url, download=True):
        tries.append({"login": bool(self.opts.get("cookiefile")), "url": url})
        if not self.opts.get("cookiefile"):
            raise RuntimeError(f"ERROR: [youtube] {svc._youtube_video_id(url) or 'abc123'}: "
                               "Sign in to confirm you're not a bot.")
        tries[-1]["url"] = url
        FakeYDL.script.update(extractor_key=extractor, **({"availability": availability} if availability else {}))
        return real(self, url, download)
    monkeypatch.setattr(FakeYDL, "extract_info", refuse)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    return tries


def _away_download(did, url=YOUTUBE, signed_in=True, **kw):
    svc.start_url_download(did, url, True, use_saved_cookies=False, login_after_bot_check=signed_in, **kw)
    return wait_for_job(f"urlmedia_{did}", missing_ok=True)


def test_an_away_download_tries_the_saved_login_for_a_public_video_after_a_bot_check(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "done", st
    assert [t["login"] for t in tries] == [False, True]
    assert FakeYDL.last_opts["cookiefile"] == "cookies.txt"


@pytest.mark.parametrize("availability", ["private", "subscriber_only", "premium_only", "needs_auth", None, "new_value"])
def test_an_away_download_with_the_login_refuses_anything_not_known_to_be_public(client, env, monkeypatch, availability):
    _bot_check_without_login(monkeypatch, availability)
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "error" and st["error"].endswith(svc._REFUSALS["not_public"])
    _no_tmp(did)


def test_the_login_run_refuses_an_extractor_other_than_youtube(client, env, monkeypatch):
    _bot_check_without_login(monkeypatch, "public", extractor="Vimeo")
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "error" and st["error"].endswith(svc._REFUSALS["not_public"])


def test_the_login_run_asks_for_the_canonical_address_and_only_the_youtube_extractor(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    _away_download(did, url="https://m.youtube.com/watch?v=abcdefghijk&list=PLx&t=5#frag")
    assert tries[0]["url"].startswith("https://m.youtube.com/watch")
    assert tries[1]["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert FakeYDL.last_opts["allowed_extractors"] == ["youtube"]


@pytest.mark.parametrize("url,video_id", [
    ("https://youtu.be/abcdefghijk?si=x", "abcdefghijk"), ("https://www.youtube.com/watch?v=abcdefghijk", "abcdefghijk"),
    ("https://www.youtube.com/shorts/abcdefghijk", "abcdefghijk"), ("https://www.youtube.com/live/abcdefghijk", "abcdefghijk"),
    ("https://www.youtube.com/embed/abcdefghijk", "abcdefghijk"),
    ("https://consent.youtube.com/m?continue=https%3A%2F%2Fother.example%2Fv", None),
    ("https://www.youtube.com/watch?v=short", None), ("https://www.youtube.com/playlist?list=PLabcdefghijk", None),
    ("https://youtube.com.evil.example/watch?v=abcdefghijk", None), ("https://evilyoutube.com/watch?v=abcdefghijk", None),
    ("https://www.youtube.com/@channel", None), ("https://www.youtube.com/watch", None)])
def test_only_a_plain_youtube_video_link_gives_a_video_id(url, video_id):
    assert svc._youtube_video_id(url) == video_id


def test_a_consent_address_is_not_retried_with_the_login(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    st = _away_download(did, url="https://consent.youtube.com/m?continue=https%3A%2F%2Fother.example%2Fv")
    assert st["status"] == "error" and {t["login"] for t in tries} == {False}


def test_the_login_is_not_lent_to_an_ffmpeg_fetch(client, env, monkeypatch):
    spec = {"hls_ffmpeg": True}
    assert not svc._login_retry_wanted(
        YOUTUBE, spec, {"error": "Sign in to confirm you're not a bot"}, {}, {"out_of_space": False, "too_slow": False},
        "urlmedia_1", {"login_after_bot_check": True}, {})


def test_a_refusal_after_the_login_run_keeps_no_yt_dlp_text_in_the_details(client, env, monkeypatch):
    _bot_check_without_login(monkeypatch, "private")
    did = _drama()
    st = _away_download(did)
    assert "error_detail" not in (st.get("result") or {})


def test_a_private_video_error_from_the_login_run_reads_the_same_as_a_refusal(client, env, monkeypatch):
    def refuse(self, url, download=True):
        if not self.opts.get("cookiefile"):
            raise RuntimeError("ERROR: [youtube] abc123: Sign in to confirm you're not a bot.")
        raise RuntimeError("ERROR: [youtube] abc123: Private video. Sign in if you've been granted access")
    monkeypatch.setattr(FakeYDL, "extract_info", refuse)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "error" and st["error"].endswith(svc._REFUSALS["not_public"])


def test_an_unlisted_video_is_still_downloaded_with_the_login(client, env, monkeypatch):
    _bot_check_without_login(monkeypatch, "unlisted")
    did = _drama()
    assert _away_download(did)["status"] == "done"


@pytest.mark.parametrize("why,kwargs", [
    ("not an account", {"signed_in": False}),
    ("not YouTube", {"url": "https://video.example/watch?v=abc123"}),
    ("a part", {"part_start": "0:00:01"})])
def test_the_saved_login_is_not_lent_when_it_does_not_qualify(client, env, monkeypatch, why, kwargs):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    st = _away_download(did, **kwargs)
    assert st["status"] == "error" and [t["login"] for t in tries] == [False] * len(tries), why


def test_an_away_download_never_retries_with_the_login_when_nothing_is_saved(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings",
                        lambda: {"cookies_browser": None, "cookies_file": None})
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "error" and {t["login"] for t in tries} == {False}


def test_a_download_at_the_pc_starts_without_the_login_and_uses_it_once_after_a_bot_check(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch, "private")
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True, login_after_bot_check=True)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    # Not limited to public videos, and the address is the one given.
    assert st["status"] == "done" and [t["login"] for t in tries] == [False, True]
    assert tries[1]["url"] == YOUTUBE


def test_a_download_at_the_pc_that_needs_no_login_never_sends_it(client, env, monkeypatch):
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    assert "cookiefile" not in FakeYDL.last_opts


@pytest.mark.parametrize("message", [
    "ERROR: [youtube] abc: Join this channel to get access to members-only content",
    "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some users.",
    "ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video"])
def test_a_video_that_needs_an_account_gets_the_one_login_retry_at_the_pc(client, env, monkeypatch, message):
    tries = []
    real = FakeYDL.extract_info

    def refuse(self, url, download=True):
        tries.append(bool(self.opts.get("cookiefile")))
        if not self.opts.get("cookiefile"):
            raise RuntimeError(message)
        return real(self, url, download)
    monkeypatch.setattr(FakeYDL, "extract_info", refuse)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    assert tries == [False, True]


@pytest.mark.parametrize("message", [
    "ERROR: [youtube] abc: The uploader has not made this video available in your country",
    "ERROR: [youtube] abc: HTTP Error 429: Too Many Requests",
    "ERROR: [youtube] abc: Video unavailable. This video has been removed"])
def test_a_refusal_the_login_cannot_fix_does_not_spend_the_login(client, env, monkeypatch, message):
    tries = []

    def refuse(self, url, download=True):
        tries.append(bool(self.opts.get("cookiefile")))
        raise RuntimeError(message)
    monkeypatch.setattr(FakeYDL, "extract_info", refuse)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "error"
    assert set(tries) == {False}


def test_a_guest_link_never_gets_the_login(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=False, login_after_bot_check=False)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "error"
    assert {t["login"] for t in tries} == {False}


def test_a_bot_check_is_remembered_so_the_next_youtube_link_starts_with_the_login(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    a, b = _drama(), _drama()
    svc.start_url_download(a, YOUTUBE, True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{a}", missing_ok=True)["status"] == "done"
    assert [t["login"] for t in tries] == [False, True]
    tries.clear()
    svc.start_url_download(b, "https://www.youtube.com/watch?v=zzzzzzzzzzz", True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{b}", missing_ok=True)["status"] == "done"
    assert [t["login"] for t in tries] == [True]      # no request that is bound to fail


def test_a_remembered_bot_check_does_not_touch_other_sites(client, env, monkeypatch):
    monkeypatch.setattr(svc, "_bot_blocked_until", svc._clock() + 1000)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, URL, True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    assert "cookiefile" not in FakeYDL.last_opts


def test_a_guest_link_while_a_bot_check_is_remembered_gets_a_clear_message_and_no_request(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    monkeypatch.setattr(svc, "_bot_blocked_until", svc._clock() + 1000)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=False, login_after_bot_check=False)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._BOT_BLOCKED) and tries == []


def test_a_part_while_a_bot_check_is_remembered_gets_the_message_not_a_login(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    monkeypatch.setattr(svc, "_bot_blocked_until", svc._clock() + 1000)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True, part_start="0:00:01", part_end="0:00:09")
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "error" and st["error"].endswith(svc._BOT_BLOCKED) and tries == []


def test_a_signed_in_account_away_goes_straight_to_the_public_only_login_while_a_bot_check_is_remembered(
        client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    monkeypatch.setattr(svc, "_bot_blocked_until", svc._clock() + 1000)
    did = _drama()
    st = _away_download(did, url="https://m.youtube.com/watch?v=abcdefghijk&list=PLx")
    assert st["status"] == "done" and [t["login"] for t in tries] == [True]
    assert tries[0]["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert FakeYDL.last_opts["allowed_extractors"] == ["youtube"]


def test_the_memory_ends_after_an_hour_and_a_login_free_success_clears_it(client, env, monkeypatch):
    now = [svc._clock() + 10.0]
    monkeypatch.setattr(svc, "_clock", lambda: now[0])
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    svc._note_bot_check(YOUTUBE, {"error": "ERROR: [youtube] abc123XYZ_-: Sign in to confirm you're not a bot"})
    assert svc._bot_block_active(YOUTUBE)
    now[0] += svc.BOT_MEMORY_SECONDS + 1
    assert not svc._bot_block_active(YOUTUBE)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True, use_saved_cookies=True)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done"
    assert "cookiefile" not in FakeYDL.last_opts and svc._bot_blocked_until == float("-inf")


def test_a_made_up_link_cannot_fake_a_bot_check(client, env, monkeypatch):
    fake = {"error": "ERROR: No suitable extractor found for URL https://www.youtube.com/signin?x="
                     "confirm you're not a bot"}
    svc._note_bot_check("https://www.youtube.com/signin?x=confirm you're not a bot", fake)
    svc._note_bot_check(YOUTUBE, {"error": "ERROR: Unsupported URL: [youtube] abc: Sign in to confirm you're not a bot"})
    # A clip or channel link can carry the phrase in its own id, which yt-dlp then prints.
    svc._note_bot_check("https://www.youtube.com/clip/foo: confirm you're not a bot",
                        {"error": "ERROR: [youtube:clip] foo: confirm you're not a bot: Unable to download webpage"})
    svc._note_bot_check("https://www.youtube.com/watch?v=abcdefghijk",
                        {"error": "ERROR: [youtube] zzzzzzzzzzz: Sign in to confirm you're not a bot"})
    assert not svc._bot_block_active(YOUTUBE)
    svc._note_bot_check(YOUTUBE, {"error": "ERROR: [youtube] abc123XYZ_-: Sign in to confirm you're not a bot"})
    assert svc._bot_block_active(YOUTUBE)


def test_a_run_that_starts_with_the_login_is_not_repeated_and_never_reaches_ffmpeg(client, env, monkeypatch):
    monkeypatch.setattr(svc, "_bot_blocked_until", svc._clock() + 1000)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    seen = []

    def native_refuses(self, url, download=True):
        seen.append(dict(self.opts))
        if self.opts["external_downloader"].get("m3u8") != "ffmpeg":
            raise RuntimeError(_HLS_REFUSED)
        raise RuntimeError("ERROR: HTTP Error 429: Too Many Requests")
    monkeypatch.setattr(FakeYDL, "extract_info", native_refuses)
    did = _drama()
    assert _run(client, did, url=YOUTUBE)["status"] == "error"
    ffmpeg_runs = [o for o in seen if o["external_downloader"].get("m3u8") == "ffmpeg"]
    assert ffmpeg_runs and all("cookiefile" not in o for o in ffmpeg_runs)
    assert sum("cookiefile" in o for o in seen) == 1      # the login went once


def test_a_member_away_learns_nothing_from_a_login_first_run_about_a_private_video(client, env, monkeypatch):
    monkeypatch.setattr(svc, "_bot_blocked_until", svc._clock() + 1000)
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)

    def private(self, url, download=True):
        raise RuntimeError("ERROR: [youtube] abc: Private video. Sign in if you've been granted access")
    monkeypatch.setattr(FakeYDL, "extract_info", private)
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "error" and st["error"].endswith(svc._REFUSALS["not_public"])
    assert "error_detail" not in (st.get("result") or {})


def test_only_a_bot_check_on_youtube_is_remembered():
    svc._note_bot_check("https://video.example/watch?v=1", {"error": "Sign in to confirm you're not a bot"})
    svc._note_bot_check(YOUTUBE, {"error": "HTTP Error 429: Too Many Requests"})
    assert not svc._bot_block_active(YOUTUBE)


def test_only_a_real_account_counts_as_signed_in():
    assert svc.is_signed_in_account({"user_id": 7}) is True
    assert svc.is_signed_in_account({"user_id": None, "is_local_owner": True}) is False
    assert svc.is_signed_in_account(None) is False


YT = "https://www.youtube.com/watch?v=abcdefghijk"


def test_keep_video_on_site_downloads_only_the_sound_and_records_the_id(client, env):
    did = _drama()
    st = _run(client, did, url=YT, audio_only=False, keep_video_on_site=True)
    assert st["status"] == "done", st
    stored = db.get_drama(did)
    assert stored["external_video_id"] == "abcdefghijk"
    assert stored["audio_filename"] == "source.flac" and not stored["source_video_filename"]


@pytest.mark.parametrize("body", [
    {"url": URL},                                     # not YouTube
    {"url": "https://www.youtube.com/playlist?list=PLabc"},
    {"url": YT, "part_start": "0:10"},                # a part is on another clock
    {"url": YT, "keep_lines": True},
])
def test_keep_video_on_site_refuses_what_cannot_play_from_youtube(client, env, body):
    did = _drama()
    r = _start(client, did, keep_video_on_site=True, **body)
    assert r.status_code == 422, r.text
    assert FakeYDL.calls == []


def test_a_later_normal_download_clears_the_kept_picture_mark(client, env):
    did = _drama()
    assert _run(client, did, url=YT, keep_video_on_site=True)["status"] == "done"
    st = _run(client, did, url=YT, audio_only=True, confirm_replace_audio=True)
    assert st["status"] == "done"
    assert db.get_drama(did)["external_video_id"] is None


BILIBILI = "https://www.bilibili.com/video/BV1xx411c7mD"


def test_the_bot_check_is_remembered_for_an_hour():
    assert svc.BOT_MEMORY_SECONDS == 60 * 60


def test_a_bilibili_download_at_the_pc_takes_the_saved_login_on_its_first_try(client, env, monkeypatch):
    # Bilibili gives lower quality without a login instead of refusing, so a login-free first try never fails.
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, BILIBILI, True, use_saved_cookies=True)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done" and FakeYDL.last_opts.get("cookiefile")
    assert FakeYDL.last_opts["allowed_extractors"] == ["bili.*"]      # no other site is handed the login
    assert "No Bilibili login" not in (st.get("message") or "")


@pytest.mark.parametrize("why,kwargs", [("away from the PC", {"use_saved_cookies": False}),
                                        ("a part", {"use_saved_cookies": True, "part_start": "0:00:10", "part_end": "0:00:20"})])
def test_a_bilibili_download_that_may_not_use_the_login_goes_without_it(client, env, monkeypatch, why, kwargs):
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, BILIBILI, True, **kwargs)
    assert wait_for_job(f"urlmedia_{did}", missing_ok=True)["status"] == "done", why
    assert "cookiefile" not in FakeYDL.last_opts, why
    assert FakeYDL.last_opts["allowed_extractors"] == ["default", "-generic"], why
    assert "No Bilibili login" not in (wait_for_job(f"urlmedia_{did}", missing_ok=True).get("message") or ""), why


def test_a_bilibili_download_with_no_login_saved_says_the_quality_is_lower(client, env, monkeypatch):
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: {"cookies_browser": None, "cookies_file": None})
    did = _drama()
    svc.start_url_download(did, BILIBILI, True, use_saved_cookies=True)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done" and "No Bilibili login is saved" in st["message"]


def test_other_sites_still_start_without_the_login_and_say_nothing_of_bilibili(client, env, monkeypatch):
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: {"cookies_browser": None, "cookies_file": None})
    did = _drama()
    svc.start_url_download(did, URL, True, use_saved_cookies=True)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done" and "Bilibili" not in st["message"]


def test_a_pc_download_says_the_saved_login_was_used_only_when_it_was(client, env, monkeypatch):
    tries = _bot_check_without_login(monkeypatch)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done", st
    assert [t["login"] for t in tries] == [False, True]
    assert st["message"] == "Downloaded. Your saved login was used."


def test_a_pc_download_that_needed_no_login_does_not_mention_one(client, env, monkeypatch):
    monkeypatch.setattr(svc.settings_service, "get_cookie_settings", lambda: SAVED)
    did = _drama()
    svc.start_url_download(did, YOUTUBE, True)
    st = wait_for_job(f"urlmedia_{did}", missing_ok=True)
    assert st["status"] == "done", st
    assert st["message"] == "Downloaded."


def test_an_away_download_never_names_the_owners_login(client, env, monkeypatch):
    _bot_check_without_login(monkeypatch)
    did = _drama()
    st = _away_download(did)
    assert st["status"] == "done", st
    assert st["message"] == "Downloaded."
