"""
Hearing a clip's left and right channels apart (stereo_channels.py) in the Benchmark Lab and its
sweep: the channel check on mono, matching and lopsided stereo, the time-based merge of what each
ear heard, the Lab case runner's channel path and its fallback to the mix, the sweep's Channels
row and time estimate, and approving a channel winner without a profile. All audio is synthetic
(tones and noise written by the test); the recogniser is mocked, so no model, GPU or network.
"""
import json
import os
import random
import shutil
import wave

import pytest

import audio_extract
import audio_preprocess
import db
import segment_splitting
import stereo_channels
import whisper_transcribe
from lib.errors import InvalidInputError
from services import benchmark_case_service as cases
from services import benchmark_lab_service as lab
from services import benchmark_sweep_service as sweep
from services import transcribe_options_service

np = pytest.importorskip("numpy")
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="needs real ffmpeg/ffprobe")
RATE = 16000


def _write_wav(path, frames):
    """frames: float array in -1..1, shape (n,) for mono or (n, 2) for stereo."""
    frames = np.asarray(frames, dtype=np.float32)
    channels = 1 if frames.ndim == 1 else frames.shape[1]
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(frames, -1, 1) * 32767).astype("<i2").tobytes())
    return str(path)


def _noise(seconds, seed, level=0.3):
    return np.random.default_rng(seed).uniform(-level, level, int(seconds * RATE))


def _lopsided(seconds=4.0):
    """A voice-like burst in the left ear for the first half, a different, quieter one in the right
    for the second: what a mono mix would blend."""
    n, half = int(seconds * RATE), int(seconds * RATE) // 2
    left, right = np.zeros(n), np.zeros(n)
    left[:half] = _noise(seconds / 2, 1, 0.5)
    right[half:] = _noise(seconds / 2, 2, 0.2)
    return np.stack([left, right], axis=1)


def _words(text, start, end, prob):
    step = (end - start) / len(text)
    return [{"word": ch, "start": start + i * step, "end": start + (i + 1) * step, "probability": prob}
            for i, ch in enumerate(text)]


def _seg(text, start, end, prob=None, confidence=None):
    seg = {"start": start, "end": end, "text": text}
    if prob is not None:
        seg["words"] = _words(text, start, end, prob)
    if confidence is not None:
        seg["confidence"] = confidence
    return seg


@needs_ffmpeg
class TestChannelCheck:
    def test_a_mono_clip_is_heard_as_the_mix(self, tmp_path):
        found = stereo_channels.check(_write_wav(tmp_path / "m.wav", _noise(2, 3)))
        assert found.channels == 1
        assert stereo_channels.plan(stereo_channels.SPLIT, found) == ([], "the clip is mono")
        assert stereo_channels.plan(stereo_channels.LOUDER, found)[0] == []

    def test_stereo_with_the_same_sound_in_both_ears_is_heard_as_the_mix(self, tmp_path):
        same = _noise(2, 4)
        found = stereo_channels.check(_write_wav(tmp_path / "s.wav", np.stack([same, same * 0.98], axis=1)))
        assert found.channels == 2 and found.correlation >= stereo_channels.SAME_SOUND_CORRELATION
        assert stereo_channels.plan(stereo_channels.SPLIT, found) == ([], "its two channels carry the same sound")

    def test_lopsided_stereo_is_heard_ear_by_ear_and_louder_picks_the_louder_side(self, tmp_path):
        found = stereo_channels.check(_write_wav(tmp_path / "l.wav", _lopsided()))
        assert found.channels == 2 and found.correlation < stereo_channels.SAME_SOUND_CORRELATION
        assert found.levels[0] > found.levels[1]
        assert stereo_channels.plan(stereo_channels.SPLIT, found) == ([0, 1], None)
        assert stereo_channels.plan(stereo_channels.LOUDER, found) == ([0], None)
        assert stereo_channels.plan(stereo_channels.MIX, found) == ([], None)

    def test_one_channel_is_cut_out_as_16k_mono(self, tmp_path):
        src = _write_wav(tmp_path / "l.wav", _lopsided())
        out = audio_extract.extract_channel(src, 1, str(tmp_path / "right.wav"))
        with wave.open(out) as w:
            assert (w.getnchannels(), w.getframerate()) == (1, 16000)
            right = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
        half = len(right) // 2
        # The right ear is silent until its burst.
        assert np.abs(right[:half - 800]).max() < 50 < np.abs(right[half + 800:]).max()


