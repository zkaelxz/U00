"""
tests/test_dub.py -- dub.py: voice routing per speaker (OmniVoice), dub-track
and narration-track assembly, the removed Edge TTS / Piper / F5-TTS / TADA /
Chatterbox / GPT-SoVITS engines and the clip cache.

pydub and the engines' packages aren't installed in this sandbox (no
ffmpeg-backed audio library, no network, no GPU) -- each is faked at its
own import boundary, the same way other tests here fake faster_whisper or
paddleocr. FakeAudioSegment models just enough of pydub's real API
(silent/from_file/overlay/export/+=/len) to exercise build_dub_track's
and build_narration_track's actual timing/routing/error-isolation logic
for real, not just that the code compiles.
"""
import os
import queue
import re
import sys
import types
import wave
import weakref

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from voice import dub
from voice import dub_narration
from .voice_helpers import speak_with, use_fake_ffmpeg, write_clip
from memory_headroom import HeadroomError
from core import Line


@pytest.fixture(autouse=True)
def ffmpeg(monkeypatch):
    """No real ffmpeg: the narration track is fed to a fake that keeps what it was given."""
    return use_fake_ffmpeg(monkeypatch)


class FakeAudioSegment:
    """Tracks its own "audio" as a list of (kind, ...) tokens instead of
    real samples -- enough to assert what got placed where and in what
    order without decoding anything."""

    def __init__(self, tokens=None):
        self.tokens = tokens or []

    @classmethod
    def silent(cls, duration=0):
        return cls([("silence", duration)])

    @classmethod
    def from_file(cls, path):
        return cls([("clip", path)])

    # No samples: level_clip leaves a fake clip alone.
    channels, frame_rate, sample_width = 1, 16000, 2
    raw_data = b""

    def get_array_of_samples(self):
        return []

    def overlay(self, other, position=0):
        self.tokens.append(("overlay", position, other.tokens))
        return self

    def __add__(self, other):
        return FakeAudioSegment(self.tokens + other.tokens)

    def __getitem__(self, s):
        return FakeAudioSegment([("slice", s.start, s.stop)])

    def __len__(self):
        # A fake clip is treated as this many "ms" long for cursor math --
        # callers set this explicitly via _length when it matters.
        return getattr(self, "_length", 1000)

    def export(self, path, format="wav"):
        with open(path, "w") as f:
            f.write("fake-audio")
        return path


def _unsigned(path):
    """A clip path without its Step 11e content signature:
    dub_clips/line_0000_<hash>.wav -> dub_clips/line_0000.wav."""
    return re.sub(r"_[0-9a-f]{10}(?=\.wav$)", "", path)


def _install_fake_pydub(monkeypatch, clip_lengths=None):
    """clip_lengths: optional {path: ms} so from_file() clips report a
    specific length for narration-track cursor-math tests."""
    clip_lengths = clip_lengths or {}

    class ConfiguredFakeAudioSegment(FakeAudioSegment):
        @classmethod
        def from_file(cls, path):
            seg = cls([("clip", path)])
            # keyed by the unsigned path (.../line_0000.wav), see _unsigned
            seg._length = clip_lengths.get(_unsigned(path), 1000)
            return seg

    fake_module = types.ModuleType("pydub")
    fake_module.AudioSegment = ConfiguredFakeAudioSegment
    monkeypatch.setitem(sys.modules, "pydub", fake_module)
    return ConfiguredFakeAudioSegment


VOICE = {"engine": "omnivoice", "instruct": "female, young adult, moderate pitch"}
# Every speaker label these tests use (None: a line with no speaker) gets a voice.
ALL = {label: dict(VOICE) for label in ("A", "B", "N", None)}


def _fake_omnivoice(calls=None, fail_on=None):
    """Stands in for a voice engine: records (text, instruct),
    raises for the text `fail_on`, otherwise writes a clip."""
    def synth(text, out_path, ref_audio_path=None, ref_text=None, instruct=None):
        if calls is not None:
            calls.append((text, instruct))
        if fail_on is not None and text == fail_on:
            raise RuntimeError("TTS down")
        write_clip(out_path)
    return synth


class TestRemovedEngines:
    """Edge TTS, Piper, F5-TTS, TADA and GPT-SoVITS were removed:
    nothing of them is left to
    call, and anything stored under their names is refused in plain words,
    never silently handed to another engine."""

    @pytest.mark.parametrize("name", ["synthesize_line", "edge_tts_synthesize", "EdgeTTSBlockedError",
                                      "synthesize_line_offline", "piper_voices_dir", "piper_model_path",
                                      "synthesize_line_cloned", "DEFAULT_VOICE_POOL",
                                      "DEFAULT_OFFLINE_VOICE_POOL", "PARALLEL_SAFE_ENGINES",
                                      "synthesize_line_tada", "synthesize_line_chatterbox",
                                      "synthesize_line_gpt_sovits", "_get_tada", "_get_chatterbox",
                                      "GPT_SOVITS_DEFAULT_URL", "TADA_MODEL_ID", "speakers_without_voice"])
    def test_their_code_is_gone(self, name):
        assert not hasattr(dub, name)

    @pytest.mark.parametrize("key,label", [("edge_tts", "Edge TTS"), ("offline", "Piper"),
                                           ("f5tts", "F5-TTS"), ("f5", "F5-TTS"), ("tada", "TADA"),
                                           ("gpt_sovits", "GPT-SoVITS")])
    def test_a_stored_key_gets_the_plain_removal_message(self, key, label):
        assert dub.removed_engine_message(key) == (
            f"The {label} engine was removed. Pick another voice engine.")
        assert dub.engine_refusal(key) == dub.removed_engine_message(key)

    def test_remaining_and_unknown_engines(self):
        for engine in dub.CLONE_ENGINES:
            assert dub.engine_refusal(engine) is None and dub.removed_engine_message(engine) is None
        assert dub.engine_refusal("nope") == "Unknown voice engine."
        assert set(dub.CLONE_ENGINES) == {"omnivoice", "qwen3_tts", "chatterbox"}
        assert dub.DEFAULT_CLONE_ENGINE == "omnivoice"

    def test_engine_blockers_name_the_run_engine_and_each_character(self):
        chars = [{"speaker_label": "A", "character_name": "Lin", "clone_engine": "f5tts"},
                 {"speaker_label": "B", "character_name": "", "clone_engine": "omnivoice"},
                 {"speaker_label": "C", "character_name": "", "clone_engine": None}]
        assert dub.engine_blockers(chars, "omnivoice") == [
            "Lin: The F5-TTS engine was removed. Pick another voice engine."]
        assert dub.engine_blockers(chars, "edge_tts")[0] == (
            "The Edge TTS engine was removed. Pick another voice engine.")
        assert dub.engine_blockers([], "omnivoice") == []

    def test_a_removed_engine_character_gets_no_clone_entry(self, tmp_path):
        chars = [{"speaker_label": "A", "clone_engine": "f5tts", "ref_audio_filename": "a.wav"}]
        assert dub.clone_map_from_characters(chars, str(tmp_path)) == {}

    def test_only_a_clip_named_inside_the_drama_folder_is_cloned(self, tmp_path):
        chars = [{"speaker_label": label, "clone_engine": "chatterbox", "ref_audio_filename": name}
                 for label, name in (("A", "a.wav"), ("B", "voice_refs/b.wav"), ("C", "../other/c.wav"),
                                     ("D", "voice_refs/../../d.wav"), ("E", "C:\\x\\e.wav"))]
        out = dub.clone_map_from_characters(chars, str(tmp_path), default_engine="chatterbox")
        assert {k: v["ref_audio"] for k, v in out.items()} == {
            "A": os.path.join(str(tmp_path), "a.wav"), "B": os.path.join(str(tmp_path), "voice_refs/b.wav")}


