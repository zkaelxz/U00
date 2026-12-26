"""
tests/test_video_export.py -- ffmpeg is
never actually run (subprocess.run is monkeypatched, the same pattern
test_export_formats.py already uses) -- these
pin the constructed command and the estimate math, not real video output.
Whether a rendered clip actually plays and looks right is a manual check
(per the roadmap's own exit condition), not something a unit test can judge.
The input-whitelist tests at the end run a real ffmpeg and skip without one.
"""
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import video_export as ve


class TestEscapeFilterPath:
    def test_plain_path_only_escapes_colon_and_backslash(self):
        assert ve._escape_filter_path("C:\\tmp\\a.ass") == "C\\:\\\\tmp\\\\a.ass"

    def test_single_quote_cannot_break_out_of_the_quoted_filter_arg(self):
        # Wrapped as subtitles='<escaped>': a quote must be closed, escaped
        # (backslash-escaped at both ffmpeg parsing levels) and reopened.
        assert ve._escape_filter_path("/tmp/it's.ass") == "/tmp/it'\\\\\\''s.ass"
        wrapped = f"subtitles='{ve._escape_filter_path(chr(39))}'"
        assert wrapped == "subtitles=''\\\\\\'''"


class TestOtherFfmpegTimeouts:
    def test_m4b_fallback_has_a_timeout(self, tmp_path, monkeypatch):
        import subprocess
        from voice import dub
        from voice import dub_narration
        seen = []

        def fake_run(cmd, **k):
            seen.append(k.get("timeout"))
        monkeypatch.setattr(subprocess, "run", fake_run)
        (tmp_path / "narration_track.wav").write_bytes(b"x")
        dub_narration.export_narration_m4b([], str(tmp_path))
        assert seen == [dub.M4B_ENCODE_TIMEOUT_SECONDS]

    def test_core_extract_audio_from_video_has_a_timeout(self, monkeypatch):
        import subprocess
        import audio_extract
        seen = []
        monkeypatch.setattr(subprocess, "run", lambda cmd, **k: seen.append(k.get("timeout")))
        audio_extract.extract_audio_from_video("v.mp4", "a.wav")
        assert seen == [audio_extract.EXTRACT_AUDIO_TIMEOUT_SECONDS]


class TestSoftsubContainer:
    @pytest.mark.parametrize("source,expected", [
        ("a.mp4", ".mp4"), ("a.mkv", ".mkv"), ("a.webm", ".mkv"), ("a.mov", ".mkv"),
        ("a.avi", ".mkv"), ("a.flv", ".mkv"), ("a.ts", ".mkv"),
        ("A.MP4", ".mp4"), ("A.MKV", ".mkv"), ("A.WEBM", ".mkv"), ("noext", ".mkv"),
    ])
    def test_extension_choice(self, source, expected):
        assert ve.softsub_output_extension(source) == expected

    @pytest.mark.parametrize("source,codec", [
        ("a.mp4", "mov_text"), ("a.mkv", "srt"), ("a.webm", "srt"), ("a.mov", "srt"),
        ("a.avi", "srt"), ("A.WEBM", "srt"),
    ])
    def test_command_codec_follows_chosen_container(self, source, codec):
        out = "out" + ve.softsub_output_extension(source)
        cmd = ve.mux_soft_subtitles_cmd(source, "s.srt", out)
        assert cmd[cmd.index("-c:s") + 1] == codec
        assert cmd[cmd.index("-c:v") + 1] == "copy" and cmd[cmd.index("-c:a") + 1] == "copy"

    def test_ass_track_is_copied_as_ass_into_mkv(self):
        cmd = ve.mux_soft_subtitles_cmd("v.mp4", "s.ass", "out.mkv", sub_format="ass")
        assert cmd[cmd.index("-c:s") + 1] == "ass" and cmd[cmd.index("-i", cmd.index("-i") + 1) + 1] == "s.ass"
        assert cmd[cmd.index("-c:v") + 1] == "copy" and cmd[cmd.index("-c:a") + 1] == "copy"
        i = cmd.index("-i", cmd.index("-i") + 1)
        assert cmd[i - 4:i] == ve.local_input("ass")

    def test_ass_track_refuses_mp4(self):
        with pytest.raises(ValueError):
            ve.mux_soft_subtitles_cmd("v.mp4", "s.ass", "out.mp4", sub_format="ass")

    def test_srt_stays_the_default(self):
        cmd = ve.mux_soft_subtitles_cmd("v.mp4", "s.srt", "out.mp4")
        assert cmd[cmd.index("-c:s") + 1] == "mov_text"

    def test_webm_with_vp8_and_opus_muxes_with_real_ffmpeg(self, tmp_path):
        import shutil
        import subprocess
        if not shutil.which("ffmpeg"):
            pytest.skip("ffmpeg not installed")
        src = tmp_path / "t.webm"
        made = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64:r=10",
             "-f", "lavfi", "-i", "sine=d=1", "-c:v", "libvpx", "-c:a", "libopus", str(src)],
            capture_output=True)
        if made.returncode != 0:
            pytest.skip("ffmpeg lacks libvpx/libopus")
        out = str(tmp_path / ("out" + ve.softsub_output_extension(str(src))))
        srt = tmp_path / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nhi\n", encoding="utf-8")
        subprocess.run(ve.mux_soft_subtitles_cmd(str(src), str(srt), out),
                       check=True, capture_output=True, timeout=60)
        assert os.path.getsize(out) > 0