class TestMerge:
    def test_one_voice_heard_in_both_ears_is_kept_once_by_word_probability(self):
        left = _seg("你好世界", 0.0, 2.0, prob=0.9)
        right = _seg("你好，世界。", 0.1, 2.1, prob=0.6)
        assert stereo_channels.merge({0: [left], 1: [right]}, (100.0, 900.0)) == [left]
        # The less sure ear loses whichever side it is on.
        right_sure = _seg("你好，世界。", 0.1, 2.1, prob=0.95)
        assert stereo_channels.merge({0: [left], 1: [right_sure]}) == [right_sure]

    def test_without_probabilities_the_louder_ear_keeps_the_duplicate(self):
        left, right = _seg("さようなら", 3.0, 4.0), _seg("さようなら", 3.0, 4.1)
        assert stereo_channels.merge({0: [left], 1: [right]}, (100.0, 900.0)) == [right]

    def test_a_line_heard_on_one_side_only_is_kept(self):
        left = [_seg("안녕하세요", 0.0, 1.0, prob=0.9), _seg("잘 자요", 6.0, 7.0, prob=0.4)]
        right = [_seg("안녕하세요", 0.0, 1.0, prob=0.8), _seg("고마워요", 3.0, 4.0, prob=0.5)]
        merged = stereo_channels.merge({0: left, 1: right})
        assert [s["text"] for s in merged] == ["안녕하세요", "고마워요", "잘 자요"]
        assert merged[0] is left[0]

    def test_overlapping_different_lines_keep_the_more_confident(self):
        left = _seg("今天天气很好", 10.0, 12.0, prob=0.9, confidence=0.4)
        right = _seg("明天会下雨吗", 10.2, 12.0, prob=0.5, confidence=0.8)
        assert stereo_channels.merge({0: [left], 1: [right]}) == [right]

    def test_lines_that_only_brush_at_the_edges_are_both_kept(self):
        left = _seg("一二三四五六", 0.0, 2.0, confidence=0.9)
        right = _seg("七八九十", 1.8, 4.0, confidence=0.2)
        assert stereo_channels.merge({0: [left], 1: [right]}) == [left, right]

    def test_every_kept_line_has_one_ears_words_spelling_its_own_text(self):
        left = [_seg("你好世界", 0.0, 2.0, prob=0.9), _seg("我们走吧", 5.0, 6.0, prob=0.3)]
        right = [_seg("你好世界", 0.05, 2.0, prob=0.5), _seg("我们走吧", 5.0, 6.1, prob=0.7),
                 _seg("等一下", 8.0, 9.0, prob=0.6)]
        merged = stereo_channels.merge({0: left, 1: right})
        assert merged == [left[0], right[1], right[2]]
        for seg in merged:
            assert segment_splitting.encode_line_words(seg["text"], seg["words"]) is not None
            assert all(seg["start"] <= w["start"] and w["end"] <= seg["end"] + 1e-9 for w in seg["words"])

    def test_the_result_depends_on_time_not_list_order(self):
        left = [_seg("你好世界", 0.0, 2.0, prob=0.9), _seg("我们走吧", 5.0, 6.0, prob=0.3), _seg("好的", 9.0, 9.5, prob=0.8)]
        right = [_seg("你好世界", 0.05, 2.0, prob=0.5), _seg("我们走吧", 5.0, 6.1, prob=0.7)]
        expected = stereo_channels.merge({0: left, 1: right})
        shuffled_left, shuffled_right = left[:], right[:]
        random.Random(7).shuffle(shuffled_left)
        shuffled_right.reverse()
        assert stereo_channels.merge({1: shuffled_right, 0: shuffled_left}) == expected

    def test_blank_lines_are_dropped(self):
        assert stereo_channels.merge({0: [_seg("。", 0.0, 1.0)], 1: [_seg("", 0.0, 1.0)]}) == []

    def test_similarity_ignores_punctuation_width_and_case(self):
        assert stereo_channels.text_similarity("Ｈｅｌｌｏ、世界！", "hello世界") == 1.0
        assert stereo_channels.text_similarity("今天天气很好", "明天会下雨吗") < stereo_channels.SAME_TEXT_SIMILARITY