class TestFallbackVoices:
    """A speaker with no clip or description of their own is voiced by the
    engine picked for the run, never by a removed stock voice."""

    def test_omnivoice_designs_a_distinct_voice_per_speaker(self, tmp_path):
        out = dub.clone_map_from_characters([], str(tmp_path), default_engine="omnivoice",
                                            speaker_labels=["B", "A", None])
        assert {k: v["engine"] for k, v in out.items()} == {None: "omnivoice", "A": "omnivoice",
                                                            "B": "omnivoice"}
        assert len({v["instruct"] for v in out.values()}) == 3
        assert out[None]["instruct"] == dub.DEFAULT_VOICE_DESCRIPTIONS[0]  # unlabelled sorts first

    def test_a_described_voice_is_not_reused_for_a_fallback_speaker(self, tmp_path):
        chars = [{"speaker_label": "A", "voice_design": dub.DEFAULT_VOICE_DESCRIPTIONS[0]}]
        out = dub.clone_map_from_characters(chars, str(tmp_path), speaker_labels=["A", "B"])
        assert out["A"]["instruct"] == dub.DEFAULT_VOICE_DESCRIPTIONS[0]
        assert out["B"]["instruct"] == dub.DEFAULT_VOICE_DESCRIPTIONS[1]

    def test_a_remembered_voice_another_speaker_here_uses_is_not_shared(self):
        d = dub.DEFAULT_VOICE_DESCRIPTIONS
        chars = [{"speaker_label": "A", "voice_design": d[0]},
                 {"speaker_label": "B", "series_voice_design": d[0]},
                 {"speaker_label": "C", "series_voice_design": d[2]}]
        picks = dub.default_voice_designs(chars, ["A", "B", "C"])
        assert picks["C"] == d[2] and picks["B"] not in (d[0], d[2])

    def test_the_pool_wraps_when_there_are_more_speakers_than_voices(self, tmp_path):
        labels = [f"S{i}" for i in range(len(dub.DEFAULT_VOICE_DESCRIPTIONS) + 1)]
        out = dub.clone_map_from_characters([], str(tmp_path), speaker_labels=labels)
        assert len(out) == len(labels)

    @pytest.mark.parametrize("engine", ["tada", "gpt_sovits"])
    def test_a_removed_run_engine_voices_nobody(self, engine, tmp_path):
        chars = [{"speaker_label": "A", "ref_audio_filename": "a.wav", "ref_text": "hi"}]
        assert dub.clone_map_from_characters(chars, str(tmp_path), default_engine=engine,
                                             speaker_labels=["A", "B", None]) == {}

    def test_a_character_without_its_own_engine_follows_the_runs_engine(self, tmp_path):
        chars = [{"speaker_label": "A", "ref_audio_filename": "a.wav", "ref_text": "hi"},
                 {"speaker_label": "B", "ref_audio_filename": "b.wav", "clone_engine": "tada"}]
        out = dub.clone_map_from_characters(chars, str(tmp_path), default_engine="omnivoice")
        assert out["A"]["engine"] == "omnivoice"
        assert "B" not in out  # its stored engine was removed; engine_blockers refuses the run