def test_a_video_with_no_audio_track_muxes(tmp_path):
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    src = tmp_path / "silent.mkv"
    made = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                           "testsrc=d=1:s=64x64:r=10", str(src)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("ffmpeg could not make the clip")
    srt = tmp_path / "s.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nhi\n", encoding="utf-8")
    out = str(tmp_path / "out.mkv")
    subprocess.run(ve.mux_soft_subtitles_cmd(str(src), str(srt), out),
                   check=True, capture_output=True, timeout=60)
    assert os.path.getsize(out) > 0


# ---- input whitelist: real ffmpeg on real files --------------------------

HAS_FFMPEG = shutil.which("ffmpeg") is not None
_needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="needs a real ffmpeg binary")

_TONE = ["-f", "lavfi", "-i", "sine=d=1"]
_PICTURE = ["-f", "lavfi", "-i", "testsrc=d=1:s=64x64:r=10"]
# Each accepted upload/download extension, as ffmpeg writes it, plus
# mislabelled files the whitelist still has to take: MPEG-TS saved as .mp4
# and raw ADTS AAC saved as .m4a.
_SAMPLES = {
    ".mp3": _TONE + ["-c:a", "libmp3lame"],
    ".wav": _TONE + ["-c:a", "pcm_s16le"],
    ".m4a": _TONE + ["-c:a", "aac"],
    ".flac": _TONE + ["-c:a", "flac"],
    ".ogg": _TONE + ["-c:a", "libvorbis"],
    ".mp4": _PICTURE + _TONE + ["-c:v", "mpeg4", "-c:a", "aac"],
    ".mkv": _PICTURE + _TONE + ["-c:v", "mpeg4", "-c:a", "aac"],
    ".mov": _PICTURE + _TONE + ["-c:v", "mpeg4", "-c:a", "aac"],
    ".webm": _PICTURE + _TONE + ["-c:v", "libvpx", "-c:a", "libopus"],
    "ts.mp4": _PICTURE + _TONE + ["-c:v", "mpeg4", "-c:a", "aac", "-f", "mpegts"],
    "adts.m4a": _TONE + ["-c:a", "aac", "-f", "adts"],
    # Types a library from before the upload extension check can hold.
    ".avi": _PICTURE + _TONE + ["-c:v", "mpeg4", "-c:a", "aac"],
    ".wmv": _PICTURE + _TONE + ["-c:v", "wmv2", "-c:a", "wmav2"],
    ".mpg": _PICTURE + _TONE + ["-c:v", "mpeg2video", "-c:a", "mp2"],
    ".aiff": _TONE + ["-c:a", "pcm_s16be"],
    ".w64": _TONE + ["-c:a", "pcm_s16le"],
    ".caf": _TONE + ["-c:a", "pcm_s16le"],
}


