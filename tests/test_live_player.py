"""
tests/test_live_player.py -- the delayed player's recorder commands, the files the
route may serve, and when the player counts as ready. One test runs the real ffmpeg
command on a generated stream to prove it writes a rolling playlist.
"""
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import background_jobs
from live import live_player
from live.live_translate import FFMPEG_FORMAT_WHITELIST
from services import live_service
from lib.errors import NotFoundError


def test_commands_read_only_from_the_pipe_and_restart_the_clock():
    for kind, flag in (("video", "-an"), ("audio", "-vn")):
        cmd = live_player.ffmpeg_cmd(kind, "/tmp/p", FFMPEG_FORMAT_WHITELIST)
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"
        assert cmd[cmd.index("-i") + 1] == "pipe:0"
        assert "-copyts" not in cmd and flag in cmd
    assert "copy" in live_player.ffmpeg_cmd("video", "/tmp/p", "mpegts")
    assert "aac" in live_player.ffmpeg_cmd("audio", "/tmp/p", "mpegts")


@pytest.fixture
def folder(tmp_path):
    out = tmp_path / "session"
    (out / live_player.PLAYER_DIR).mkdir(parents=True)
    return out


def _write(out, name, text="x"):
    path = out / live_player.PLAYER_DIR / name
    path.write_text(text)
    return str(path)


@pytest.mark.parametrize("name", ["master.m3u8", "video.m3u8", "audio.m3u8", "v_000001.ts", "a_000123.ts"])
def test_serves_only_fixed_names(folder, name):
    path = _write(folder, name)
    assert live_player.served_file(str(folder), name) == os.path.realpath(path)


@pytest.mark.parametrize("name", [
    "../secret.m3u8", "..%2fx.ts", "v_1.ts", "v_000001.ts.bak", "other.m3u8", "chunk_00000.wav",
    "video.m3u8/", "/etc/passwd", "v_000001.TS", "", None])
def test_refuses_every_other_name(folder, name):
    _write(folder, "video.m3u8")
    (folder / "chunk_00000.wav").write_text("audio")
    assert live_player.served_file(str(folder), name) is None


def test_refuses_a_missing_file_and_a_symlink_out_of_the_folder(folder, tmp_path):
    assert live_player.served_file(str(folder), "v_000009.ts") is None
    outside = tmp_path / "outside.ts"
    outside.write_text("secret")
    link = folder / live_player.PLAYER_DIR / "v_000002.ts"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not available")
    assert live_player.served_file(str(folder), "v_000002.ts") is None


def test_ready_needs_both_playlists_to_list_a_segment(folder):
    _write(folder, "master.m3u8", live_player._MASTER_TEXT)
    assert not live_player.ready(str(folder)) and not live_player.ready(None)
    _write(folder, "video.m3u8", "#EXTM3U\n#EXTINF:4.0,\nv_000000.ts\n")
    assert not live_player.ready(str(folder))
    _write(folder, "audio.m3u8", "#EXTM3U\n")
    assert not live_player.ready(str(folder))
    _write(folder, "audio.m3u8", "#EXTM3U\n#EXTINF:4.0,\na_000000.ts\n")
    assert live_player.ready(str(folder))


def test_master_playlist_joins_the_audio_rendition_to_the_video(tmp_path):
    class Rec:
        def __init__(self):
            self.proc = None
            self.pump = None
    started = []
    orig = live_player.start_recorder
    live_player.start_recorder = lambda kind, url, folder, proxy=None, align=None: started.append(kind) or Rec()
    try:
        live_player.start_player("v", "a", str(tmp_path))
    finally:
        live_player.start_recorder = orig
    text = (tmp_path / live_player.PLAYER_DIR / "master.m3u8").read_text()
    assert started == ["video", "audio"]
    assert 'URI="audio.m3u8"' in text and "video.m3u8" in text and 'AUDIO="a"' in text


def test_start_if_possible_reports_a_fixed_note_and_returns_none(tmp_path, monkeypatch):
    from live import live_translate
    notes = []

    def boom(*a, **k):
        raise RuntimeError("https://secret.example/stream?token=abc")
    monkeypatch.setattr(live_translate, "resolve_stream_url", boom)
    got = live_player.start_if_possible(480, "https://x.test", "a", str(tmp_path),
                                        lambda text, key=None: notes.append((text, key)),
                                        lambda: False)
    assert got is None
    assert notes == [(live_player.UNAVAILABLE_NOTE, "player")]
    assert "secret" not in notes[0][0]