class TestLabOption:
    def test_the_default_is_the_mix_and_other_values_are_refused(self):
        assert transcribe_options_service.resolve_lab_options({})["channel_mode"] == "mix"
        assert transcribe_options_service.resolve_lab_options({"channel_mode": "split"})["channel_mode"] == "split"
        with pytest.raises(InvalidInputError, match="channel_mode"):
            transcribe_options_service.resolve_lab_options({"channel_mode": "both"})


@pytest.fixture
def heard(monkeypatch):
    """A recogniser that hears the left file as one line and the right file as another, and the mix
    as both; records which file each call heard."""
    calls = []

    def fake(path, **kw):
        calls.append(os.path.basename(os.path.dirname(path)) if path.endswith("channel.wav") else "mix")
        if path.endswith("channel.wav") and os.path.basename(os.path.dirname(path)) == "left":
            return [_seg("左边说话", 0.0, 2.0, prob=0.9)]
        if path.endswith("channel.wav"):
            return [_seg("右边回答", 2.0, 4.0, prob=0.8)]
        return [_seg("左边说话右边", 0.0, 4.0, prob=0.4)]
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", fake)
    return calls


def _case(tmp_name, frames):
    os.makedirs(db.BENCHMARK_DIR, exist_ok=True)
    _write_wav(os.path.join(db.BENCHMARK_DIR, tmp_name), frames)
    return {"id": 1, "input_filename": tmp_name, "source_language": "zh", "reference_text": "左边说话右边回答"}


def _cfg(**options):
    return {"engine": "whisper", "model": "large-v3", "options": transcribe_options_service.resolve_lab_options(options)}


@needs_ffmpeg
class TestLabCase:
    def test_split_hears_each_ear_and_merges_by_time(self, isolated_db, heard):
        r = cases.run_transcription(_cfg(channel_mode="split"), _case("l.wav", _lopsided()), use_gpu=False)
        assert r["error"] is None and heard == ["left", "right"]
        assert r["output_text"] == "左边说话右边回答" and r["score"] == 1.0
        assert not r.get("channel_fallback")

    def test_louder_hears_only_the_louder_ear(self, isolated_db, heard):
        r = cases.run_transcription(_cfg(channel_mode="louder"), _case("l.wav", _lopsided()), use_gpu=False)
        assert heard == ["left"] and r["output_text"] == "左边说话"

    def test_a_mono_clip_falls_back_to_the_mix_and_says_so(self, isolated_db, heard):
        r = cases.run_transcription(_cfg(channel_mode="split"), _case("m.wav", _noise(4, 5)), use_gpu=False)
        assert heard == ["mix"] and r["output_text"] == "左边说话右边" and r["channel_fallback"] is True

    def test_the_mix_never_reads_the_channels(self, isolated_db, heard, monkeypatch):
        monkeypatch.setattr(stereo_channels, "check", lambda path: pytest.fail("checked a mix arm's channels"))
        r = cases.run_transcription(_cfg(), _case("l.wav", _lopsided()), use_gpu=False)
        assert heard == ["mix"] and r["channel_fallback"] is False

    def test_vocal_separation_runs_on_each_channel(self, isolated_db, heard, monkeypatch):
        separated = []

        def fake_separate(path, out_path, **kw):
            separated.append(os.path.basename(os.path.dirname(path)))
            return path
        monkeypatch.setattr(audio_preprocess, "separate_vocals", fake_separate)
        r = cases.run_transcription(_cfg(channel_mode="split", separate_vocals_first=True),
                                    _case("l.wav", _lopsided()), use_gpu=False)
        assert r["error"] is None and separated == ["left", "right"] and heard == ["left", "right"]

    def test_one_ear_failing_fails_the_case(self, isolated_db, monkeypatch):
        def fake(path, **kw):
            if os.path.basename(os.path.dirname(path)) == "right":
                raise RuntimeError("decoder broke")
            return [_seg("左边说话", 0.0, 2.0)]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", fake)
        r = cases.run_transcription(_cfg(channel_mode="split"), _case("l.wav", _lopsided()), use_gpu=False)
        assert r["error"] == "decoder broke" and r["output_text"] == ""