def _encoders() -> str:
    return subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                          text=True, timeout=30).stdout if HAS_FFMPEG else ""


def _sample(tmp_path, kind: str) -> str:
    args = _SAMPLES[kind]
    for codec in args[args.index("-c:a") + 1:][:1] + (
            [args[args.index("-c:v") + 1]] if "-c:v" in args else []):
        if f" {codec} " not in _encoders():
            pytest.skip(f"this ffmpeg has no {codec} encoder")
    path = str(tmp_path / ("sample" + kind if kind.startswith(".") else kind))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, "-t", "1", path],
                   check=True, timeout=60)
    return path


def test_every_accepted_extension_has_a_sample():
    from services.media_upload_service import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS
    assert set(AUDIO_EXTENSIONS + VIDEO_EXTENSIONS) <= set(_SAMPLES)


@_needs_ffmpeg
@pytest.mark.parametrize("kind", list(_SAMPLES))
def test_audio_extraction_reads_every_supported_input(tmp_path, kind):
    """The upload and URL-import extraction command, as run on each type."""
    from services import url_media_service
    out = str(tmp_path / "out.flac")
    subprocess.run(url_media_service._extract_cmd(_sample(tmp_path, kind), out),
                   check=True, capture_output=True, timeout=60)
    assert os.path.getsize(out) > 1000


def test_extraction_codec_follows_the_output_name():
    flac = ve.extract_audio_cmd("in.mp4", "out.flac")
    wav = ve.extract_audio_cmd("in.mp4", "out.wav")
    assert flac[flac.index("-acodec") + 1] == "flac" and flac[-1] == "out.flac"
    assert flac[flac.index("-sample_fmt") + 1] == "s16"
    assert wav[wav.index("-acodec") + 1] == "pcm_s16le"


@_needs_ffmpeg
def test_extracted_flac_is_16_bit_from_a_24_bit_source(tmp_path):
    src, out = str(tmp_path / "in24.wav"), str(tmp_path / "out.flac")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *_TONE, "-c:a", "pcm_s24le", src],
                   check=True, timeout=60)
    subprocess.run(ve.extract_audio_cmd(src, out), check=True, capture_output=True, timeout=60)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=sample_fmt",
                            "-of", "csv=p=0", out], capture_output=True, text=True, timeout=60)
    assert probe.stdout.strip() == "s16"


@_needs_ffmpeg
@pytest.mark.parametrize("kind", [".mp4", ".mp3", ".wav"])
def test_stored_flac_audio_is_read_by_every_reader(tmp_path, kind):
    """The FLAC an upload now leaves as audio.flac: probe length, a line slice
    (Whisper re-hear, aligner, clips), the waveform and soundfile (diarize,
    Qwen3, word alignment) all read it."""
    import audio_extract
    import media_inspect
    from services import media_peaks_service
    flac = str(tmp_path / "audio.flac")
    audio_extract.extract_audio_from_video(_sample(tmp_path, kind), flac)
    assert 0.9 < media_inspect.duration_seconds(flac) < 1.2
    clip = str(tmp_path / "slice.wav")
    audio_extract.extract_audio_slice(flac, 0.2, 0.6, clip)
    assert os.path.getsize(clip) > 1000
    assert len(media_peaks_service._decode(flac, 0.0, 0.5)) > 1000
    sf = pytest.importorskip("soundfile")
    data, rate = sf.read(flac, dtype="float32", always_2d=True)
    assert rate == 16000 and data.shape[1] == 1 and 15000 < len(data) < 18000


@_needs_ffmpeg
@pytest.mark.parametrize("kind", [".mp3", ".flac", ".mp4", ".webm"])
def test_waveform_peaks_decode_supported_inputs(tmp_path, kind):
    from services import media_peaks_service
    pcm = media_peaks_service._decode(_sample(tmp_path, kind), 0.0, 0.5)
    assert len(pcm) > 1000