def test_start_if_possible_logs_the_reason_without_the_url(tmp_path, monkeypatch):
    from live import live_translate
    from live import live_whisper
    logged = []

    def boom(*a, **k):
        raise RuntimeError("no H.264 format at https://secret.example/stream?token=abc")
    monkeypatch.setattr(live_translate, "resolve_stream_url", boom)
    monkeypatch.setattr(live_whisper, "_log", lambda level, text: logged.append(text))
    live_player.start_if_possible(480, "https://x.test", "a", str(tmp_path),
                                  lambda text, key=None: None, lambda: False)
    assert logged == ["Live: delayed player not started: RuntimeError: no H.264 format at [URL]"]


def test_a_cancel_while_resolving_is_not_swallowed(tmp_path, monkeypatch):
    from live import live_translate

    def cancelled(*a, **k):
        raise background_jobs.JobCancelled("x")
    monkeypatch.setattr(live_translate, "resolve_stream_url", cancelled)
    with pytest.raises(background_jobs.JobCancelled):
        live_player.start_if_possible(480, "https://x.test", "a", str(tmp_path), lambda *a: None, lambda: False)


def test_player_file_is_a_404_for_an_unknown_session_and_other_names(folder, monkeypatch):
    with pytest.raises(NotFoundError):
        live_service.player_file("live_" + "a" * 32, "video.m3u8")
    monkeypatch.setitem(live_service._sessions, "live_" + "b" * 32,
                        {"dir": str(folder), "owner_user_id": None})
    monkeypatch.setattr(live_service, "_require", lambda *a, **k: {})
    _write(folder, "video.m3u8")
    assert live_service.player_file("live_" + "b" * 32, "video.m3u8").endswith("video.m3u8")
    with pytest.raises(NotFoundError):
        live_service.player_file("live_" + "b" * 32, "../x.ts")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("kind", ["video", "audio"])
def test_real_ffmpeg_writes_a_rolling_playlist(tmp_path, kind):
    source = ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=9" if kind == "video"
              else "sine=frequency=440:duration=9"]
    codec = (["-c:v", "libx264", "-preset", "ultrafast"] if kind == "video" else ["-c:a", "aac"])
    stream = subprocess.run(["ffmpeg", "-loglevel", "error", *source, *codec, "-f", "mpegts", "pipe:1"],
                            capture_output=True, check=True, timeout=60).stdout
    folder = tmp_path / "player"
    folder.mkdir()
    cmd = live_player.ffmpeg_cmd(kind, str(folder), FFMPEG_FORMAT_WHITELIST)
    subprocess.run(cmd, input=stream, capture_output=True, check=True, timeout=60)
    playlist = (folder / f"{kind}.m3u8").read_text()
    assert "#EXTINF" in playlist
    assert (folder / f"{kind[0]}_000000.ts").exists()


def test_watch_stops_a_failed_player_and_says_so():
    stopped, notes = [], []

    class Failed:
        def failure(self):
            return "x"

        def stop(self, kill=False):
            stopped.append(kill)

    class Fine:
        def failure(self):
            return None
    fine = Fine()
    assert live_player.watch(fine, lambda *a: notes.append(a)) is fine and live_player.watch(None, None) is None
    assert live_player.watch(Failed(), lambda *a: notes.append(a)) is None
    assert stopped == [True] and notes == [(live_player.STOPPED_NOTE, "player")]


def test_pumps_of_one_broadcast_start_at_the_same_media_sequence():
    from live import live_fetch
    align = live_fetch.SequenceAlign()
    # Video joins first and picks its newest-minus-three; audio, with its own window, takes it.
    assert align.agree(870, 860, 873) == 870
    assert align.agree(877, 862, 880) == 870
    # A window that no longer holds it, or does not reach it yet, gives the nearest sequence it has.
    assert align.agree(900, 880, 890) == 880
    assert align.agree(850, 840, 865) == 865


def test_a_failed_start_stops_and_reaps_the_recorder_already_running(tmp_path, monkeypatch):
    from live import live_translate
    stopped = []
    video = object.__new__(live_player.Recorder)

    def start(kind, url, folder, proxy=None, align=None):
        if kind == "audio":
            raise RuntimeError("no ffmpeg")
        return video
    monkeypatch.setattr(live_player, "start_recorder", start)
    monkeypatch.setattr(live_translate, "stop_capture", lambda rec, timeout=5.0, kill=False: stopped.append((rec, kill)))
    with pytest.raises(RuntimeError):
        live_player.start_player("v", "a", str(tmp_path))
    # stop_capture is what halts the pump, kills the process and joins the pump's threads.
    assert stopped == [(video, True)]