class TestNarrationVoiceRouting:
    """Each speaker is voiced by their own clone-map entry."""

    def test_each_speaker_uses_their_own_entry(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        calls = []
        speak_with(monkeypatch, lambda text, out_path, ref_audio_path=None, ref_text=None, instruct=None:
                            calls.append(("omnivoice", text, ref_audio_path, ref_text, instruct))
                            or open(out_path, "w").close())

        lines = [Line(idx=0, start=0, end=1, zh="x", en="Hello", speaker="A"),
                 Line(idx=1, start=1, end=2, zh="y", en="Bye", speaker="B")]
        _, errors = dub_narration.build_narration_track(lines, str(tmp_path), {
            "A": {"engine": "omnivoice", "ref_audio": "/refs/a.wav", "ref_text": "你好"},
            "B": {"engine": "omnivoice", "instruct": "male, low pitch"}})

        assert errors == []
        assert calls == [("omnivoice", "Hello", "/refs/a.wav", "你好", None),
                         ("omnivoice", "Bye", None, None, "male, low pitch")]


class TestBuildNarrationTrack:
    def test_concatenates_clips_with_a_gap_and_sets_line_timing(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch, clip_lengths={
            str(tmp_path / "dub_clips" / "line_0000.wav"): 2000,
            str(tmp_path / "dub_clips" / "line_0001.wav"): 3000,
        })
        speak_with(monkeypatch, lambda text, out_path, **kwargs: open(out_path, "w").close())

        # Different speakers, so each line is its own TTS call (same-speaker
        # lines would share one -- see TestNarrationTTSUnits).
        lines = [Line(idx=0, start=0, end=0, zh="x", en="First", speaker="A"),
                 Line(idx=1, start=0, end=0, zh="y", en="Second", speaker="B")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)

        assert lines[0].start == 0.0
        assert lines[0].end == 2.0
        assert lines[1].start == 2.35        # 2000ms clip + 350ms gap
        assert lines[1].end == 5.35

    def test_a_blank_line_advances_the_cursor_by_nothing_and_records_a_point_in_time(self, tmp_path, monkeypatch):
        _install_fake_pydub(monkeypatch)
        lines = [Line(idx=0, start=0, end=0, zh="x", en="")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        assert lines[0].start == lines[0].end == 0.0

    def test_a_failed_line_still_advances_the_timeline_with_a_silent_gap(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, _fake_omnivoice(fail_on="fails"))

        lines = [Line(idx=0, start=0, end=0, zh="x", en="fails", speaker="A"),
                 Line(idx=1, start=0, end=0, zh="y", en="speaks", speaker="B")]
        out_path, errors = dub_narration.build_narration_track(lines, str(tmp_path), ALL)

        assert len(errors) == 1
        assert lines[0].end == pytest.approx(0.35)
        assert lines[1].start == pytest.approx(0.35)


class _PcmClip:
    """A clip with real sample bytes: 1000 frames a second, so a frame is a millisecond.
    Every clip made is kept in `alive` (weakly), to see how many are in memory at once."""
    alive = weakref.WeakSet()
    frame_rate, channels, sample_width = 1000, 1, 2

    def __init__(self, raw_data, frame_rate=1000):
        self.raw_data, self.frame_rate = raw_data, frame_rate
        _PcmClip.alive.add(self)

    @classmethod
    def from_file(cls, path):
        with open(path, "rb") as f:
            data = f.read()
        if data.startswith(b"RATE2000"):
            return cls(data[8:], frame_rate=2000)
        return cls(data)

    def set_frame_rate(self, rate):
        # Keeps every other frame, or doubles each: enough to see the clip was brought to the track's rate.
        frames = [self.raw_data[i:i + 2] for i in range(0, len(self.raw_data), 2)]
        if rate > self.frame_rate:
            return _PcmClip(b"".join(f * (rate // self.frame_rate) for f in frames), frame_rate=rate)
        return _PcmClip(b"".join(frames[::self.frame_rate // rate]), frame_rate=rate)

    def get_array_of_samples(self):
        return []

    def __len__(self):
        return round(1000 * len(self.raw_data) / 2 / self.frame_rate)


def _pcm_pydub(monkeypatch):
    module = types.ModuleType("pydub")
    module.AudioSegment = _PcmClip
    monkeypatch.setitem(sys.modules, "pydub", module)


def _speak_bytes(monkeypatch, by_text, fail_on=()):
    """Each line's clip holds by_text[text]; a text in fail_on fails."""
    def synth(text, out_path, **kwargs):
        if text in fail_on:
            raise RuntimeError("TTS down")
        with open(out_path, "wb") as f:
            f.write(by_text[text])
    speak_with(monkeypatch, synth)


class TestStreamedNarrationTrack:
    """Every track is fed to ffmpeg one clip at a time, whatever the book's length: joining it
    in memory first needed about three times the audio (some 12 GB for a 24-hour book), and
    pydub's export left a WAV of up to 4 GB in the system temp folder when it failed."""

    def _lines(self, *texts):
        return [Line(idx=i, start=0, end=0, zh="x", en=t, speaker=f"S{i}") for i, t in enumerate(texts)]

    def _voices(self, n):
        return {f"S{i}": dict(VOICE) for i in range(n)}

    def test_clips_and_gaps_go_to_ffmpeg_as_raw_samples_in_order(self, monkeypatch, tmp_path, ffmpeg):
        _pcm_pydub(monkeypatch)
        one, two = b"\x01\x00" * 100, b"\x02\x00" * 50  # 100 ms and 50 ms
        _speak_bytes(monkeypatch, {"One.": one, "Two.": two})
        lines = self._lines("One.", "Two.")
        out, errors = dub_narration.build_narration_track(lines, str(tmp_path), self._voices(2))
        gap = b"\x00\x00" * dub_narration.CLIP_GAP_MS
        assert errors == [] and bytes(ffmpeg.fed) == one + gap + two + gap
        cmd = ffmpeg.cmd
        assert cmd[cmd.index("-f") + 1] == "s16le" and cmd[cmd.index("-ar") + 1] == "1000"
        assert cmd[cmd.index("-ac") + 1] == "1" and cmd[cmd.index("-i") + 1] == "pipe:0"
        assert "-af" not in cmd and cmd[-1] == str(tmp_path / "narration_track.flac.part")
        assert open(out, "rb").read() == b"fLaC" and not os.path.exists(cmd[-1])
        assert [(ln.start, ln.end) for ln in lines] == [(0.0, 0.1), (0.45, 0.5)]

    def test_memory_holds_one_clip_at_a_time(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        texts = [f"Line {i}." for i in range(30)]
        _speak_bytes(monkeypatch, {t: bytes([i + 1, 0]) * 40 for i, t in enumerate(texts)})
        most = []
        use_fake_ffmpeg(monkeypatch, on_write=lambda chunk: most.append(len(_PcmClip.alive)))
        _PcmClip.alive.clear()
        dub_narration.build_narration_track(self._lines(*texts), str(tmp_path), self._voices(30))
        assert most and max(most) <= 1

    def test_a_clip_in_another_format_is_brought_to_the_tracks(self, monkeypatch, tmp_path, ffmpeg):
        _pcm_pydub(monkeypatch)
        one = b"\x01\x00" * 10
        other = b"RATE2000" + b"\x02\x00\x03\x00" * 10  # 2000 frames a second
        _speak_bytes(monkeypatch, {"One.": one, "Two.": other})
        dub_narration.build_narration_track(self._lines("One.", "Two."), str(tmp_path), self._voices(2))
        gap = b"\x00\x00" * dub_narration.CLIP_GAP_MS
        assert bytes(ffmpeg.fed) == one + gap + b"\x02\x00" * 10 + gap

    def test_a_slower_pace_is_ffmpegs_atempo(self, monkeypatch, tmp_path, ffmpeg):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        dub_narration.build_narration_track(self._lines("One."), str(tmp_path), self._voices(1), pace=0.92)
        assert ffmpeg.cmd[ffmpeg.cmd.index("-af") + 1] == "atempo=0.9200"

    def test_an_ffmpeg_failure_says_what_ffmpeg_said_and_keeps_the_old_track(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        (tmp_path / "narration_track.flac").write_bytes(b"old")
        part = str(tmp_path / "narration_track.flac.part")
        ffmpeg = use_fake_ffmpeg(monkeypatch, returncode=1, stderr=f"{part}: No space left on device".encode())
        with pytest.raises(RuntimeError) as caught:
            dub_narration.build_narration_track(self._lines("One."), str(tmp_path), self._voices(1))
        assert "narration_track.flac.part: No space left on device" in str(caught.value)
        assert str(tmp_path) not in str(caught.value)
        assert (tmp_path / "narration_track.flac").read_bytes() == b"old"
        assert not os.path.exists(part) and ffmpeg.proc.returncode is not None

    def test_ffmpeg_that_stops_reading_ends_the_run_with_its_reason(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        texts = [f"Line {i}." for i in range(5)]
        _speak_bytes(monkeypatch, {t: b"\x01\x00" * 10 for t in texts})
        ffmpeg = use_fake_ffmpeg(monkeypatch, returncode=1, stderr=b"disk full", stop_after=20)
        with pytest.raises(RuntimeError, match="disk full"):
            dub_narration.build_narration_track(self._lines(*texts), str(tmp_path), self._voices(5))
        assert len(ffmpeg.fed) == 20 and ffmpeg.proc.killed
        assert not os.path.exists(tmp_path / "narration_track.flac.part")

    def test_a_cut_short_stream_is_an_error_even_if_ffmpeg_exits_0(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        use_fake_ffmpeg(monkeypatch, stop_after=4)
        with pytest.raises(RuntimeError, match="could not write"):
            dub_narration.build_narration_track(self._lines("One."), str(tmp_path), self._voices(1))
        assert not os.path.exists(tmp_path / "narration_track.flac")

    def test_a_stop_mid_stream_kills_ffmpeg_and_leaves_no_part_file(self, monkeypatch, tmp_path, ffmpeg):
        _pcm_pydub(monkeypatch)
        texts = [f"Line {i}." for i in range(3)]
        _speak_bytes(monkeypatch, {t: b"\x01\x00" * 10 for t in texts})
        real_level = dub_narration.level_clip
        calls = []

        def killed_on_the_second_clip(clip):
            calls.append(clip)
            if len(calls) == 2:
                open(tmp_path / "narration_track.flac.part", "wb").write(b"half")
                raise _Killed()
            return real_level(clip)
        monkeypatch.setattr(dub_narration, "level_clip", killed_on_the_second_clip)
        with pytest.raises(_Killed):
            dub_narration.build_narration_track(self._lines(*texts), str(tmp_path), self._voices(3))
        assert ffmpeg.proc.killed and ffmpeg.proc.returncode is not None
        assert not os.path.exists(tmp_path / "narration_track.flac.part")

    def test_a_part_file_left_by_a_killed_run_is_removed_by_the_next(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        (tmp_path / "narration_track.flac.part").write_bytes(b"half of a long book")
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        seen = []
        use_fake_ffmpeg(monkeypatch, on_write=lambda c: seen.append(
            os.path.exists(tmp_path / "narration_track.flac.part")))
        dub_narration.build_narration_track(self._lines("One."), str(tmp_path), self._voices(1))
        assert seen and not any(seen)

    def test_nothing_is_written_to_the_system_temp_folder(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        dirs = []
        real = dub_narration.tempfile.TemporaryFile

        def temporary_file(*args, **kwargs):
            dirs.append(kwargs.get("dir"))
            return real(*args, **kwargs)
        monkeypatch.setattr(dub_narration.tempfile, "TemporaryFile", temporary_file)
        dub_narration.build_narration_track(self._lines("One."), str(tmp_path), self._voices(1))
        assert dirs == [str(tmp_path)]

    def test_a_hung_ffmpeg_is_stopped_after_the_time_limit(self, monkeypatch, tmp_path):
        import threading
        unblocked = threading.Event()

        class _Hung:
            returncode = None

            class stdin:
                @staticmethod
                def write(chunk):
                    unblocked.wait(5)
                    raise BrokenPipeError(32, "Broken pipe")

                @staticmethod
                def close():
                    pass

            def kill(self):
                unblocked.set()

            def wait(self, timeout=None):
                self.returncode = -9
                return -9
        monkeypatch.setattr(dub_narration, "_start_ffmpeg", lambda cmd, stderr: _Hung())
        stream = dub_narration._FlacStream(str(tmp_path / "t.flac"), 1.0, str(tmp_path), timeout=0.05)
        with pytest.raises(RuntimeError, match="took more than"):
            stream.add(_PcmClip(b"\x01\x00" * 10), 0)
        assert unblocked.is_set()


    def test_time_spent_reading_the_clips_does_not_count_toward_the_limit(self, ffmpeg, tmp_path):
        """The limit is for a hung ffmpeg; a long book's clips take hours to read on their own."""
        import time
        stream = dub_narration._FlacStream(str(tmp_path / "t.flac"), 1.0, str(tmp_path), timeout=1.0)
        at = 0
        for _ in range(3):
            # Together longer than the limit, but each pass leaves a loaded runner room to stall in
            # the counted part without reaching it.
            time.sleep(0.4)  # reading and levelling the next clip
            at += len(stream.add(_PcmClip(b"\x01\x00" * 10), at))
        stream.finish(at)
        assert not ffmpeg.proc.killed and (tmp_path / "t.flac").read_bytes() == b"fLaC"

    def test_the_track_takes_the_highest_format_of_its_clips(self, monkeypatch, tmp_path, ffmpeg):
        """The first clip's format used to set the track's, so a better later clip lost quality."""
        _pcm_pydub(monkeypatch)
        one, other = b"\x01\x00" * 10, b"RATE2000" + b"\x02\x00" * 20
        _speak_bytes(monkeypatch, {"One.": one, "Two.": other})

        def header(path):
            if not os.path.exists(path):
                return None
            return (2000, 1, 2) if "line_0001" in path else (1000, 1, 2)
        monkeypatch.setattr(dub_narration, "_wav_format", header)
        dub_narration.build_narration_track(self._lines("One.", "Two."), str(tmp_path), self._voices(2))
        gap = b"\x00\x00" * (2 * dub_narration.CLIP_GAP_MS)
        assert ffmpeg.cmd[ffmpeg.cmd.index("-ar") + 1] == "2000"
        assert bytes(ffmpeg.fed) == b"\x01\x00\x01\x00" * 10 + gap + b"\x02\x00" * 20 + gap

    def test_a_part_file_a_killed_ffmpeg_still_holds_is_removed_once_it_lets_go(self, monkeypatch, tmp_path):
        from lib import atomic_write
        part = tmp_path / "narration_track.flac.part"
        part.write_bytes(b"half")
        real_remove, tries = os.remove, []

        def held_twice(path):
            tries.append(path)
            if len(tries) <= 2:
                err = PermissionError(13, "in use")
                err.winerror = 32
                raise err
            real_remove(path)
        monkeypatch.setattr(atomic_write, "_ON_WINDOWS", True)
        monkeypatch.setattr(atomic_write.os, "remove", held_twice)
        dub_narration.remove_partial_track(str(tmp_path))
        assert not part.exists() and len(tries) == 3

    def test_a_part_file_that_stays_held_does_not_stop_the_next_run(self, monkeypatch, tmp_path, ffmpeg):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        held = tmp_path / "narration_track.flac.part"
        held.write_bytes(b"half")
        real = dub_narration.remove_file

        def still_held(path):
            if path == str(held):
                raise PermissionError(13, "in use")
            real(path)
        monkeypatch.setattr(dub_narration, "remove_file", still_held)
        out, errors = dub_narration.build_narration_track(self._lines("One."), str(tmp_path), self._voices(1))
        assert errors == [] and open(out, "rb").read() == b"fLaC"
        assert re.fullmatch(r"narration_track\.flac\.[0-9a-f]{8}\.part", os.path.basename(ffmpeg.cmd[-1]))
        assert sorted(os.listdir(tmp_path)) == ["dub_clips", "narration_track.flac", "narration_track.flac.part"]
        monkeypatch.setattr(dub_narration, "remove_file", real)
        dub_narration.remove_partial_track(str(tmp_path))
        assert not held.exists()

    def test_only_the_tracks_own_part_files_are_removed(self, tmp_path):
        for name in ("narration_track.flac.part", "narration_track.flac.0123abcd.part", "notes.part",
                     "narration_track.flac", "narration_track.flac.ZZZ.part"):
            (tmp_path / name).write_bytes(b"x")
        dub_narration.remove_partial_track(str(tmp_path))
        assert sorted(os.listdir(tmp_path)) == ["narration_track.flac", "narration_track.flac.ZZZ.part", "notes.part"]


class _Logged:
    def __init__(self):
        self.lines = []

    def info(self, msg, *args):
        self.lines.append(("info", msg % args))

    def warning(self, msg, *args):
        self.lines.append(("warning", msg % args))


class TestNarrationRunLog:
    """A book's narration runs for hours, so its log shows what was reused, memory and disk
    as it goes, the track's length against what the clips add up to, and an ffmpeg limit hit."""

    def _run(self, monkeypatch, tmp_path, texts=("One.", "Two."), **kw):
        import applog
        logged = _Logged()
        monkeypatch.setattr(applog, "get_logger", lambda: logged)
        lines = [Line(idx=i, start=0, end=0, zh="x", en=t, speaker=f"S{i}") for i, t in enumerate(texts)]
        dub_narration.build_narration_track(lines, str(tmp_path), {f"S{i}": dict(VOICE) for i in range(len(texts))},
                                            **kw)
        return logged.lines

    def test_a_rerun_logs_its_clips_as_reused_and_the_track_length(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 100, "Two.": b"\x02\x00" * 50})
        # These clips hold bare samples, without the header a saved clip is known by.
        monkeypatch.setattr(dub_narration, "_wav_format", lambda path: (1000, 1, 2) if os.path.exists(path) else None)
        monkeypatch.setattr(dub_narration, "_track_duration_ms", lambda path: 850)
        first = self._run(monkeypatch, tmp_path)
        assert first[0][1].startswith("Narration started: 2 clips, 0 reused from an earlier run, 2 to speak")
        again = self._run(monkeypatch, tmp_path)
        assert again[0][1].startswith("Narration started: 2 clips, 2 reused from an earlier run, 0 to speak")
        # 100 ms + 50 ms of clips and two 350 ms gaps.
        assert again[-1][0] == "info" and "0h 00m long, expected 0h 00m" in again[-1][1]
        assert "free disk" in again[-1][1] and str(tmp_path) not in "".join(m for _, m in again)

    def test_a_track_far_from_its_expected_length_is_a_warning(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 100, "Two.": b"\x02\x00" * 50})
        monkeypatch.setattr(dub_narration, "_track_duration_ms", lambda path: 425)
        level, line = self._run(monkeypatch, tmp_path)[-1]
        assert level == "warning" and "(-50%, more than 5% off)" in line

    def test_a_log_that_cannot_be_written_does_not_stop_the_narration(self, monkeypatch, tmp_path):
        import applog
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        monkeypatch.setattr(dub_narration, "PROGRESS_LOG_SECONDS", 0)

        def full_disk():
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(applog, "get_logger", full_disk)
        lines = [Line(idx=0, start=0, end=0, zh="x", en="One.", speaker="S0")]
        out, errors = dub_narration.build_narration_track(lines, str(tmp_path), {"S0": dict(VOICE)}, pace=0.8)
        assert os.path.exists(out) and errors == [] and lines[0].end == pytest.approx(0.01 / 0.8)

    def test_memory_and_disk_are_logged_through_the_run(self, monkeypatch, tmp_path):
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10, "Two.": b"\x02\x00" * 10})
        monkeypatch.setattr(dub_narration, "PROGRESS_LOG_SECONDS", 0)
        progress = [m for _, m in self._run(monkeypatch, tmp_path)
                    if m.startswith(("Narration speaking clips", "Narration joining clips"))]
        assert [m.split(":")[0] for m in progress] == ["Narration speaking clips"] * 2 + ["Narration joining clips"] * 2
        assert progress[-1].startswith("Narration joining clips: 2 of 2 after 0h 00m; process memory ")
        assert "free RAM" in progress[-1] and "free disk" in progress[-1]

    def test_the_ffmpeg_limit_is_logged_and_says_the_clips_are_kept(self, monkeypatch, tmp_path):
        import threading
        unblocked = threading.Event()

        class _Hung:
            returncode = None

            class stdin:
                @staticmethod
                def write(chunk):
                    unblocked.wait(5)
                    raise BrokenPipeError(32, "Broken pipe")

                @staticmethod
                def close():
                    pass

            def kill(self):
                unblocked.set()

            def wait(self, timeout=None):
                self.returncode = -9
                return -9
        _pcm_pydub(monkeypatch)
        _speak_bytes(monkeypatch, {"One.": b"\x01\x00" * 10})
        monkeypatch.setattr(dub_narration, "_start_ffmpeg", lambda cmd, stderr: _Hung())
        real = dub_narration._FlacStream
        monkeypatch.setattr(dub_narration, "_FlacStream", lambda *a, **kw: real(*a, timeout=0.05, **kw))
        import applog
        logged = _Logged()
        monkeypatch.setattr(applog, "get_logger", lambda: logged)
        with pytest.raises(RuntimeError, match="clips are kept"):
            dub_narration.build_narration_track(
                [Line(idx=0, start=0, end=0, zh="x", en="One.", speaker="S0")], str(tmp_path), {"S0": dict(VOICE)})
        assert logged.lines[-1][0] == "warning"
        assert logged.lines[-1][1].startswith("Narration stopped by the 0h 00m ffmpeg wait limit")


class TestTrackFormat:
    def _wav(self, path, rate, channels, width):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(b"\x00" * (channels * width * 10))
        return str(path)

    def test_the_highest_rate_channels_and_width_are_taken_from_the_headers(self, tmp_path):
        paths = [self._wav(tmp_path / "a.wav", 24000, 1, 2), self._wav(tmp_path / "b.wav", 44100, 1, 2),
                 self._wav(tmp_path / "c.wav", 22050, 2, 3)]
        (tmp_path / "d.wav").write_bytes(b"not a wav")
        assert dub_narration._track_format([*paths, str(tmp_path / "d.wav"), str(tmp_path / "gone.wav")]) == (44100, 2, 3)

    def test_no_readable_header_leaves_it_to_the_first_clip(self, tmp_path):
        (tmp_path / "d.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunk")
        assert dub_narration._track_format([str(tmp_path / "d.wav")]) is None


class TestRemoveUnusedClips:
    def test_keeps_named_clips_in_either_slash_and_everything_not_a_line_clip(self, tmp_path):
        clips = tmp_path / "dub_clips"
        clips.mkdir()
        names = ["line_0000_aaaaaaaaaa.wav", "line_0001-0003_bbbbbbbbbb.wav", "line_0004_cccccccccc.wav",
                 "line_0005_dddddddddd.wav", "voice_spec_x.json", "line_0006_eeeeeeeeee.partial.wav", "mine.wav"]
        for n in names:
            (clips / n).write_bytes(b"x")
        (clips / "line_0007_ffffffffff.wav").mkdir()
        removed = dub_narration.remove_unused_clips(str(tmp_path), [
            "dub_clips/line_0000_aaaaaaaaaa.wav", "dub_clips\\line_0001-0003_bbbbbbbbbb.wav", None, ""])
        assert removed == 2
        assert sorted(os.listdir(clips)) == sorted([
            "line_0000_aaaaaaaaaa.wav", "line_0001-0003_bbbbbbbbbb.wav", "voice_spec_x.json",
            "line_0006_eeeeeeeeee.partial.wav", "mine.wav", "line_0007_ffffffffff.wav"])

    def test_no_clips_folder_is_nothing_to_do(self, tmp_path):
        assert dub_narration.remove_unused_clips(str(tmp_path), []) == 0

    def test_a_linked_clips_folder_or_clip_is_never_followed(self, tmp_path):
        """Only the title's own folder is cleaned: a dub_clips that leads elsewhere, or a clip
        that is a link, is left with what it points at."""
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "line_0000_aaaaaaaaaa.wav").write_bytes(b"x")
        title = tmp_path / "title"
        title.mkdir()
        try:
            os.symlink(elsewhere, title / "dub_clips", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("this system can't make symlinks")
        assert dub_narration.remove_unused_clips(str(title), []) == 0
        assert os.listdir(elsewhere) == ["line_0000_aaaaaaaaaa.wav"]

        other = tmp_path / "other"
        other.mkdir()
        clips = other / "dub_clips"
        clips.mkdir()
        os.symlink(elsewhere / "line_0000_aaaaaaaaaa.wav", clips / "line_0001_bbbbbbbbbb.wav")
        assert dub_narration.remove_unused_clips(str(other), []) == 0
        assert os.path.islink(clips / "line_0001_bbbbbbbbbb.wav")
        assert os.listdir(elsewhere) == ["line_0000_aaaaaaaaaa.wav"]


class TestMostlyFailedNarration:
    """A run where most lines fail (an engine that would not start) keeps the title's track,
    rather than replacing a good narration with one that is mostly silence."""

    def _lines(self, n):
        return [Line(idx=i, start=0, end=0, zh="x", en=f"Line {i}.", speaker=f"S{i}") for i in range(n)]

    def test_more_than_half_failed_keeps_the_previous_track_and_says_how_many(self, monkeypatch, tmp_path, ffmpeg):
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, lambda text, out_path, **kw: (_ for _ in ()).throw(RuntimeError("down"))
                   if text != "Line 0." else open(out_path, "w").close())
        (tmp_path / "narration_track.flac").write_bytes(b"old")
        lines = self._lines(3)
        with pytest.raises(RuntimeError) as caught:
            dub_narration.build_narration_track(lines, str(tmp_path), {f"S{i}": dict(VOICE) for i in range(3)})
        assert str(caught.value) == ("Narration failed on 2 of 3 lines, so the previous track was kept. "
                                     + dub.VENV_LINE_FAILED)
        assert (tmp_path / "narration_track.flac").read_bytes() == b"old" and ffmpeg.cmd is None

    def test_with_no_track_yet_it_says_none_was_made(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        with pytest.raises(RuntimeError, match=r"^Narration failed on 400 of 400 lines, so no track was made\."):
            dub_narration.build_narration_track(self._lines(400), str(tmp_path), {})

    def test_half_failed_still_makes_the_track(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, _fake_omnivoice(fail_on="Line 1."))
        _, errors = dub_narration.build_narration_track(
            self._lines(2), str(tmp_path), {f"S{i}": dict(VOICE) for i in range(2)})
        assert len(errors) == 1 and (tmp_path / "narration_track.flac").exists()

    def test_the_job_result_counts_every_failed_line(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, _fake_omnivoice(fail_on="Line 0."))
        lines = self._lines(1) + [Line(idx=i, start=0, end=0, zh="x", en=f"Line {i}.", speaker="T")
                                  for i in range(1, 50)]
        q = queue.Queue()
        dub_narration.build_narration_subprocess_worker(
            lines, str(tmp_path), {"S0": dict(VOICE), "T": dict(VOICE)}, q)
        kind, result = _final_item(q)
        assert kind == "ok" and result["failed_count"] == len(result["errors"]) == 1


class TestNarrateOriginalLanguage:
    """Step 26c: novel narration can speak the drama's own source text
    (narrate_original) instead of always speaking the translation."""

    def test_original_mode_speaks_source_text_not_translation(self, timed, tmp_path):
        lines = [Line(idx=0, start=0, end=0, zh="你好", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL, narrate_original=True)
        assert timed.synth == ["你好"]

    def test_translation_mode_still_speaks_the_translation_by_default(self, timed, tmp_path):
        lines = [Line(idx=0, start=0, end=0, zh="你好", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        assert timed.synth == ["Hello"]

    def test_original_mode_generates_audio_with_no_translation_at_all(self, timed, tmp_path):
        """Exit condition: narration still works with no ln.en in original
        mode -- only the exported bilingual subtitle needs it (warned
        about at the UI level, see tabs/workspace_tab.py)."""
        lines = [Line(idx=0, start=0, end=0, zh="你好世界", en="", speaker="A")]
        out_path, errors = dub_narration.build_narration_track(lines, str(tmp_path), ALL, narrate_original=True)
        assert timed.synth == ["你好世界"]
        assert errors == []
        assert lines[0].dub_filename is not None

    def test_a_line_with_no_source_text_is_still_treated_as_blank_in_original_mode(self, timed, tmp_path):
        lines = [Line(idx=0, start=0, end=0, zh="", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL, narrate_original=True)
        assert timed.synth == []
        assert lines[0].start == lines[0].end == 0.0

    def test_switching_narration_language_changes_the_clip_cache_signature_even_with_identical_text(
            self, timed, tmp_path):
        """Isolates the signature's explicit language marker: even when the
        source and translated text happen to be identical (e.g. a proper
        noun), switching narration language must still regenerate the
        clip rather than silently reusing the other mode's cached audio."""
        lines_translation = [Line(idx=0, start=0, end=0, zh="Amy", en="Amy", speaker="A")]
        dub_narration.build_narration_track(lines_translation, str(tmp_path), ALL)
        translation_clip = lines_translation[0].dub_filename

        lines_original = [Line(idx=0, start=0, end=0, zh="Amy", en="Amy", speaker="A")]
        dub_narration.build_narration_track(lines_original, str(tmp_path), ALL, narrate_original=True,
                                  source_language="zh")
        original_clip = lines_original[0].dub_filename

        assert translation_clip != original_clip
        assert len(timed.synth) == 2  # both actually (re)synthesized, neither reused the other

    def test_original_mode_splits_unit_timing_by_the_source_text_length(self, monkeypatch, tmp_path):
        """A unit joining two same-speaker lines splits its one clip's time
        proportionally by whichever text was actually spoken."""
        _install_fake_pydub(monkeypatch, clip_lengths={
            str(tmp_path / "dub_clips" / "line_0000-0001.wav"): 1000,
        })
        speak_with(monkeypatch, lambda text, out_path, **kwargs: open(out_path, "w").close())
        # Source text lengths are 1:3 -- very different from the (unused)
        # English lengths, so a pass that still split by ln.en would fail.
        lines = [Line(idx=0, start=0, end=0, zh="a", en="Same length", speaker="A"),
                 Line(idx=1, start=0, end=0, zh="bbb", en="Same length", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL, narrate_original=True, source_language="zh")
        assert lines[0].end < lines[1].end
        # roughly 1/4 vs 3/4 of the clip -- not a 50/50 split
        assert lines[0].end < 0.4

    def test_original_mode_speaks_the_source_text(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        calls = []
        speak_with(monkeypatch, _fake_omnivoice(calls))
        lines = [Line(idx=0, start=0, end=0, zh="你好", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL, narrate_original=True, source_language="zh")
        assert [text for text, _ in calls] == ["你好"]

    def test_translation_mode_speaks_the_translation(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        calls = []
        speak_with(monkeypatch, _fake_omnivoice(calls))
        lines = [Line(idx=0, start=0, end=0, zh="你好", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        assert [text for text, _ in calls] == ["Hello"]

    def test_original_mode_narration_lines_still_export_bilingual_subtitles(self, timed, tmp_path):
        import subtitle_formats
        lines = [Line(idx=0, start=0, end=0, zh="你好", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL, narrate_original=True, source_language="zh")
        vtt = subtitle_formats.lines_to_vtt(lines, field="bilingual")
        assert "Hello" in vtt
        assert "你好" in vtt


class TestNarrationChaptersOriginalLanguage:
    def test_original_mode_uses_source_text_for_titles_and_voiced_filter(self):
        lines = [Line(idx=0, start=0.0, end=1.0, zh="第一章", en="", speaker="N"),
                 Line(idx=1, start=1.0, end=2.0, zh="正文内容", en="Body text", speaker="N")]
        chapters = dub_narration.narration_chapters(lines, narrate_original=True)
        assert chapters[0][1] == "第一章"

    def test_translation_mode_is_unaffected(self):
        lines = [Line(idx=0, start=0.0, end=1.0, zh="第一章", en="Chapter One", speaker="N")]
        chapters = dub_narration.narration_chapters(lines)
        assert chapters[0][1] == "Chapter One"


class TestCloneEngineOriginalLanguages:
    """Which engines are confirmed to speak zh/ja/ko well, gating novel
    narration's original-language mode in the Workspace character-engine
    picker."""

    def test_omnivoice_supports_all_three(self):
        for lang in ("zh", "ja", "ko"):
            assert dub.clone_engine_supports_language("omnivoice", lang)

    def test_a_language_outside_the_table_is_not_confirmed(self):
        assert not dub.clone_engine_supports_language("omnivoice", "en")

    def test_removed_engines_are_not_gated_here_but_still_refused(self):
        # engine_refusal, not the language table, is what stops them.
        for engine in ("tada", "gpt_sovits"):
            assert dub.clone_engine_supports_language(engine, "ko")
            assert dub.engine_refusal(engine)


def _final_item(result_queue):
    """The worker's last queue item, past the ("progress", ...) items ahead of it."""
    items = []
    while not result_queue.empty():
        items.append(result_queue.get_nowait())
    return items[-1]


class TestNarrationSubprocessWorker:
    """build_narration_subprocess_worker() is the entry point
    job_launch.start_process_job() runs in its own OS process, so a real
    mid-run Cancel can terminate it. That is safe to hard-stop because each
    clip writes to its own file and build_narration_track reuses any clip
    left by a prior partial run. Tested here as a plain function call;
    background_jobs.py's own tests cover the actual multiprocessing."""

    def test_narration_worker_runs_build_narration_track(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch, clip_lengths={
            str(tmp_path / "dub_clips" / "line_0000.wav"): 2000,
        })
        speak_with(monkeypatch, lambda text, out_path, **kwargs: open(out_path, "w").close())

        lines = [Line(idx=0, start=0, end=0, zh="x", en="First")]
        result_queue = queue.Queue()
        dub_narration.build_narration_subprocess_worker(
            lines, str(tmp_path), ALL, result_queue)
        outcome = _final_item(result_queue)

        # only build_narration_track rewrites .start/.end onto the lines
        assert lines[0].end == 2.0
        assert outcome[0] == "ok"

    def test_reports_progress_for_each_clip_before_the_result(self, monkeypatch, tmp_path):
        # A long book stayed at 0% and showed "may be stalled" until it jumped to done.
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, lambda text, out_path, **kwargs: open(out_path, "w").close())
        lines = [Line(idx=i, start=0, end=0, zh="x", en=f"Sentence {i}.", speaker="AB"[i % 2]) for i in range(3)]
        result_queue = queue.Queue()
        dub_narration.build_narration_subprocess_worker(lines, str(tmp_path), ALL, result_queue)
        items = []
        while not result_queue.empty():
            items.append(result_queue.get_nowait())
        progress = [i for i in items if i[0] == "progress"]
        assert items[-1][0] == "ok"
        assert len(progress) >= 2
        fractions = [i[1] for i in progress]
        assert fractions == sorted(fractions) and 0 < fractions[0] and fractions[-1] < 1.0

    def test_a_qwen_clip_with_no_transcript_is_heard_by_whisper_first(self, monkeypatch, tmp_path):
        """Qwen3-TTS clones from the speaker embedding alone without one (its weaker mode)."""
        import whisper_models
        import whisper_transcribe
        _install_fake_pydub(monkeypatch)
        heard, released, sent = [], [], []

        def transcribe(path, model_size, **kw):
            heard.append((os.path.basename(path), model_size, kw["language"], kw["beam_size"], kw["use_gpu"],
                          kw["local_model_path"]))
            return [{"text": "你好，"}, {"text": "我在这里。"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", transcribe)
        monkeypatch.setattr(whisper_models, "release_whisper_models", lambda: released.append(heard[:]))

        def speak(engine, requests, workdir):
            for i, r in enumerate(requests):
                sent.append((r["ref_text"], bool(released)))
                open(r["out"], "w").close()
                yield i, None
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        clones = {"A": {"engine": "qwen3_tts", "ref_audio": str(tmp_path / "a.wav"), "ref_text": ""},
                  "B": {"engine": "qwen3_tts", "ref_audio": str(tmp_path / "a.wav"), "ref_text": ""},
                  "C": {"engine": "qwen3_tts", "ref_audio": str(tmp_path / "c.wav"), "ref_text": "Typed."}}
        lines = [Line(idx=i, start=0, end=0, zh="x", en=f"Line {i}.", speaker=s) for i, s in enumerate("ABC")]
        result_queue = queue.Queue()
        dub_narration.build_narration_subprocess_worker(lines, str(tmp_path), clones, result_queue, use_gpu=True,
                                                        clip_whisper={"local_model_path": "/models/whisper"})
        outcome = _final_item(result_queue)
        # One clip, heard once, with the app's model, folder and beam, in the clip's own language.
        assert heard == [("a.wav", "large-v3", None, 5, True, "/models/whisper")]
        assert sent == [("你好，我在这里。", True), ("你好，我在这里。", True), ("Typed.", True)]
        assert outcome[1]["clip_transcripts"] == {"A": "你好，我在这里。", "B": "你好，我在这里。"}

    def test_a_clip_whisper_cannot_hear_keeps_the_embedding_only_mode(self, monkeypatch, tmp_path):
        import whisper_models
        import whisper_transcribe
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
        released = []
        monkeypatch.setattr(whisper_models, "release_whisper_models", lambda: released.append(1))
        clones = {"A": {"engine": "qwen3_tts", "ref_audio": "a.wav", "ref_text": ""},
                  "B": {"engine": "omnivoice", "instruct": "female"}}
        assert dub_narration.fill_clip_transcripts(clones, use_gpu=False) == {}
        assert clones["A"]["ref_text"] == "" and released == [1]

    def test_no_whisper_when_its_model_is_not_on_this_pc(self, monkeypatch, tmp_path):
        import whisper_transcribe
        _install_fake_pydub(monkeypatch)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda *a, **k: pytest.fail("heard"))
        speak_with(monkeypatch, lambda text, out_path, **kw: open(out_path, "w").close())
        clones = {"A": {"engine": "qwen3_tts", "ref_audio": str(tmp_path / "a.wav"), "ref_text": ""}}
        result_queue = queue.Queue()
        dub_narration.build_narration_subprocess_worker([Line(idx=0, start=0, end=0, zh="x", en="Hi.", speaker="A")],
                                                        str(tmp_path), clones, result_queue, clip_whisper=None)
        outcome = _final_item(result_queue)
        assert outcome[0] == "ok" and outcome[1]["clip_transcripts"] == {} and clones["A"]["ref_text"] == ""

    def test_no_whisper_when_every_clip_has_its_transcript(self, monkeypatch):
        import whisper_transcribe
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda *a, **k: pytest.fail("heard"))
        clones = {"A": {"engine": "qwen3_tts", "ref_audio": "a.wav", "ref_text": "Typed."},
                  "B": {"engine": "chatterbox", "ref_audio": "b.wav", "ref_text": ""}}
        assert dub_narration.fill_clip_transcripts(clones, use_gpu=True) == {}

    def test_reports_an_exception_instead_of_raising(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        monkeypatch.setattr(dub_narration, "build_narration_track",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

        lines = [Line(idx=0, start=0, end=1, zh="x", en="Hello", speaker="A")]
        result_queue = queue.Queue()
        dub_narration.build_narration_subprocess_worker(lines, str(tmp_path), ALL, result_queue)

        kind, name, message, trace = _final_item(result_queue)
        assert (kind, name, message) == ("error", "RuntimeError", "boom")
        assert "RuntimeError" in trace


# ---------------------------------------------------------------------------
# Step 11c/11d/11e
# ---------------------------------------------------------------------------

class _TimedAudio(FakeAudioSegment):
    """A fake clip as long as its own file, so a synthesized clip's length can
    depend on its text."""

    @classmethod
    def from_file(cls, path):
        seg = cls([("clip", path)])
        with wave.open(path) as w:
            seg._length = w.getnframes() * 1000 // w.getframerate()
        return seg


@pytest.fixture
def timed(monkeypatch):
    """Fake pydub + TTS: every character of a line's text is 100ms of
    speech. Returns the list of TTS texts."""
    fake_module = types.ModuleType("pydub")
    fake_module.AudioSegment = _TimedAudio
    monkeypatch.setitem(sys.modules, "pydub", fake_module)
    record = types.SimpleNamespace(synth=[], fake=None)

    def fake_synth(text, out_path, ref_audio_path=None, ref_text=None, instruct=None):
        record.synth.append(text)
        write_clip(out_path, len(text) * 100)

    speak_with(monkeypatch, fake_synth)
    record.fake = fake_synth
    return record


def _line(idx, text, start=0.0, end=1.0, speaker="A"):
    return Line(idx=idx, start=start, end=end, zh="x", en=text, speaker=speaker)











class _Killed(BaseException):
    """Stands in for Cancel killing the narration process mid-run -- not an
    Exception, so the per-unit error handling can't catch it."""


class TestClipCacheFollowsTheText:
    """A clip is reused only while the text and voice it was made
    from are unchanged."""

    def test_editing_a_dubbed_line_re_voices_it(self, timed, tmp_path):
        lines = [_line(0, "Helo there")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        stale = lines[0].dub_filename

        lines[0].en = "Hello there"  # typo fixed after dubbing
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)

        assert timed.synth == ["Helo there", "Hello there"]
        assert lines[0].dub_filename != stale

    def test_changing_a_characters_voice_re_voices_their_lines(self, timed, tmp_path):
        lines = [_line(0, "x" * 10)]
        dub_narration.build_narration_track(lines, str(tmp_path), {"A": {**VOICE, "instruct": "female, low pitch"}})
        dub_narration.build_narration_track(lines, str(tmp_path), {"A": {**VOICE, "instruct": "male, high pitch"}})
        assert len(timed.synth) == 2

    def test_a_replaced_reference_clip_re_voices_their_lines(self, timed, tmp_path):
        # "Replace clip" in the voice bank, then applying it again, writes the new clip under
        # the same file name with the same transcript.
        ref = tmp_path / "voicebank_3_A.wav"
        ref.write_bytes(b"old voice")
        voices = {"A": {"engine": "omnivoice", "ref_audio": str(ref), "ref_text": "嗯"}}
        lines = [_line(0, "Hello there")]
        dub_narration.build_narration_track(lines, str(tmp_path), voices)
        ref.write_bytes(b"the new voice")
        dub_narration.build_narration_track(lines, str(tmp_path), voices)
        assert timed.synth == ["Hello there", "Hello there"]

    def test_the_same_clip_in_another_folder_reuses_the_clips(self, tmp_path):
        # A restored title has a new folder; its clips need not be spoken again.
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        for folder in ("one", "two"):
            (tmp_path / folder / "ref.wav").write_bytes(b"same voice")
        signatures = {dub.clip_signature("Hi.", dub._voice_for_signature(
            {"engine": "omnivoice", "ref_audio": str(tmp_path / folder / "ref.wav"), "ref_text": ""}))
            for folder in ("one", "two")}
        assert len(signatures) == 1

    def test_a_cancelled_run_still_resumes_from_its_finished_clips(self, timed, monkeypatch, tmp_path):
        # One speaker per line: lines of the same speaker share one narration unit.
        voices = {f"S{i}": dict(VOICE) for i in range(4)}
        lines = [_line(i, f"Line {i}.", i, i + 1, speaker=f"S{i}") for i in range(4)]
        real_synth = timed.fake

        def killed_on_line_2(text, out_path, **kwargs):
            if text == "Line 2.":
                raise _Killed()
            real_synth(text, out_path, **kwargs)
        speak_with(monkeypatch, killed_on_line_2)
        with pytest.raises(_Killed):
            dub_narration.build_narration_track(lines, str(tmp_path), voices)
        assert timed.synth == ["Line 0.", "Line 1."]

        speak_with(monkeypatch, real_synth)
        fresh = [_line(i, f"Line {i}.", i, i + 1, speaker=f"S{i}") for i in range(4)]
        _, errors = dub_narration.build_narration_track(fresh, str(tmp_path), voices)
        assert errors == []
        assert timed.synth == ["Line 0.", "Line 1.", "Line 2.", "Line 3."]  # 0 and 1 reused
        assert all(ln.dub_filename for ln in fresh)

    def test_a_kill_after_partial_bytes_still_leaves_no_corrupted_cache_file(
            self, timed, monkeypatch, tmp_path):
        """Not the test above (which raises before any file exists at all)
        -- this covers the real Step 29 bug shape: the synth call has
        already written some bytes (e.g. a wave/soundfile placeholder
        header) to its out_path before being killed. Before the fix, that
        landed straight on clip_path and survived as a corrupted-but-
        loadable clip; now it can only ever land on a .partial.wav."""
        fixture_synth = timed.fake

        def killed_after_writing_a_header(text, out_path, **kwargs):
            with open(out_path, "w") as f:
                f.write("only-a-header")
            raise _Killed()
        speak_with(monkeypatch, killed_after_writing_a_header)

        lines = [_line(0, "Hello")]
        with pytest.raises(_Killed):
            dub_narration.build_narration_track(lines, str(tmp_path), ALL)

        clips_dir = tmp_path / "dub_clips"
        assert all(f.endswith(".partial.wav") for f in os.listdir(clips_dir))

        speak_with(monkeypatch, fixture_synth)
        fresh = [_line(0, "Hello")]
        _, errors = dub_narration.build_narration_track(fresh, str(tmp_path), ALL)
        assert errors == []
        assert timed.synth == ["Hello"]  # retried for real, not reused as the corrupted clip
        assert fresh[0].dub_filename is not None

    def test_an_edited_narration_unit_is_re_voiced_too(self, timed, tmp_path):
        lines = [Line(idx=0, start=0, end=0, zh="x", en="Helo.", speaker="N")]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        lines[0].en = "Hello."
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        assert timed.synth == ["Helo.", "Hello."]
        dub_narration.build_narration_track(lines, str(tmp_path), ALL)
        assert timed.synth == ["Helo.", "Hello."]  # unchanged -- reused


class TestHostedCloningRemoved:
    """Step 11d: nothing references the removed hosted cloning engine
    except the characters.elevenlabs_voice_id column (kept on purpose, as
    the record of how existing audio was made) and the message shown to a
    character that was cloned with it."""

    ALLOWED = ("elevenlabs_voice_id", "previously cloned via ElevenLabs")
    SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "node_modules", ".claude", "library"}

    def test_no_references_remain(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        found = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in self.SKIP_DIRS]
            for name in filenames:
                path = os.path.join(dirpath, name)
                if path == os.path.abspath(__file__):
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except (UnicodeDecodeError, OSError):
                    continue
                for n, line in enumerate(text.splitlines(), 1):
                    if "elevenlabs" in line.lower() and not any(a in line for a in self.ALLOWED):
                        found.append(f"{os.path.relpath(path, root)}:{n}: {line.strip()}")
        assert found == []

    def test_a_character_cloned_with_it_narrates_without_crashing(self, timed, isolated_db, tmp_path):
        did = isolated_db.create_drama(title_en="Old dub")
        isolated_db.upsert_character(did, "A", elevenlabs_voice_id="v1")
        chars = isolated_db.list_characters(did)
        clone_map = dub.clone_map_from_characters(chars, str(tmp_path), speaker_labels=["A"])
        lines = [_line(0, "x" * 10)]
        _, errors = dub_narration.build_narration_track(lines, str(tmp_path), clone_map)
        # the hosted id is ignored: a designed voice from the run's engine, no clone
        assert errors == [] and timed.synth == ["x" * 10]
        assert set(clone_map["A"]) == {"engine", "instruct"}


class TestDubWorkerArgumentBinding:
    """background_jobs appends result_queue as the LAST positional argument
    (`args=(*args, result_queue)`), but build_narration_subprocess_worker
    declares result_queue before its keyword-default parameters, so callers
    must bind narrate_original/source_language by keyword (functools.partial);
    passing them positionally puts the real queue in the wrong slot."""

    def test_queue_lands_in_result_queue_when_extras_are_bound_by_keyword(self):
        import functools
        import inspect
        queue = object()
        bound = functools.partial(dub_narration.build_narration_subprocess_worker,
                                  narrate_original=True, source_language="ja")
        positional = ([], "/d", {})
        call = inspect.signature(bound).bind(*positional, queue)
        call.apply_defaults()  # partial-bound keywords show up as defaults
        assert call.arguments["result_queue"] is queue
        assert call.arguments["narrate_original"] is True
        assert call.arguments["source_language"] == "ja"



class TestHeadroomRefusalStopsTheRun:
    """A refused model load fails every later unit the same way, so the run
    stops once with the plain message instead of reporting success with N
    identical errors, and the existing track is not overwritten."""
    MESSAGE = "Not loading OmniVoice: Keep free graphics memory would be broken."

    @staticmethod
    def _refuse(text, out_path, **kw):
        raise HeadroomError(TestHeadroomRefusalStopsTheRun.MESSAGE)

    def _lines(self):
        return [Line(idx=0, start=0, end=1, zh="x", en="One", speaker="A"),
                Line(idx=1, start=1, end=2, zh="y", en="Two", speaker="A")]

    def test_narration_track_raises_and_keeps_the_old_track(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, self._refuse)
        track = tmp_path / "narration_track.wav"
        track.write_text("old-track")
        with pytest.raises(HeadroomError, match="Keep free graphics memory"):
            dub_narration.build_narration_track(self._lines(), str(tmp_path), ALL)
        assert track.read_text() == "old-track"

    def test_the_worker_reports_the_message_as_a_failed_job(self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        speak_with(monkeypatch, self._refuse)
        q = queue.Queue()
        dub_narration.build_narration_subprocess_worker(self._lines(), str(tmp_path), ALL, q)
        kind, name, message, _trace = _final_item(q)
        assert (kind, name) == ("error", "HeadroomError")
        assert "Keep free graphics memory" in message


class TestVenvEngines:
    """Qwen3-TTS runs in a venv of its own (voice_venv): the narration speaks every line
    that needs it in one batch, and only fixed sentences reach the line errors."""

    QWEN = {"engine": "qwen3_tts", "ref_audio": "/clips/a.wav", "ref_text": "嗯"}

    def _batch(self, monkeypatch, events):
        from voice import voice_venv
        seen = {}
        monkeypatch.setattr(voice_venv, "is_ready", lambda engine: True)
        monkeypatch.setattr(dub, "_cuda_available", lambda: False)

        def run_batch(engine, items, workdir, timeout, own_group):
            seen.update(engine=engine, items=items, own_group=own_group)
            for event in events(items):
                yield event
        monkeypatch.setattr(voice_venv, "run_batch", run_batch)
        return seen

    def test_events_become_fixed_sentences(self, monkeypatch, tmp_path):
        def events(items):
            yield {"loaded": True}
            open(items[0]["out"], "w").close()
            yield {"done": "0"}
            yield {"failed": "1", "error": "x", "detail": "Error in C:\\Users\\me\\x.wav"}
            yield {"returncode": 0, "timed_out": False, "cancelled": False, "dropped": 0,
                   "unanswered": ["2"]}
        seen = self._batch(monkeypatch, events)
        requests = [{"text": t, "out": str(tmp_path / f"{i}.wav"), "language": "zh",
                     "ref_audio": "/clips/a.wav", "ref_text": "嗯"} for i, t in enumerate("abc")]
        out = list(dub.speak_in_venv("qwen3_tts", requests, str(tmp_path)))
        assert out == [(0, None), (1, dub.VENV_LINE_FAILED), (2, dub.VENV_LINE_FAILED)]
        assert seen["own_group"] is False
        assert [it["id"] for it in seen["items"]] == ["0", "1", "2"]

    def test_a_model_that_cannot_load_fails_every_line_with_the_start_message(self, monkeypatch,
                                                                              tmp_path):
        def events(items):
            yield {"fatal": "x", "detail": "ImportError: transformers"}
            yield {"returncode": 0, "timed_out": False, "cancelled": False, "dropped": 0,
                   "unanswered": ["0", "1"]}
        self._batch(monkeypatch, events)
        requests = [{"text": "a", "out": str(tmp_path / f"{i}.wav"), "language": "en",
                     "ref_audio": "/r.wav"} for i in range(2)]
        expected = "The Qwen3-TTS engine could not start. Check it in Diagnostics."
        assert list(dub.speak_in_venv("qwen3_tts", requests, str(tmp_path))) == [
            (0, expected), (1, expected)]

    def test_a_venv_that_is_not_ready_never_starts(self, monkeypatch, tmp_path):
        from voice import voice_venv
        monkeypatch.setattr(voice_venv, "is_ready", lambda engine: False)
        monkeypatch.setattr(dub, "_cuda_available", lambda: False)
        monkeypatch.setattr(voice_venv, "run_batch", lambda *a, **k: pytest.fail("started"))
        out = list(dub.speak_in_venv("qwen3_tts", [{"text": "a", "out": "o", "language": "en",
                                                    "ref_audio": "/r.wav"}], str(tmp_path)))
        assert out == [(0, "The Qwen3-TTS engine could not start. Check it in Diagnostics.")]

    def test_narration_speaks_venv_lines_in_one_batch_and_keeps_finished_clips(
            self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        batches = []

        def speak(engine, requests, workdir):
            batches.append((engine, [(r["text"], r["language"]) for r in requests]))
            for i, r in enumerate(requests):
                if r["text"] == "Bad":
                    open(r["out"], "w").close()      # a partial left by a failed line
                    yield i, dub.VENV_LINE_FAILED
                else:
                    write_clip(r["out"])
                    yield i, None
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        clones = {"A": dict(self.QWEN), "B": dict(VOICE)}
        lines = [Line(idx=0, start=0, end=0, zh="", en="Hello.", speaker="A"),
                 Line(idx=1, start=0, end=0, zh="", en="Other.", speaker="B"),
                 Line(idx=2, start=0, end=0, zh="", en="Bad", speaker="A")]
        _, errors = dub_narration.build_narration_track(lines, str(tmp_path), clones)
        # One batch per engine, so each model loads once.
        assert sorted(engine for engine, _ in batches) == ["omnivoice", "qwen3_tts"]
        qwen = [b for b in batches if b[0] == "qwen3_tts"]
        assert len(qwen) == 1 and all(language == "en" for _, language in qwen[0][1])
        assert errors == [{"line_idx": 2, "error": dub.VENV_LINE_FAILED}]
        clips = sorted(os.listdir(tmp_path / "dub_clips"))
        assert not any(name.endswith(".partial.wav") for name in clips)
        # The next run reuses what this one finished and asks again only for the failure.
        batches.clear()
        dub_narration.build_narration_track(lines, str(tmp_path), clones)
        assert [(engine, [text for text, _ in texts]) for engine, texts in batches] == [
            ("qwen3_tts", ["Bad"])]

    def test_original_language_narration_tells_the_engine_the_source_language(
            self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        seen = []

        def speak(engine, requests, workdir):
            for i, r in enumerate(requests):
                seen.append(r["language"])
                open(r["out"], "w").close()
                yield i, None
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        lines = [Line(idx=0, start=0, end=0, zh="こんにちは", en="Hello", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), {"A": dict(self.QWEN)},
                                            narrate_original=True, source_language="ja")
        assert seen == ["ja"]


class TestVenvEngineEdges:
    QWEN = TestVenvEngines.QWEN

    def test_a_voice_description_reaches_the_batch_items(self, monkeypatch, tmp_path):
        from voice import voice_venv
        monkeypatch.setattr(dub, "_cuda_available", lambda: False)
        monkeypatch.setattr(voice_venv, "is_ready", lambda engine: True)
        seen = []

        def run_batch(engine, items, workdir, timeout, own_group):
            seen.extend(items)
            yield {"done": "0"}
        monkeypatch.setattr(voice_venv, "run_batch", run_batch)
        requests = [{"text": "a", "out": str(tmp_path / "0.wav"), "language": "en",
                     "ref_audio": None, "instruct": "female, low pitch"}]
        assert list(dub.speak_in_venv("omnivoice", requests, str(tmp_path))) == [(0, None)]
        assert seen[0]["instruct"] == "female, low pitch" and seen[0]["ref_audio"] is None

    def test_a_designed_voice_in_narration_sends_its_description_and_no_clip(
            self, monkeypatch, tmp_path):
        _install_fake_pydub(monkeypatch)
        seen = []

        def speak(engine, requests, workdir):
            for i, r in enumerate(requests):
                seen.append((engine, r["instruct"], r["ref_audio"]))
                open(r["out"], "w").close()
                yield i, None
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        lines = [Line(idx=0, start=0, end=0, zh="", en="Hello.", speaker="A")]
        dub_narration.build_narration_track(lines, str(tmp_path), {"A": dict(VOICE)})
        assert seen == [("omnivoice", VOICE["instruct"], None)]

    def test_a_removed_engine_unit_says_so_in_plain_words(self, tmp_path):
        recorded = []
        unit = {"error": None, "clip_path": str(tmp_path / "none.wav"), "clone": {"engine": "edge_tts"}}
        dub_narration._generate_units([unit], lambda u, e: recorded.append(e), "en", str(tmp_path))
        assert recorded == [dub.engine_refusal("edge_tts")]
        unit["clone"] = {}
        recorded.clear()
        dub_narration._generate_units([unit], lambda u, e: recorded.append(e), "en", str(tmp_path))
        assert recorded == ["Unknown voice engine."]

    def test_no_torch_in_the_app_skips_the_vram_check(self, monkeypatch, tmp_path):
        from voice import voice_venv
        def no_torch():
            raise ModuleNotFoundError("No module named 'torch'")
        monkeypatch.setattr(dub, "_cuda_available", no_torch)
        monkeypatch.setattr(voice_venv, "is_ready", lambda engine: True)

        def run_batch(engine, items, workdir, timeout, own_group):
            open(items[0]["out"], "w").close()
            yield {"done": "0"}
        monkeypatch.setattr(voice_venv, "run_batch", run_batch)
        requests = [{"text": "a", "out": str(tmp_path / "0.wav"), "language": "en",
                     "ref_audio": "/r.wav"}]
        assert list(dub.speak_in_venv("qwen3_tts", requests, str(tmp_path))) == [(0, None)]

    def _narrate(self, monkeypatch, tmp_path, order, clones, lines):
        _install_fake_pydub(monkeypatch)

        def speak(engine, requests, workdir):
            for i, r in enumerate(requests):
                order.append(("venv", r["text"]))
                open(r["out"], "w").close()
                yield i, None
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        return dub_narration.build_narration_track(lines, str(tmp_path), clones)

    def test_a_clip_that_cannot_be_moved_into_place_fails_with_the_fixed_sentence(
            self, monkeypatch, tmp_path):
        real = os.replace

        def locked(src, dst):
            if src.endswith(".partial.wav"):
                raise PermissionError(f"[WinError 32] in use: {src}")
            real(src, dst)
        monkeypatch.setattr(dub_narration.os, "replace", locked)
        lines = [Line(idx=0, start=0, end=0, zh="", en="One.", speaker="A")]
        with pytest.raises(RuntimeError) as caught:
            self._narrate(monkeypatch, tmp_path, [], {"A": dict(self.QWEN)}, lines)
        assert str(caught.value).endswith(f"lines, so no track was made. {dub.VENV_LINE_FAILED}")
        assert "WinError" not in str(caught.value)

    def test_a_spec_left_by_a_cancelled_run_is_removed(self, monkeypatch, tmp_path):
        clips = tmp_path / "dub_clips"
        clips.mkdir()
        (clips / "voice_spec_abc.json").write_text("{}", encoding="utf-8")
        lines = [Line(idx=0, start=0, end=0, zh="", en="One.", speaker="A")]
        self._narrate(monkeypatch, tmp_path, [], {"A": dict(self.QWEN)}, lines)
        assert not (clips / "voice_spec_abc.json").exists()


class TestSpeakSample:
    def test_a_spoken_sample_lands_at_its_path_and_leaves_no_partial(self, monkeypatch, tmp_path):
        def speak(engine, requests, workdir):
            open(requests[0]["out"], "w").close()
            yield 0, None
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        out = str(tmp_path / "s.wav")
        assert dub_narration.speak_sample("Hi", {"engine": "omnivoice", "instruct": "calm"}, out, "en") is None
        assert os.listdir(tmp_path) == ["s.wav"]

    def test_a_failed_sample_returns_the_fixed_error_and_removes_the_partial(self, monkeypatch, tmp_path):
        def speak(engine, requests, workdir):
            open(requests[0]["out"], "w").close()
            yield 0, dub.VENV_LINE_FAILED
        monkeypatch.setattr(dub_narration, "speak_in_venv", speak)
        out = str(tmp_path / "s.wav")
        assert dub_narration.speak_sample("Hi", {"engine": "qwen3_tts"}, out, "en") == dub.VENV_LINE_FAILED
        assert os.listdir(tmp_path) == []

    def test_an_engine_that_was_removed_says_so(self, tmp_path):
        out = dub_narration.speak_sample("Hi", {"engine": "tada"}, str(tmp_path / "s.wav"), "en")
        assert "removed" in out