@_needs_ffmpeg
@pytest.mark.parametrize("kind", [".mp4", ".mkv", ".mov", ".webm", ".avi"])
def test_video_exports_read_supported_inputs(tmp_path, kind):
    """Soft subtitles and the dub track (replaced and mixed), on each accepted
    video type and a legacy .avi source."""
    video = _sample(tmp_path, kind)
    dub = _sample(tmp_path, ".wav")
    srt = tmp_path / "s.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,800\nhi\n", encoding="utf-8")
    # These test the inputs: VP8 and Opus can't be stream-copied into .mp4.
    out_ext = ".mkv" if kind in (".mkv", ".webm") else ".mp4"
    runs = {
        "softsub": ve.mux_soft_subtitles_cmd(video, str(srt), str(tmp_path / f"s{out_ext}")),
        "dub": ve.replace_audio_with_dub_cmd(video, dub, str(tmp_path / "d.mkv")),
        "dub_mixed": ve.replace_audio_with_dub_cmd(video, dub, str(tmp_path / "m.mkv"), -20),
    }
    for name, cmd in runs.items():
        result = subprocess.run(cmd, capture_output=True, timeout=60)
        assert result.returncode == 0, (name, result.stderr[-500:])
        assert os.path.getsize(cmd[-1]) > 0


@_needs_ffmpeg
@pytest.mark.parametrize("kind", [".mp4", ".mkv", ".mov", ".webm", ".avi"])
def test_burned_in_preview_reads_supported_inputs(tmp_path, kind):
    video = _sample(tmp_path, kind)
    if " subtitles " not in subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                                           capture_output=True, text=True, timeout=30).stdout:
        pytest.skip("this ffmpeg has no subtitles filter (the preview was not tried)")
    if " libx264 " not in _encoders():
        pytest.skip("this ffmpeg has no libx264 encoder (the preview was not tried)")
    out = str(tmp_path / "p.mp4")
    ve.render_preview_clip(video, "[Script Info]\n", out, 0.0, 0.5)
    assert os.path.getsize(out) > 0


@_needs_ffmpeg
def test_burned_in_preview_takes_an_odd_sized_full_colour_source(tmp_path):
    # A window capture: odd width and height, and not 4:2:0.
    if " subtitles " not in subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                                           capture_output=True, text=True, timeout=30).stdout:
        pytest.skip("this ffmpeg has no subtitles filter")
    if " libx264 " not in _encoders():
        pytest.skip("this ffmpeg has no libx264 encoder")
    video = str(tmp_path / "odd.mkv")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=65x49:r=10",
                    "-pix_fmt", "yuv444p", "-c:v", "ffv1", video], check=True, timeout=60)
    out = str(tmp_path / "p.mp4")
    ve.render_preview_clip(video, "[Script Info]\n", out, 0.0, 0.5)
    assert os.path.getsize(out) > 0


@_needs_ffmpeg
def test_the_burned_video_export_arguments_encode_an_odd_sized_source(tmp_path):
    if " subtitles " not in subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                                           capture_output=True, text=True, timeout=30).stdout:
        pytest.skip("this ffmpeg has no subtitles filter")
    if " libx264 " not in _encoders():
        pytest.skip("this ffmpeg has no libx264 encoder")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=65x49:r=10",
                    "-pix_fmt", "yuv444p", "-c:v", "ffv1", "odd.mkv"], cwd=tmp_path, check=True, timeout=60)
    (tmp_path / "subs.ass").write_text("[Script Info]\n", encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", "odd.mkv",
                    "-vf", ve.burn_video_filter(10.0, "subs.ass"), *ve.burn_video_codec_args(".mp4"), "out.mp4"],
                   cwd=tmp_path, check=True, timeout=60)
    size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=width,height", "-of", "csv=p=0", "out.mp4"],
                          cwd=tmp_path, capture_output=True, text=True, check=True, timeout=30).stdout
    assert size.strip() == "64,48"


def test_the_local_format_whitelist_names_no_playlist_or_network_format():
    names = set(ve.LOCAL_MEDIA_FORMATS.split(","))
    risky = {"hls", "dash", "concat", "ffconcat", "imf", "image2", "lavfi", "sdp",
             "rtp", "rtsp", "webvtt", "vobsub"}
    assert not names & risky


class _Listener:
    """Counts connections to a loopback port."""

    def __init__(self):
        self.connections = 0
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            conn.close()

    def close(self):
        self.sock.close()