def test_a_stopped_player_clears_its_copy_so_it_no_longer_reads_ready(folder):
    # Old playlists left on disk kept reading as ready, so the page kept the dead player.
    out_dir = str(folder)
    for name in ("video.m3u8", "audio.m3u8"):
        _write(folder, name, "#EXTM3U\n#EXTINF:4,\nv_000000.ts\n")
    _write(folder, "v_000000.ts")
    _write(folder, "notes.txt")
    assert live_player.ready(out_dir)

    class Failed:
        def failure(self):
            return "x"

        def stop(self, kill=False):
            pass
    assert live_player.watch(Failed(), lambda *a: None, out_dir) is None
    assert not live_player.ready(out_dir)
    assert os.listdir(live_player.player_dir(out_dir)) == ["notes.txt"]   # only the files the player serves


def test_the_session_status_says_when_its_player_stopped(monkeypatch):
    sid = "live_" + "c" * 32
    monkeypatch.setattr(live_service, "_require", lambda *a, **k: {"status": "running"})
    monkeypatch.setattr(background_jobs, "get_status", lambda job_id: {"status": "running"})
    monkeypatch.setitem(live_service._sessions, sid, {"dir": None, "delayed_player": True})
    assert live_service.get_session(sid)["player_stopped"] is False
    live_service.set_player_running(sid, False)
    assert live_service.get_session(sid)["player_stopped"] is True
    live_service.set_player_running(sid, True)
    assert live_service.get_session(sid)["player_stopped"] is False


def test_a_muxed_stream_is_recorded_by_one_recorder_with_one_playlist(tmp_path, monkeypatch):
    cmd = live_player.ffmpeg_cmd("muxed", "/tmp/p", FFMPEG_FORMAT_WHITELIST)
    assert "-an" not in cmd and "-vn" not in cmd and "copy" in cmd and "aac" in cmd
    assert cmd[-1].endswith(live_player.VIDEO_PLAYLIST)
    started = []

    class Rec:
        proc = None
        pump = None
    monkeypatch.setattr(live_player, "start_recorder", lambda kind, url, folder, proxy=None, align=None: started.append(kind) or Rec())
    live_player.start_muxed_player("v", str(tmp_path))
    assert started == ["muxed"]
    text = (tmp_path / live_player.PLAYER_DIR / "master.m3u8").read_text()
    assert "video.m3u8" in text and "audio.m3u8" not in text


def test_a_muxed_player_is_ready_without_an_audio_playlist(folder):
    _write(folder, "master.m3u8", live_player._MUXED_MASTER_TEXT)
    assert not live_player.ready(str(folder))
    _write(folder, "video.m3u8", "#EXTM3U\n#EXTINF:4.0,\nv_000000.ts\n")
    assert live_player.ready(str(folder))


@pytest.mark.parametrize("url,muxed", [
    ("https://www.twitch.tv/some_streamer", True), ("https://twitch.tv/videos/1", True),
    ("https://www.youtube.com/watch?v=abc", False), ("https://nottwitch.tv/x", False)])
def test_only_twitch_is_recorded_muxed(url, muxed):
    assert live_player.is_muxed_site(url) is muxed


def test_twitch_resolves_a_combined_rendition_and_starts_the_muxed_recorder(tmp_path, monkeypatch):
    from live import live_translate
    seen = {}
    monkeypatch.setattr(live_translate, "resolve_stream_url", lambda url, **k: seen.update(ladder=k["ladder"]) or "https://cdn.test/v")
    monkeypatch.setattr(live_player, "start_muxed_player", lambda url, out, proxy=None: seen.update(muxed=url) or "player")
    got = live_player.start_if_possible(480, "https://www.twitch.tv/some_streamer", "a", str(tmp_path),
                                        lambda *a: None, lambda: False)
    assert got == "player" and seen["muxed"] == "https://cdn.test/v"
    assert seen["ladder"] == live_player.muxed_ladder(480)


def test_youtube_keeps_the_two_track_recorder(tmp_path, monkeypatch):
    from live import live_translate
    seen = {}
    monkeypatch.setattr(live_translate, "resolve_stream_url", lambda url, **k: seen.update(ladder=k["ladder"]) or "https://cdn.test/v")
    monkeypatch.setattr(live_player, "start_player", lambda v, a, out, proxy=None: seen.update(two=(v, a)) or "player")
    got = live_player.start_if_possible(480, "https://www.youtube.com/watch?v=abc", "aud", str(tmp_path),
                                        lambda *a: None, lambda: False)
    assert got == "player" and seen["two"] == ("https://cdn.test/v", "aud")
    assert seen["ladder"] == live_player.video_ladder(480)


FORMAT_MISSING = "Requested format is not available"