def test_the_run_note_counts_clips_heard_as_the_mix():
    counts = {"unreadable": 0, "one_mix": 0}
    for r in ({"channel_fallback": True}, {"channel_fallback": False}, {"channel_fallback": True}, {}):
        lab._count_case(counts, r)
        assert "channel_fallback" not in r
    assert lab._counts_note(counts).startswith("2 clips were mono or had near-identical channels")
    assert lab._counts_note({"unreadable": 0, "one_mix": 0}) is None


class TestSweep:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        import whisper_models
        from services import model_readiness_service
        sweep._store.active["id"] = None
        monkeypatch.setattr(whisper_models, "is_whisper_model_cached", lambda size: True)
        monkeypatch.setattr(model_readiness_service, "separation_ready", lambda *a, **k: True)

    def _clips(self):
        rows = [{"label": f"{t}{i}", "stage": "transcription", "content_type": "audio_drama", "source_language": "zh",
                 "input_filename": f"{t}{i}.wav", "reference_text": "你好", "tier": "application", "set_name": "s",
                 "title": t, "tags": json.dumps([])} for t in "ABCD" for i in range(2)]
        db.create_benchmark_clip_cases(rows)

    def test_channels_is_a_row_with_all_three_values(self, isolated_db, whisper_present):
        self._clips()
        knobs = {k["key"]: k for k in sweep.estimate("s", "zh", use_gpu=False)["knobs"]}
        assert knobs["channel_mode"]["values"] == ["mix", "split", "louder"] and knobs["channel_mode"]["included"]

    def test_split_counts_two_passes_of_everything_and_louder_one(self, isolated_db, whisper_present):
        self._clips()
        plan = sweep._Plan("s", "zh", False)
        setup = lambda **changes: {"engine": "whisper", "model": "large-v3", "changes": changes}  # noqa: E731
        mix = sweep._pass_seconds(setup(), 100.0, plan)
        assert sweep._pass_seconds(setup(channel_mode="louder"), 100.0, plan) == mix
        assert sweep._pass_seconds(setup(channel_mode="split"), 100.0, plan) == pytest.approx(2 * mix)
        separated = sweep._pass_seconds(setup(separate_vocals_first=True), 100.0, plan)
        assert sweep._pass_seconds(setup(separate_vocals_first=True, channel_mode="split"), 100.0, plan) \
            == pytest.approx(2 * separated)

    def _finished(self, changes):
        winner = {"engine": "whisper", "model": "large-v3", "changes": changes, "label": "w"}
        sweep._store.save({"id": "x", "status": "done", "set_name": "s", "language": "zh",
                           "recommendation": {"state": "adopt", "winner": winner, "noise": 0.0, "margin": 0.02,
                                              "tuning": {}, "holdout": None, "tags": [], "case_counts": {}},
                           "decision": None})

    def test_a_channel_winner_is_approved_without_a_profile_and_says_why(self, isolated_db):
        self._finished({"channel_mode": "split", "beam_size": 3})
        pending = sweep.get_sweep()["sweep"]
        assert pending["applies"] is None and "mono mix" in pending["profile_refusal"]
        decided = sweep.decide("approve", "both ears heard")["sweep"]["decision"]
        assert decided["decision"] == "promoted" and decided["profile"] is None
        assert decided["no_profile"] == pending["profile_refusal"]
        assert db.list_presets() == []
        (d,) = db.list_model_decisions(sweep.DECISION_CAPABILITY)
        assert d["decision"] == "promoted" and json.loads(d["scores"])["no_profile"] == decided["no_profile"]
        setup = sweep.list_decisions()["decisions"][0]["setup"]
        assert "Channels split" in setup and "Beam size 3" in setup

    def test_a_winner_without_a_channel_change_still_saves_its_profile(self, isolated_db):
        self._finished({"beam_size": 3})
        pending = sweep.get_sweep()["sweep"]
        assert pending["profile_refusal"] is None and pending["applies"]
        decided = sweep.decide("approve")["sweep"]["decision"]
        assert decided["profile"] and "no_profile" not in decided
        preset = next(p for p in db.list_presets() if p["id"] == decided["profile"]["id"])
        assert json.loads(preset["options_json"]) == {"asr_backend_choice": "whisper", "whisper_size": "large-v3",
                                                      "beam_size": 3}