@_needs_ffmpeg
def test_a_dash_manifest_saved_as_mp4_opens_no_connection(tmp_path):
    """ffmpeg 6.1's DASH demuxer opens http fragment URLs even under
    `-protocol_whitelist file` (checked when this was written), so the
    format whitelist is what keeps a manifest uploaded as .mp4 unread.
    ffmpeg 8.0 does not open the fragment even with no whitelists at all, so
    the control swaps the guard for one that allows http: it shows the
    manifest really does make ffmpeg connect once http is allowed."""
    listener = _Listener()
    fake = tmp_path / "source.mp4"
    fake.write_text(
        '<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" '
        'mediaPresentationDuration="PT2S" minBufferTime="PT1S" '
        'profiles="urn:mpeg:dash:profile:isoff-on-demand:2011"><Period>'
        '<AdaptationSet mimeType="audio/mp4"><Representation id="a" bandwidth="1">'
        f"<BaseURL>http://127.0.0.1:{listener.port}/a.mp4</BaseURL></Representation>"
        "</AdaptationSet></Period></MPD>", encoding="utf-8")
    from services import url_media_service
    cmd = url_media_service._extract_cmd(str(fake), str(tmp_path / "o.wav"))
    guard = ve.local_input()
    at = cmd.index(guard[0])
    assert cmd[at:at + len(guard)] == guard
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=30)
        assert listener.connections == 0
        assert b"Format not on whitelist" in result.stderr and result.returncode != 0
        # The control: the same command with http allowed connects.
        control = subprocess.run(
            cmd[:at] + ["-protocol_whitelist", "file,http,tcp"] + cmd[at + len(guard):],
            capture_output=True, timeout=30, check=False)
        deadline = time.monotonic() + 5
        while listener.connections == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert listener.connections > 0, control.stderr.decode(errors="replace")[-2000:]
    finally:
        listener.close()


def test_dub_mix_does_not_normalize_and_limits_without_makeup_gain(tmp_path):
    cmd = ve.replace_audio_with_dub_cmd("in.mp4", "voice.dub.wav", str(tmp_path / "m.mkv"), -20)
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "amix=inputs=2:duration=first:normalize=0" in graph
    assert "alimiter=limit=0.977:level=0" in graph
    assert graph.index("amix") < graph.index("alimiter")


def _export(out="out.mp4", **over):
    options = {"video_codec": "h264", "fps": 25.0, "audio_codecs": ["aac"], "subtitles": [("subs0.srt", "eng")], **over}
    return ve.export_video_cmd("in.mkv", out, **options)


def _values(cmd, flag):
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == flag]