def _resolver(monkeypatch, offers):
    """resolve_stream_url fake: `offers` maps a ladder's first format to a URL or an error text."""
    from live import live_resolve, live_translate
    calls = []

    def fake(url, **k):
        fmt = k["ladder"][0][0]
        calls.append(fmt)
        got = offers.get(fmt)
        if got is None or got.startswith("ERR:"):
            err = LiveCaptureErrorFor(got)
            if k.get("on_failure"):
                k["on_failure"](fmt, None, err)
            raise err
        return got
    LiveCaptureErrorFor = lambda got: live_resolve.LiveCaptureError(  # noqa: E731
        f"Couldn't resolve that stream URL: {(got or 'ERR:' + FORMAT_MISSING)[4:]}")
    monkeypatch.setattr(live_translate, "resolve_stream_url", fake)
    return calls


def test_a_youtube_live_with_only_combined_renditions_falls_back_to_the_muxed_recorder(tmp_path, monkeypatch):
    calls = _resolver(monkeypatch, {live_player.muxed_ladder(480)[0][0]: "https://cdn.test/muxed"})
    seen = {}
    monkeypatch.setattr(live_player, "start_muxed_player", lambda url, out, proxy=None: seen.update(muxed=url) or "player")
    monkeypatch.setattr(live_player, "start_player", lambda *a, **k: pytest.fail("two-track recorder"))
    got = live_player.start_if_possible(480, "https://www.youtube.com/watch?v=abc", "aud", str(tmp_path),
                                        lambda *a: None, lambda: False)
    assert got == "player" and seen["muxed"] == "https://cdn.test/muxed"
    assert calls == [live_player.video_ladder(480)[0][0], live_player.muxed_ladder(480)[0][0]]


def test_a_youtube_live_with_a_video_only_format_keeps_the_two_track_recorder(tmp_path, monkeypatch):
    calls = _resolver(monkeypatch, {live_player.video_ladder(480)[0][0]: "https://cdn.test/video"})
    seen = {}
    monkeypatch.setattr(live_player, "start_player", lambda v, a, out, proxy=None: seen.update(two=(v, a)) or "player")
    live_player.start_if_possible(480, "https://www.youtube.com/watch?v=abc", "aud", str(tmp_path),
                                  lambda *a: None, lambda: False)
    assert seen["two"] == ("https://cdn.test/video", "aud")
    assert calls == [live_player.video_ladder(480)[0][0]]


@pytest.mark.parametrize("text", ["ERR:" + "[youtube] x: Sign in to confirm you're not a bot", "ERR:This stream is offline right now."])
def test_a_refusal_or_offline_stream_is_not_retried_with_another_format(tmp_path, monkeypatch, text):
    from live import live_resolve
    calls = _resolver(monkeypatch, {live_player.video_ladder(480)[0][0]: text})
    notes = []
    got = live_player.start_if_possible(480, "https://www.youtube.com/watch?v=abc", "aud", str(tmp_path),
                                        lambda t, key=None: notes.append(t), lambda: False)
    assert got is None and len(calls) == 1 and notes == [live_player.UNAVAILABLE_NOTE]
    assert live_resolve.LiveCaptureError  # the fakes above raise the real class


def test_each_failed_lookup_is_logged_with_its_format_and_no_link(tmp_path, monkeypatch):
    from live import live_whisper
    logged = []
    monkeypatch.setattr(live_whisper, "_log", lambda level, text: logged.append(text))
    _resolver(monkeypatch, {})
    live_player.start_if_possible(480, "https://www.youtube.com/watch?v=abc", "aud", str(tmp_path),
                                  lambda *a: None, lambda: False)
    assert any("bestvideo[height<=480]" in line and "default client" in line for line in logged)
    assert any("best[height<=480]" in line for line in logged)
    assert logged[-1].startswith("Live: delayed player not started: LiveCaptureError")
    assert not any("youtube.com" in line for line in logged)


def test_a_custom_ladder_error_does_not_claim_the_client_workarounds_were_tried(monkeypatch):
    import sys
    import types
    from live import live_resolve
    fake = types.ModuleType("yt_dlp")

    class FakeYDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            raise RuntimeError(FORMAT_MISSING)
    fake.YoutubeDL = FakeYDL
    monkeypatch.setitem(sys.modules, "yt_dlp", fake)
    failures = []
    with pytest.raises(live_resolve.LiveCaptureError) as exc:
        live_resolve.resolve_stream_url("https://example.com/live", ladder=live_player.video_ladder(480),
                                        on_failure=lambda fmt, client, e: failures.append((fmt, client)))
    assert "android" not in str(exc.value) and "Tried 1 format choice" in str(exc.value)
    assert failures == [(live_player.video_ladder(480)[0][0], None)]