class TestExportVideoCommand:
    def test_a_soft_mkv_copies_the_picture_and_sound_and_adds_the_track(self):
        assert _export("out.mkv") == [
            "ffmpeg", "-y", *ve.local_input(), "-i", "in.mkv",
            *ve.local_input("srt"), "-i", "subs0.srt",
            "-map", "0:V:0", "-map", "0:a:0", "-map", "1:s:0",
            "-c:v", "copy", "-c:a:0", "copy",
            "-c:s", "copy", "-metadata:s:s:0", "language=eng", "-disposition:s:0", "default", "out.mkv"]

    @pytest.mark.parametrize("codec,flags", [("mpeg4", ["-fflags", "+genpts"]), ("h264", []), ("hevc", [])])
    def test_picture_times_an_old_video_leaves_out_are_worked_out(self, codec, flags):
        # Before the source, which is what they are read from. For H.264 ffmpeg's answer is one picture late.
        source = [*ve.local_input(), "-i", "in.mkv"]
        assert _export("out.mkv", video_codec=codec)[2:2 + len(flags) + len(source)] == [*flags, *source]

    def test_an_ass_track_stays_ass_in_an_mkv(self):
        cmd = _export("out.mkv", subtitles=[("subs0.ass", "eng")])
        assert _values(cmd, "-c:s") == ["copy"]
        assert _values(cmd, "-format_whitelist")[1] == "ass"

    def test_a_soft_mp4_holds_mov_text_and_starts_before_it_has_loaded(self):
        cmd = _export("out.mp4")
        assert _values(cmd, "-c:s") == ["mov_text"] and _values(cmd, "-movflags") == ["+faststart"]
        assert _values(cmd, "-c:v") == ["copy"]

    def test_two_languages_are_two_tracks_with_only_the_first_on(self):
        cmd = _export(subtitles=[("subs0.srt", "eng"), ("subs1.srt", "jpn")])
        assert _values(cmd, "-i") == ["in.mkv", "subs0.srt", "subs1.srt"]
        assert _values(cmd, "-map")[-2:] == ["1:s:0", "2:s:0"]
        assert _values(cmd, "-metadata:s:s:0") == ["language=eng"]
        assert _values(cmd, "-metadata:s:s:1") == ["language=jpn"]
        assert _values(cmd, "-disposition:s:0") == ["default"] and _values(cmd, "-disposition:s:1") == ["0"]

    @pytest.mark.parametrize("out,converted", [
        ("out.mp4", {"opus", "flac", "mp3", "pcm_s16le", "adpcm_ima_qt"}), ("out.mkv", {"adpcm_ima_qt"})])
    def test_sound_the_file_type_cannot_hold_or_play_is_converted(self, out, converted):
        codecs = ["aac", "ac3", "opus", "flac", "mp3", "pcm_s16le", "adpcm_ima_qt"]
        cmd = _export(out, audio_codecs=codecs)
        done = {codec: _values(cmd, f"-c:a:{i}")[0] for i, codec in enumerate(codecs)}
        assert done == {codec: "aac" if codec in converted else "copy" for codec in codecs}

    def test_a_sound_track_ffprobe_cannot_name_is_left_out(self):
        cmd = _export(audio_codecs=["?", "aac"])
        assert _values(cmd, "-map") == ["0:V:0", "0:a:1", "1:s:0"] and _values(cmd, "-c:a:0") == ["copy"]

    def test_hevc_gets_the_tag_apple_players_need_in_an_mp4_only(self):
        assert _values(_export("out.mp4", video_codec="hevc"), "-tag:v") == ["hvc1"]
        assert "-tag:v" not in _export("out.mkv", video_codec="hevc") and "-tag:v" not in _export("out.mp4")

    @pytest.mark.parametrize("out", ["out.mp4", "out.mkv"])
    def test_burning_in_re_encodes_the_picture_and_adds_no_track(self, out):
        cmd = _export(out, subtitles=[("subs0.ass", "eng")], burn=True)
        assert _values(cmd, "-vf") == ["fps=25.0,subtitles=subs0.ass,crop=trunc(iw/2)*2:trunc(ih/2)*2"]
        assert _values(cmd, "-c:v") == ["libx264"] and _values(cmd, "-pix_fmt") == ["yuv420p"]
        assert _values(cmd, "-i") == ["in.mkv"] and _values(cmd, "-map") == ["0:V:0", "0:a:0"]
        assert "-c:s" not in cmd and _values(cmd, "-c:a:0") == ["copy"]
        assert _values(cmd, "-movflags") == (["+faststart"] if out == "out.mp4" else [])

    @pytest.mark.parametrize("fps,rate", [(None, "60"), (1000.0, "60"), (60.0, "60.0"), (29.97, "29.97"), (1.0, "25")])
    def test_burning_in_has_enough_pictures_for_every_line(self, fps, rate):
        # Before the lines are drawn: one picture a second would leave out every line that falls between two.
        cmd = _export(subtitles=[("subs0.ass", "eng")], burn=True, fps=fps)
        assert _values(cmd, "-vf")[0].startswith(f"fps={rate},subtitles=")
        assert "-vf" not in _export(fps=fps)     # a copied picture keeps its own times

    @pytest.mark.parametrize("dub_first,maps,codecs,flags", [
        # The source's own flag says which of its tracks plays, and that need not be its first.
        (False, ["0:a:0", "1:a:0"], ["copy", "aac"], [[], ["-default"]]),
        (True, ["1:a:0", "0:a:0"], ["aac", "copy"], [["default"], ["-default"]])])
    def test_an_added_dub_is_a_second_track_and_the_chosen_one_plays_first(self, dub_first, maps, codecs, flags):
        cmd = _export(dub_path="dub.wav", dub_language="eng", dub_first=dub_first)
        assert _values(cmd, "-map") == ["0:V:0", *maps, "2:s:0"]
        assert [_values(cmd, f"-c:a:{i}")[0] for i in range(2)] == codecs
        assert [_values(cmd, f"-disposition:a:{i}") for i in range(2)] == flags
        dub = maps.index("1:a:0")
        assert _values(cmd, f"-metadata:s:a:{dub}") == ["language=eng", "handler_name=Dub"]
        assert f"-metadata:s:a:{1 - dub}" not in cmd

    def test_an_mkv_names_the_dub_by_its_track_title(self):
        cmd = _export("out.mkv", dub_path="dub.wav", dub_language="eng")
        assert _values(cmd, "-metadata:s:a:1") == ["language=eng", "title=Dub"]

    def test_a_replacing_dub_is_the_only_sound(self):
        cmd = _export(dub_path="dub.wav", keep_original=False)
        assert _values(cmd, "-map") == ["0:V:0", "1:a:0", "2:s:0"]
        assert _values(cmd, "-disposition:a:0") == ["default"]
        # A dub shorter than the video must not cut the video off.
        assert "-shortest" not in cmd

    def test_a_dub_added_to_a_silent_video_plays_by_default(self):
        cmd = _export(audio_codecs=[], dub_path="dub.wav")
        assert _values(cmd, "-map") == ["0:V:0", "1:a:0", "2:s:0"]
        assert _values(cmd, "-disposition:a:0") == ["default"]

    def test_chapters_are_read_from_the_last_input(self):
        cmd = _export(dub_path="dub.wav", chapters_path="chapters.ffmeta",
                      subtitles=[("subs0.srt", "eng"), ("subs1.srt", "chi")])
        assert _values(cmd, "-i")[4] == "chapters.ffmeta" and _values(cmd, "-map_chapters") == ["4"]

    def test_every_input_is_read_as_a_local_file_of_its_own_format(self):
        cmd = _export(dub_path="dub.wav", chapters_path="chapters.ffmeta")
        formats = [ve.LOCAL_MEDIA_FORMATS, "wav", "srt", "ffmetadata"]
        inputs = [i for i, arg in enumerate(cmd) if arg == "-i"]
        assert [cmd[i - 4:i] for i in inputs] == [ve.local_input(f) for f in formats]


@pytest.mark.parametrize("line,seconds", [
    ("out_time_us=2500000\n", 2.5), ("out_time_us=-42667\n", 0.0), ("out_time_us=N/A\n", None),
    ("out_time_ms=2500000\n", None), ("progress=end\n", None), ("[libx264 @ 0x1] frame I:1\n", None)])
def test_progress_seconds_reads_only_the_written_time(line, seconds):
    assert ve.progress_seconds(line) == seconds


@_needs_ffmpeg
@pytest.mark.parametrize("out,burn,picture,tracks", [
    ("out.mp4", False, "vp9", [("aac", "eng"), ("aac", "und"), ("mov_text", "eng"), ("mov_text", "jpn")]),
    ("out.mkv", False, "vp9", [("aac", "eng"), ("opus", None), ("ass", "eng"), ("ass", "jpn")]),
    ("out.mp4", True, "h264", [("aac", "eng"), ("aac", "und")]),
])
def test_export_video_with_real_ffmpeg(tmp_path, out, burn, picture, tracks):
    """An odd-sized VP9 and Opus clip in a folder with the characters a title can bring, with the dub first."""
    import media_inspect
    for encoder in ("libvpx-vp9", "libopus", "libx264"):
        if f" {encoder} " not in _encoders():
            pytest.skip(f"this ffmpeg has no {encoder} encoder")
    folder = tmp_path / "第1集 [1080p] it's {100%}, a;b"
    folder.mkdir()
    src, dub = str(folder / "源, it's.webm"), str(folder / "dub_track.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=65x49:r=10", *_TONE,
                    "-c:v", "libvpx-vp9", "-c:a", "libopus", src], check=True, timeout=60)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *_TONE, dub], check=True, timeout=60)
    cues = "1\n00:00:00,000 --> 00:00:00,800\nhi\n"
    for name in ("subs0", "subs1"):
        (tmp_path / f"{name}.srt").write_text(cues, encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", f"{name}.srt", f"{name}.ass"],
                       cwd=tmp_path, check=True, timeout=60)
    ext = "ass" if burn or out == "out.mkv" else "srt"
    source = media_inspect.analysis_from_probe(media_inspect.run_ffprobe(src), "source.webm")
    cmd = ve.export_video_cmd(src, out, video_codec=source.video_codec, fps=source.fps,
                              audio_codecs=[t.codec for t in source.audio_tracks], burn=burn,
                              subtitles=[(f"subs0.{ext}", "eng"), (f"subs1.{ext}", "jpn")][:1 if burn else 2],
                              dub_path=dub, dub_language="eng", dub_first=True)
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr[-800:]
    video, *others = media_inspect.run_ffprobe(str(tmp_path / out))["streams"]
    assert (video["codec_name"], video["width"], video["height"]) == (picture, *((64, 48) if burn else (65, 49)))
    assert [(s["codec_name"], s.get("tags", {}).get("language")) for s in others] == tracks
    on = [s["codec_type"] for s in others if s["disposition"]["default"]]
    assert on == (["audio"] if burn else ["audio", "subtitle"])


class TestBurnInNeverNeedsNvenc:
    """A card without NVENC (a Tesla V100) must export on the CPU, so no
    burn-in command may name a hardware encoder or decoder."""

    def test_no_burn_in_command_names_a_hardware_codec(self, monkeypatch):
        cmds = []
        monkeypatch.setattr(ve.subprocess, "run", lambda cmd, **k: cmds.append(cmd))
        ve.render_preview_clip("in.mp4", "[ASS]", "out.mp4", 0.0, 5.0)
        assert len(cmds) == 1
        cmds.append(_export(subtitles=[("subs0.ass", "eng")], burn=True))
        flat = " ".join(" ".join(c) for c in cmds)
        assert "nvenc" not in flat and "cuda" not in flat and "-hwaccel" not in flat
        assert all("libx264" in c for c in cmds)


class TestStoredMediaIsReadOnlyAsLocalMedia:
    """A stored file named .mp4 can be an HLS/DASH manifest naming network
    URLs: every ffmpeg that reads the title's media reads it through
    local_input(), right before its -i."""

    @staticmethod
    def _cmds(monkeypatch):
        cmds = []

        def run(cmd, **kw):
            cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        monkeypatch.setattr(subprocess, "run", run)
        return cmds

    def test_preview_clip(self, monkeypatch):
        cmds = self._cmds(monkeypatch)
        ve.render_preview_clip("in.mp4", "[ASS]", "out.mp4", 2.0, 4.0)
        assert len(cmds) == 1
        assert cmds[0][2:6] == ve.local_input(), cmds[0]

    def test_core_audio_extraction_and_slices(self, monkeypatch):
        import audio_extract
        cmds = self._cmds(monkeypatch)
        audio_extract.extract_audio_from_video("in.mp4", "out.wav")
        audio_extract.extract_audio_slice("in.m4a", 1.0, 2.0, "out.wav")
        self._assert_local(cmds, 2)

    def test_hardsub_frames(self, monkeypatch, tmp_path):
        pytest.importorskip("cv2")
        from image_ocr import hardsub_ocr
        cmds = self._cmds(monkeypatch)
        hardsub_ocr.extract_frames("in.mp4", str(tmp_path / "frames"))
        self._assert_local(cmds, 1)

    def test_speech_coverage_decode(self, monkeypatch):
        pytest.importorskip("numpy")
        from services import speech_coverage_service
        cmds = self._cmds(monkeypatch)
        speech_coverage_service._decode_chunk("in.mp3", 0.0, 30.0)
        self._assert_local(cmds, 1)

    @staticmethod
    def _assert_local(cmds, n):
        assert len(cmds) == n
        for cmd in cmds:
            i = cmd.index("-i")
            assert cmd[i - 4:i] == ve.local_input(), cmd
