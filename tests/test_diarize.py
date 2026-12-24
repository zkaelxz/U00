"""
tests/test_diarize.py -- diarize.py.

Regression coverage for a real reported crash: `Pipeline.from_pretrained()
got an unexpected keyword argument 'use_auth_token'`. Newer pyannote.audio
(3.1+) renamed that kwarg to `token`, following huggingface_hub's own
rename, and rejects the old name outright with a TypeError rather than
just deprecation-warning on it. diarize() now tries `token=` first and
falls back to `use_auth_token=` for older installs that don't know the
new name either.
"""
import sys
import os
import queue

import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from diarization import diarize
from diarization.diarize_nemotron import missing_packages as _REAL_NEMOTRON_MISSING  # imported before conftest swaps it


@pytest.fixture(autouse=True)
def _restore_stubbed_modules():
    """_stub_pyannote() below replaces sys.modules entries directly
    (a plain function, not a fixture, so it can be called with no
    monkeypatch in scope) -- without this, a stub it installs (soundfile
    in particular, now that Step 4g's vocal-separation chunking also
    needs the real module elsewhere in the same test process) leaks into
    every test that runs after it, in this file or any other."""
    originals = {name: sys.modules.get(name) for name in ("soundfile", "pyannote", "pyannote.audio")}
    yield
    for name, mod in originals.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


class _FakeDiarizationResult:
    def __init__(self, turns):
        self._turns = turns

    def itertracks(self, yield_label=True):
        for start, end, speaker in self._turns:
            yield type("Turn", (), {"start": start, "end": end})(), None, speaker

    def labels(self):
        return sorted({speaker for _, _, speaker in self._turns})


class _FakeDiarizeOutput4x:
    """Mimics pyannote.audio 4.x's DiarizeOutput dataclass: pipeline(audio)
    returns this wrapper instead of an Annotation directly, with the
    actual Annotation-like result on .speaker_diarization. Calling
    .itertracks() on THIS object (as 3.x code would, unchanged) raises
    AttributeError, which is exactly the real reported break.

    speaker_embeddings: Step 8's optional per-speaker voice fingerprints,
    one row per label in .speaker_diarization.labels() order -- only
    present on a real pyannote 4.x DiarizeOutput, never on 3.x's plain
    Annotation, which is exactly what extract_speaker_embeddings() checks
    for via getattr."""
    def __init__(self, annotation, speaker_embeddings=None):
        self.speaker_diarization = annotation
        if speaker_embeddings is not None:
            self.speaker_embeddings = speaker_embeddings


def _stub_pyannote(accepted_kwarg, turns, wrap_4x_output=False,
                   fake_frames=None, fake_sample_rate=16000):
    """Builds a fake pyannote.audio module whose Pipeline.from_pretrained
    only accepts one specific auth kwarg name -- raising TypeError for
    the other, the same way a real version-mismatched install would.
    Also stubs soundfile (not installed in this sandbox -- no GPU, no
    network) since diarize() always pre-loads the audio through it now.

    wrap_4x_output: when True, the fake pipeline's call returns a
    _FakeDiarizeOutput4x wrapping the result (pyannote.audio 4.x's
    actual return shape) instead of the Annotation-like result directly
    (3.x's shape).

    fake_frames: the numpy array soundfile.read() should return, shaped
    (frames, channels) the way its own always_2d=True does -- defaults
    to one silent mono frame for tests that don't care about the exact
    waveform."""
    import types
    import numpy as np

    if fake_frames is None:
        fake_frames = np.zeros((1, 1), dtype="float32")

    calls = {"kwarg_used": None, "audio_arg": None}

    class FakePipeline:
        @staticmethod
        def from_pretrained(model_name, **kwargs):
            if accepted_kwarg not in kwargs:
                bad = next(iter(kwargs))
                raise TypeError(
                    f"Pipeline.from_pretrained() got an unexpected keyword argument '{bad}'")
            calls["kwarg_used"] = accepted_kwarg

            def _call(audio, num_speakers=None):
                calls["audio_arg"] = audio
                result = _FakeDiarizationResult(turns)
                return _FakeDiarizeOutput4x(result) if wrap_4x_output else result
            return _call

    fake_module = types.ModuleType("pyannote.audio")
    fake_module.Pipeline = FakePipeline
    sys.modules["pyannote.audio"] = fake_module
    # Also register the parent package so `from pyannote.audio import Pipeline` resolves.
    parent = types.ModuleType("pyannote")
    parent.audio = fake_module
    sys.modules["pyannote"] = parent

    fake_soundfile = types.ModuleType("soundfile")
    fake_soundfile.read = lambda path, dtype="float32", always_2d=True: (fake_frames, fake_sample_rate)
    sys.modules["soundfile"] = fake_soundfile

    return calls


class TestDiarizeTokenKwargCompatibility:
    def test_uses_new_token_kwarg_when_accepted(self):
        pytest.importorskip("torch")
        calls = _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")])
        result = diarize.diarize("/fake/audio.wav", "hf_xxx")
        assert calls["kwarg_used"] == "token"
        assert result == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]

    def test_falls_back_to_use_auth_token_for_older_installs(self):
        """The exact reported bug: an install where only the OLD kwarg
        name works. This must not raise -- it should fall back and
        actually complete the diarization run."""
        pytest.importorskip("torch")
        calls = _stub_pyannote("use_auth_token", turns=[(0.0, 2.0, "SPEAKER_00"),
                                                          (2.0, 4.0, "SPEAKER_01")])
        result = diarize.diarize("/fake/audio.wav", "hf_xxx")
        assert calls["kwarg_used"] == "use_auth_token"
        assert len(result) == 2
        assert result[1]["speaker"] == "SPEAKER_01"

    def test_num_speakers_passed_through(self):
        pytest.importorskip("torch")
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")])
        # Just confirming this doesn't raise with num_speakers set --
        # the fake pipeline accepts and ignores it, same as the real one
        # would use it as a hint.
        result = diarize.diarize("/fake/audio.wav", "hf_xxx", num_speakers=2)
        assert result == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]


class TestDiarizePyannote4CompatibleOutputShape:
    """Regression coverage for a real breaking change: pyannote.audio 4.x's
    pipeline(audio) call returns a DiarizeOutput dataclass instead of an
    Annotation, so the old code's diarization.itertracks(...) broke with
    an AttributeError (DiarizeOutput has no itertracks). diarize() now
    unwraps .speaker_diarization when present, falling through to the
    result itself when it isn't (3.x's shape)."""

    def test_handles_the_4x_diarizeoutput_wrapper_shape(self):
        pytest.importorskip("torch")
        calls = _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00"),
                                                (1.0, 2.0, "SPEAKER_01")],
                               wrap_4x_output=True)
        result = diarize.diarize("/fake/audio.wav", "hf_xxx")
        assert calls["kwarg_used"] == "token"
        assert result == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"},
                           {"start": 1.0, "end": 2.0, "speaker": "SPEAKER_01"}]

    def test_still_handles_the_3x_plain_annotation_shape(self):
        """Same call, unwrapped result -- must keep working unchanged."""
        pytest.importorskip("torch")
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")], wrap_4x_output=False)
        result = diarize.diarize("/fake/audio.wav", "hf_xxx")
        assert result == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]


class TestDiarizePreloadsAudioWithSoundfile:
    """Step 4b passed a bare audio-path string to pipeline(), which makes
    pyannote.audio 4.x decode it through torchcodec (never an installed
    dependency) -- fixed there by pre-loading with torchaudio.load().
    Step 4c replaces THAT with soundfile.read(): torchaudio's own
    audio-loading path is being phased out upstream, so pinning it to an
    older version is a losing long-term position, and pinning it forever
    is not sustainable either. Every audio_path reaching diarize() is
    always this app's own normalized audio.wav (see
    audio_extract.extract_audio_from_video/extract_audio_slice, both plain 16kHz
    mono PCM WAV), which soundfile (libsndfile-based, no compiled-per-
    FFmpeg-version binary of its own, much less fragile than torchcodec
    on Windows) reads directly. word_align.py's own separate, legitimate
    torchaudio use (Meta's MMS forced-alignment model) is untouched."""

    def test_pipeline_receives_a_waveform_tensor_built_from_soundfile_and_the_right_sample_rate(self):
        torch = pytest.importorskip("torch")
        import numpy as np
        frames = np.array([[0.1], [0.2], [0.3]], dtype="float32")  # 3 frames, 1 channel
        calls = _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")],
                               fake_frames=frames, fake_sample_rate=16000)
        diarize.diarize("/fake/audio.wav", "hf_xxx")
        audio_arg = calls["audio_arg"]
        assert audio_arg["sample_rate"] == 16000
        assert isinstance(audio_arg["waveform"], torch.Tensor)
        assert audio_arg["waveform"].shape == (1, 3)  # (channels, frames)
        assert torch.equal(audio_arg["waveform"], torch.from_numpy(frames.T))

    def test_soundfile_read_is_called_with_the_given_audio_path_and_always_2d(self, monkeypatch):
        pytest.importorskip("torch")
        import types
        import numpy as np
        load_calls = []

        def fake_read(path, dtype="float32", always_2d=True):
            load_calls.append((path, dtype, always_2d))
            return np.zeros((1, 1), dtype="float32"), 16000
        fake_soundfile = types.ModuleType("soundfile")
        fake_soundfile.read = fake_read

        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")])
        monkeypatch.setitem(sys.modules, "soundfile", fake_soundfile)  # overwrite _stub_pyannote's own fake
        diarize.diarize("/fake/audio.wav", "hf_xxx")
        assert load_calls == [("/fake/audio.wav", "float32", True)]


def _final(q):
    """The worker's final tuple, skipping intermediate progress tuples."""
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    return [i for i in items if i[0] != "progress"][-1]


class TestDiarizeSubprocessWorker:
    """Step 4d: diarize_subprocess_worker() is the entry point
    job_launch.start_process_job() runs in its own OS process, so a
    real mid-run Cancel can terminate it (pyannote's pipeline call has no
    cooperative-cancellation checkpoint of its own). Tested here as a
    plain function call against the same fixture pipeline used
    elsewhere in this file -- background_jobs.py's own tests cover the
    actual multiprocessing.Process/cancel machinery -- confirming it
    produces exactly what a direct diarize() call would, and reports an
    exception instead of raising into the (real, separate) process."""

    def test_matches_a_direct_diarize_call_on_success(self):
        pytest.importorskip("torch")
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01")])
        direct_segments, direct_model, direct_embeddings = diarize.diarize(
            "/fake/audio.wav", "hf_xxx", num_speakers=2, return_model=True, return_embeddings=True)

        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01")])
        result_queue = queue.Queue()
        diarize.diarize_subprocess_worker("/fake/audio.wav", "hf_xxx", 2, result_queue)
        outcome = _final(result_queue)

        assert outcome == ("ok", {"segments": direct_segments, "model": direct_model,
                                  "embeddings": direct_embeddings, "device": "cpu",
                                  "fell_back_to_cpu": False, "fallback_reason": None,
                                  "fallback_kind": None})

    def test_reports_an_exception_instead_of_raising(self):
        pytest.importorskip("torch")

        def _boom(model_name, **kwargs):
            raise RuntimeError("pipeline exploded")

        import types
        fake_module = types.ModuleType("pyannote.audio")
        fake_module.Pipeline = types.SimpleNamespace(from_pretrained=_boom)
        sys.modules["pyannote.audio"] = fake_module
        parent = types.ModuleType("pyannote")
        parent.audio = fake_module
        sys.modules["pyannote"] = parent

        result_queue = queue.Queue()
        diarize.diarize_subprocess_worker("/fake/audio.wav", "hf_xxx", None, result_queue)
        outcome = _final(result_queue)
        assert outcome == ("error", "RuntimeError", "pipeline exploded")


class TestAssignSpeakerToLine:
    def test_picks_speaker_with_most_overlap(self):
        segments = [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
                    {"start": 5.0, "end": 10.0, "speaker": "SPEAKER_01"}]
        assert diarize.assign_speaker_to_line(4.0, 6.0, segments) in ("SPEAKER_00", "SPEAKER_01")
        assert diarize.assign_speaker_to_line(0.5, 4.5, segments) == "SPEAKER_00"
        assert diarize.assign_speaker_to_line(6.0, 9.0, segments) == "SPEAKER_01"

    def test_the_speaker_with_most_total_time_wins_over_the_longest_single_turn(self):
        # A: three 0.8 s turns (2.4 s in all); B: one 1.5 s turn.
        segments = [{"start": 0.0, "end": 0.8, "speaker": "A"},
                    {"start": 0.8, "end": 2.3, "speaker": "B"},
                    {"start": 2.3, "end": 3.1, "speaker": "A"},
                    {"start": 3.1, "end": 3.9, "speaker": "A"}]
        assert diarize.assign_speaker_to_line(0.0, 3.9, segments) == "A"

    def test_a_tie_goes_to_the_speaker_seen_first(self):
        segments = [{"start": 0.0, "end": 1.0, "speaker": "B"},
                    {"start": 1.0, "end": 2.0, "speaker": "A"}]
        assert diarize.assign_speaker_to_line(0.0, 2.0, segments) == "B"

    def test_no_overlap_returns_none(self):
        segments = [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]
        assert diarize.assign_speaker_to_line(5.0, 6.0, segments) is None

    def test_empty_segments_returns_none(self):
        assert diarize.assign_speaker_to_line(0.0, 1.0, []) is None


class TestConfidenceCutoff:
    """Nemotron turns carry the speaker's probability per 0.1 s; a line the model was
    unsure of is left blank rather than given a speaker that may be wrong."""

    @staticmethod
    def _turn(start, end, speaker, bins=None):
        turn = {"start": start, "end": end, "speaker": speaker}
        if bins is not None:
            turn["confidence"] = bins
        return turn

    @staticmethod
    def _line(start, end, speaker=None, manual=False):
        from core import Line
        return Line(idx=0, start=start, end=end, zh="x", en="", speaker=speaker, speaker_manual=manual)

    def test_line_confidence_is_the_overlap_weighted_mean_of_the_bins_inside_the_line(self):
        turns = [self._turn(1.0, 1.4, "SPEAKER_00", [0.6, 0.7, 0.9, 1.0]),
                 self._turn(1.0, 1.4, "SPEAKER_01", [0.1, 0.1, 0.1, 0.1])]
        # 1.15-1.35 covers half of bin 1 (0.7), all of bin 2 (0.9) and half of bin 3 (1.0).
        assert diarize.line_confidence(1.15, 1.35, "SPEAKER_00", turns) == pytest.approx(
            (0.05 * 0.7 + 0.1 * 0.9 + 0.05 * 1.0) / 0.2)

    def test_a_shorter_last_bin_and_several_turns_count_by_their_covered_time(self):
        turns = [self._turn(0.0, 0.15, "SPEAKER_00", [0.9, 0.5]),
                 self._turn(1.0, 1.1, "SPEAKER_00", [0.8])]
        assert diarize.line_confidence(0.0, 2.0, "SPEAKER_00", turns) == pytest.approx(
            (0.1 * 0.9 + 0.05 * 0.5 + 0.1 * 0.8) / 0.25)

    def test_turns_without_confidence_give_none(self):
        assert diarize.line_confidence(0.0, 1.0, "SPEAKER_00",
                                       [self._turn(0.0, 1.0, "SPEAKER_00")]) is None

    def test_unsure_line_is_blanked_sure_and_pyannote_lines_are_labelled(self):
        cutoff = diarize.SPEAKER_CONFIDENCE_CUTOFF
        turns = [self._turn(0.0, 1.0, "SPEAKER_00", [cutoff + 0.05] * 10),
                 self._turn(2.0, 3.0, "SPEAKER_01", [cutoff - 0.05] * 10),
                 self._turn(4.0, 5.0, "SPEAKER_02")]
        lines = [self._line(0.0, 1.0, "OLD"), self._line(2.0, 3.0, "OLD"), self._line(4.0, 5.0)]
        counts = diarize.merge_speakers(lines, turns)
        assert [ln.speaker for ln in lines] == ["SPEAKER_00", None, "SPEAKER_02"]
        assert counts == {"changed": 3, "kept_manual": 0}

    def test_a_line_exactly_at_the_cutoff_keeps_its_speaker(self):
        turns = [self._turn(0.0, 1.0, "SPEAKER_00", [diarize.SPEAKER_CONFIDENCE_CUTOFF] * 10)]
        assert diarize.confident_speaker(0.0, 1.0, turns) == "SPEAKER_00"

    def test_a_hand_set_speaker_is_kept_on_an_unsure_line(self):
        lines = [self._line(0.0, 1.0, "Anvil", manual=True)]
        counts = diarize.merge_speakers(lines, [self._turn(0.0, 1.0, "SPEAKER_00", [0.55] * 10)])
        assert lines[0].speaker == "Anvil" and lines[0].speaker_manual
        assert counts == {"changed": 0, "kept_manual": 1}


class TestExtractSpeakerEmbeddings:
    """Step 8: pyannote.audio 4.x's DiarizeOutput.speaker_embeddings, one
    row per speaker in annotation.labels() order -- mapped to
    {speaker_label: [float, ...]}. Not present at all on 3.x's plain
    Annotation, which extract_speaker_embeddings() must handle as "no
    embeddings" rather than raising."""

    def test_maps_embeddings_to_speaker_labels_in_label_order(self):
        annotation = _FakeDiarizationResult(
            [(0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01")])
        result = _FakeDiarizeOutput4x(annotation, speaker_embeddings=[[1.0, 0.0], [0.0, 1.0]])
        out = diarize.extract_speaker_embeddings(result, annotation)
        assert out == {"SPEAKER_00": [1.0, 0.0], "SPEAKER_01": [0.0, 1.0]}

    def test_pyannote_3x_result_has_no_embeddings_attribute(self):
        annotation = _FakeDiarizationResult([(0.0, 1.0, "SPEAKER_00")])
        # A plain 3.x Annotation-like result -- itself, no wrapper, no
        # .speaker_embeddings at all.
        assert diarize.extract_speaker_embeddings(annotation, annotation) == {}

    def test_a_4x_output_with_no_embeddings_set_is_also_empty(self):
        annotation = _FakeDiarizationResult([(0.0, 1.0, "SPEAKER_00")])
        result = _FakeDiarizeOutput4x(annotation)  # no speaker_embeddings kwarg
        assert diarize.extract_speaker_embeddings(result, annotation) == {}

    def test_malformed_embeddings_degrade_to_empty_rather_than_raising(self):
        annotation = _FakeDiarizationResult(
            [(0.0, 1.0, "SPEAKER_00"), (1.0, 2.0, "SPEAKER_01")])
        # Only one row for two speakers -- an IndexError waiting to happen.
        result = _FakeDiarizeOutput4x(annotation, speaker_embeddings=[[1.0, 0.0]])
        assert diarize.extract_speaker_embeddings(result, annotation) == {}


class TestDiarizeReturnEmbeddings:
    def test_return_embeddings_false_keeps_the_exact_existing_shapes(self):
        pytest.importorskip("torch")
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")])
        assert diarize.diarize("/fake/audio.wav", "hf_xxx") == \
            [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")])
        segments, model = diarize.diarize("/fake/audio.wav", "hf_xxx", return_model=True)
        assert model and segments == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]

    def test_return_embeddings_true_with_a_3x_style_result_gives_an_empty_dict(self):
        pytest.importorskip("torch")
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")], wrap_4x_output=False)
        segments, embeddings = diarize.diarize("/fake/audio.wav", "hf_xxx", return_embeddings=True)
        assert segments == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]
        assert embeddings == {}

    def test_return_model_and_embeddings_together(self):
        pytest.importorskip("torch")
        _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")], wrap_4x_output=False)
        segments, model, embeddings = diarize.diarize(
            "/fake/audio.wav", "hf_xxx", return_model=True, return_embeddings=True)
        assert model and segments and embeddings == {}


class TestSaveLoadTurnsWithEmbeddings:
    def test_embeddings_round_trip_through_save_and_load(self, tmp_path):
        d = str(tmp_path)
        diarize.save_turns(d, [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}],
                           embeddings={"SPEAKER_00": [0.1, 0.2, 0.3]})
        assert diarize.load_embeddings(d) == {"SPEAKER_00": [0.1, 0.2, 0.3]}
        assert diarize.load_turns(d) == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]

    def test_no_embeddings_given_saves_and_loads_an_empty_dict(self, tmp_path):
        d = str(tmp_path)
        diarize.save_turns(d, [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}])
        assert diarize.load_embeddings(d) == {}

    def test_load_embeddings_before_any_run_is_empty_not_an_error(self, tmp_path):
        assert diarize.load_embeddings(str(tmp_path)) == {}


class TestLoadLastSpeakerCount:
    """Step 4f: "Expected number of speakers" always reset to 0 on load,
    even after a real detection run had used a specific count -- the
    value was already being saved (save_turns's own num_speakers field)
    but never read back. This is the read-back half of that fix."""

    def test_returns_the_num_speakers_used_for_the_last_real_run(self, tmp_path):
        d = str(tmp_path)
        diarize.save_turns(d, [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}],
                           num_speakers=2)
        assert diarize.load_last_speaker_count(d) == 2

    def test_none_when_the_last_run_used_auto_detect(self, tmp_path):
        d = str(tmp_path)
        diarize.save_turns(d, [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}],
                           num_speakers=None)
        assert diarize.load_last_speaker_count(d) is None

    def test_none_before_any_run_not_an_error(self, tmp_path):
        assert diarize.load_last_speaker_count(str(tmp_path)) is None


class _FakeTorchOOM(RuntimeError):
    pass


_FakeTorchOOM.__name__ = "OutOfMemoryError"


def _patch_oom_run(monkeypatch, first_error, cpu_error=None):
    """Fakes for diarize(): the first (GPU) run raises first_error, the retry
    on CPU raises cpu_error or returns a result. Needs numpy only; torch and
    soundfile are stubbed."""
    import types
    np = pytest.importorskip("numpy")
    state = {"loads": 0, "emptied": False, "runs": []}
    fake_torch = types.SimpleNamespace(
        from_numpy=lambda a: a,
        cuda=types.SimpleNamespace(is_available=lambda: True,
                                   empty_cache=lambda: state.__setitem__("emptied", True)))
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    fake_sf = types.ModuleType("soundfile")
    fake_sf.read = lambda *a, **k: (np.zeros((1, 1), dtype="float32"), 16000)
    monkeypatch.setitem(sys.modules, "soundfile", fake_sf)

    def load(token):
        state["loads"] += 1
        return f"pipe{state['loads']}", "pyannote/fake"

    def run(pipeline, audio, hints, on_progress=None):
        state["runs"].append(pipeline)
        if len(state["runs"]) == 1:
            raise first_error
        if cpu_error:
            raise cpu_error
        if on_progress:
            on_progress(0.5, "Detecting speakers: segmentation")
        return _FakeDiarizationResult([(0.0, 1.0, "SPEAKER_00")])

    monkeypatch.setattr(diarize, "load_pipeline", load)
    monkeypatch.setattr(diarize, "_place_pipeline", lambda p, use_gpu: "cuda")
    monkeypatch.setattr(diarize, "_run_pipeline", run)
    return state


class TestCudaOomFallback:
    def test_is_cuda_oom(self):
        assert diarize.is_cuda_oom(_FakeTorchOOM("CUDA error"))
        assert diarize.is_cuda_oom(RuntimeError("CUDA out of memory. Tried to allocate"))
        assert not diarize.is_cuda_oom(RuntimeError("something else"))
        assert not diarize.is_cuda_oom(ValueError("out of memory"))

    @pytest.mark.parametrize("err", [_FakeTorchOOM("x"), RuntimeError("CUDA out of memory.")])
    def test_retries_once_on_cpu_and_records_it(self, monkeypatch, err):
        state = _patch_oom_run(monkeypatch, err)
        info, messages = {}, []
        out = diarize.diarize("/a.wav", "hf_x", use_gpu=True, run_info=info,
                              on_progress=lambda f, m: messages.append(m))
        assert out == [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}]
        assert state["loads"] == 2 and state["emptied"] and state["runs"] == ["pipe1", "pipe2"]
        assert info["device"] == "cpu" and info["fell_back_to_cpu"] is True
        assert info["fallback_reason"]
        assert diarize.OOM_FALLBACK_MESSAGE in messages
        assert any(m.startswith("Running on CPU") for m in messages)

    def test_reason_is_redacted(self, monkeypatch):
        _patch_oom_run(monkeypatch, RuntimeError(
            "CUDA out of memory. Authorization: Bearer sk-abcdefghijklmnopqrstuvwx"))
        info = {}
        diarize.diarize("/a.wav", "hf_x", use_gpu=True, run_info=info)
        assert "sk-abcdefghijklmnopqrstuvwx" not in info["fallback_reason"]

    def test_cpu_retry_failure_raises_clear_error(self, monkeypatch):
        _patch_oom_run(monkeypatch, _FakeTorchOOM("x"), cpu_error=ValueError("boom"))
        with pytest.raises(RuntimeError, match="ran out of GPU memory and the retry on CPU failed"):
            diarize.diarize("/a.wav", "hf_x", use_gpu=True)

    def test_other_errors_and_cpu_runs_are_not_retried(self, monkeypatch):
        state = _patch_oom_run(monkeypatch, ValueError("bad"))
        with pytest.raises(ValueError):
            diarize.diarize("/a.wav", "hf_x", use_gpu=True)
        assert state["loads"] == 1
        state = _patch_oom_run(monkeypatch, RuntimeError("out of memory"))
        monkeypatch.setattr(diarize, "_place_pipeline", lambda p, use_gpu: "cpu")
        with pytest.raises(RuntimeError, match="out of memory"):
            diarize.diarize("/a.wav", "hf_x")
        assert state["loads"] == 1

    def test_a_failed_move_to_the_gpu_is_reported_not_just_logged(self, monkeypatch):
        state = _patch_oom_run(monkeypatch, ValueError("unused"))
        monkeypatch.setattr(diarize, "select_device", lambda use_gpu=False: "cuda")
        monkeypatch.setattr(diarize, "_place_pipeline", lambda p, use_gpu: "cpu")
        monkeypatch.setattr(diarize, "_run_pipeline",
                            lambda *a, **k: _FakeDiarizationResult([(0.0, 1.0, "S")]))
        info = {}
        diarize.diarize("/a.wav", "hf_x", use_gpu=True, run_info=info)
        assert info["device"] == "cpu" and info["fell_back_to_cpu"] is True
        assert info["fallback_kind"] == "placement"
        assert "slower" in diarize.fallback_done_message("placement")
        assert diarize.fallback_done_message("oom") == diarize.OOM_FALLBACK_DONE_MESSAGE

    def test_no_oom_leaves_run_info_unchanged(self, monkeypatch):
        state = _patch_oom_run(monkeypatch, ValueError("unused"))
        monkeypatch.setattr(diarize, "_run_pipeline",
                            lambda *a, **k: _FakeDiarizationResult([(0.0, 1.0, "S")]))
        info = {}
        diarize.diarize("/a.wav", "hf_x", use_gpu=True, run_info=info)
        assert info == {"device": "cuda"} and state["loads"] == 1


class TestOomFallbackFollowUps:
    def test_gpu_pipeline_is_dead_before_the_cpu_load(self, monkeypatch):
        import gc
        import weakref
        state = _patch_oom_run(monkeypatch, _FakeTorchOOM("x"))

        class GpuPipe:
            pass

        refs, alive_at_second_load = [], []

        def load(token):
            state["loads"] += 1
            if state["loads"] == 1:
                gpu = GpuPipe()
                refs.append(weakref.ref(gpu))
                return gpu, "m"
            gc.collect()
            alive_at_second_load.append(refs[0]() is not None)
            return "cpu-pipe", "m"
        calls = []

        def run(pipeline, audio, hints, on_progress=None):
            calls.append(1)  # keeps no reference to the pipeline
            if len(calls) == 1:
                raise _FakeTorchOOM("x")
            return _FakeDiarizationResult([(0.0, 1.0, "S")])
        monkeypatch.setattr(diarize, "load_pipeline", load)
        monkeypatch.setattr(diarize, "_run_pipeline", run)
        diarize.diarize("/a.wav", "hf_x", use_gpu=True)
        assert alive_at_second_load == [False]

    def test_worker_reports_fallback_through_the_queue(self, monkeypatch):
        _patch_oom_run(monkeypatch, RuntimeError("CUDA out of memory."))
        q = queue.Queue()
        diarize.diarize_subprocess_worker("/a.wav", "hf_x", None, {"use_gpu": True}, q)
        outcome = _final(q)
        assert outcome[0] == "ok"
        assert outcome[1]["fell_back_to_cpu"] is True and outcome[1]["device"] == "cpu"
        assert "out of memory" in outcome[1]["fallback_reason"]


def _fake_cuda_torch(monkeypatch, capability, archs):
    import types
    cuda = types.SimpleNamespace(
        is_available=lambda: True, device_count=lambda: 1,
        get_device_capability=lambda i: capability, get_arch_list=lambda: archs)
    fake = types.SimpleNamespace(cuda=cuda, device=lambda name: name)
    monkeypatch.setitem(sys.modules, "torch", fake)


class TestGpuWithoutKernels:
    """A cu128 torch 2.11 on a V100 reports CUDA as available but its cuDNN 9.19
    refuses SM < 7.5; the first cuDNN use raised, and the CPU run that followed
    died with an access violation."""

    def test_card_without_kernels_stays_on_cpu(self, monkeypatch):
        _fake_cuda_torch(monkeypatch, (7, 0), ["sm_75", "sm_80", "sm_90"])
        assert diarize.select_device(True) == "cpu"

    def test_card_with_native_kernels_or_older_ptx_uses_cuda(self, monkeypatch):
        _fake_cuda_torch(monkeypatch, (7, 0), ["sm_70", "sm_75"])
        assert diarize.select_device(True) == "cuda"
        _fake_cuda_torch(monkeypatch, (8, 6), ["sm_75", "compute_75"])
        assert diarize.select_device(True) == "cuda"

    def test_pipeline_is_never_moved_and_the_reason_is_logged(self, monkeypatch):
        _fake_cuda_torch(monkeypatch, (7, 0), ["sm_75"])
        logged = []
        import applog
        monkeypatch.setattr(applog, "get_logger",
                            lambda: type("L", (), {"error": lambda self, m: logged.append(m)})())

        class Pipe:
            def to(self, device):
                raise AssertionError("must not touch the GPU")

        assert diarize._place_pipeline(Pipe(), True) == "cpu"
        assert any("no kernels for your GPU" in m for m in logged)

    def test_failed_move_puts_the_pipeline_back_on_cpu(self, monkeypatch):
        _fake_cuda_torch(monkeypatch, (7, 5), ["sm_75"])
        moves = []

        class Pipe:
            def to(self, device):
                moves.append(device)
                if device == "cuda":
                    raise RuntimeError("cuDNN failed")

        assert diarize._place_pipeline(Pipe(), True) == "cpu"
        assert moves == ["cuda", "cpu"]


def test_a_failed_fallback_keeps_the_first_models_error(monkeypatch):
    import types
    first = RuntimeError("community-1: terms not accepted")

    class FakePipeline:
        @staticmethod
        def from_pretrained(model_name, **kwargs):
            if model_name == diarize.DIARIZATION_MODELS[0]:
                raise first
            raise ValueError("3.1: older pyannote")
    module = types.ModuleType("pyannote.audio")
    module.Pipeline = FakePipeline
    monkeypatch.setitem(sys.modules, "pyannote.audio", module)
    monkeypatch.setitem(sys.modules, "pyannote", types.SimpleNamespace(audio=module))
    with pytest.raises(ValueError) as raised:
        diarize.load_pipeline("hf_x")
    assert raised.value.__cause__ is first


class TestFewSpeakersNotice:
    @staticmethod
    def _segs(n):
        return [{"start": i, "end": i + 1, "speaker": f"SPEAKER_{i:02d}"} for i in range(n)]

    def test_long_automatic_run_with_two_speakers_suggests_typing_a_count(self):
        notice = diarize.few_speakers_notice(self._segs(2), 420.0, {"num_speakers": None})
        assert notice == "Found 2 speakers. If the audio has more, try raising the speaker count."

    def test_one_speaker_is_singular(self):
        assert "Found 1 speaker." in diarize.few_speakers_notice(self._segs(1), 420.0, {})

    def test_short_clip_three_speakers_and_typed_hints_stay_quiet(self):
        assert diarize.few_speakers_notice(self._segs(2), 60.0, {}) is None
        assert diarize.few_speakers_notice(self._segs(3), 420.0, {}) is None
        assert diarize.few_speakers_notice(self._segs(2), 420.0, {"num_speakers": 2}) is None
        assert diarize.few_speakers_notice(self._segs(2), 420.0, {"max_speakers": 4}) is None
        assert diarize.few_speakers_notice([], 420.0, {}) is None

    def test_clip_length_comes_from_the_audio_not_the_last_turn(self):
        segs = self._segs(2)
        assert diarize.clip_seconds(16000 * 400, 16000, segs) == 400.0
        notice = diarize.few_speakers_notice(segs, diarize.clip_seconds(16000 * 400, 16000, segs), {})
        assert notice and "Found 2 speakers." in notice

    def test_clip_ending_in_silence_still_gets_the_notice(self):
        np = pytest.importorskip("numpy")
        pytest.importorskip("torch")
        # Speech ends at 150 s but the file runs 200 s: the last turn alone would fall under 180 s.
        _stub_pyannote("token", turns=[(0.0, 80.0, "SPEAKER_00"), (80.0, 150.0, "SPEAKER_01")],
                       fake_frames=np.zeros((200 * 100, 1), dtype="float32"), fake_sample_rate=100)
        info = {}
        diarize.diarize("/fake/audio.wav", "hf_xxx", run_info=info)
        assert "Found 2 speakers." in info["few_speakers_notice"]

    def test_clip_length_falls_back_to_the_last_turn(self):
        segs = self._segs(2)
        assert diarize.clip_seconds(0, 16000, segs) == 2
        assert diarize.clip_seconds(100, 0, segs) == 2
        assert diarize.clip_seconds(0, 0, []) == 0.0

    def test_worker_carries_the_hint_through_the_queue(self, monkeypatch):
        import numpy as np
        pytest.importorskip("torch")   # diarize() imports it before the stubbed pipeline runs
        monkeypatch.setattr(diarize, "load_pipeline", lambda token: (object(), "m"))
        monkeypatch.setattr(diarize, "_place_pipeline", lambda p, g: "cpu")
        monkeypatch.setattr(diarize, "_run_pipeline",
                            lambda *a, **k: _FakeDiarizationResult([(0.0, 1.0, "A"), (199.0, 200.0, "B")]))
        sf = pytest.importorskip("soundfile")
        monkeypatch.setattr(sf, "read", lambda *a, **k: (np.zeros((16, 1), "float32"), 16000))
        q = queue.Queue()
        diarize.diarize_subprocess_worker("/a.wav", "hf_x", None, {}, q)
        outcome = _final(q)
        assert outcome[0] == "ok" and "Found 2 speakers." in outcome[1]["speaker_count_hint"]


class TestNemotronBackend:
    """The opt-in Nemotron backend: pyannote stays the default and the fallback."""

    @staticmethod
    def _run(monkeypatch, options, num_speakers=None, nemotron=None, hf_token="hf_xxx"):
        from diarization import diarize_nemotron
        calls = []

        def fake(audio_path, use_gpu=False, on_progress=None):
            calls.append(audio_path)
            if isinstance(nemotron, Exception):
                raise nemotron
            return nemotron, {"SPEAKER_03": [0.5, 0.25]} if nemotron else {}

        monkeypatch.setattr(diarize_nemotron, "diarize", fake)
        monkeypatch.setattr(diarize, "diarize", lambda *a, **k: (
            [{"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"}], "pyannote-fake", {}))
        result_queue = queue.Queue()
        diarize.diarize_subprocess_worker("/fake/audio.wav", hf_token, num_speakers, options, result_queue)
        return _final(result_queue), calls

    def test_turns_from_segments_uses_pyannote_style_labels(self):
        from diarization import diarize_nemotron
        turns = diarize_nemotron.turns_from_segments([
            {"Start": 2.0, "End": 3.0, "Speaker": 1}, {"Start": 0.0, "End": 1.5, "Speaker": 0},
            {"Start": 4.0, "End": 4.0, "Speaker": 0}])
        assert turns == [{"start": 0.0, "end": 1.5, "speaker": "SPEAKER_00"},
                         {"start": 2.0, "end": 3.0, "speaker": "SPEAKER_01"}]

    def test_turns_get_their_own_speakers_mean_probability_per_tenth_of_a_second(self):
        import numpy as np
        from diarization import diarize_nemotron
        probs = np.zeros((40, 2))
        probs[5:30, 1] = np.linspace(0.6, 0.84, 25)
        probs[28, 1] = 1.0  # the turn's last frame, which a truncated end index would drop
        turns = diarize_nemotron.turns_from_segments(
            [{"Start": 0.05, "End": 0.29, "Speaker": 1}], probs, 0.01)
        # 0.29 / 0.01 is 28.999...: the frame index must be rounded, not truncated.
        assert turns[0]["confidence"] == [round(float(probs[a:b, 1].mean()), 2)
                                          for a, b in ((5, 15), (15, 25), (25, 29))]

    @pytest.mark.parametrize("source, decoded", [("/fake/audio.wav", "/fake/audio.wav"),
                                                  ("/fake/source.m4a", "/tmp/decoded.wav")])
    def test_diarize_keeps_the_frame_probabilities_as_turn_confidence(self, monkeypatch, source, decoded):
        """The whole diarize() call with transformers, torch and librosa faked: the
        turns it returns carry the sigmoid of the model's logits, and an uploaded
        .m4a is decoded to a wav before librosa reads it."""
        import contextlib
        import types
        import numpy as np
        from diarization import diarize_nemotron

        # 20 ms frames (not the 10 ms default) so the frame length must come from the extractor.
        logit = np.full((1, 10, 2), -5.0)
        logit[0, :5, 0] = 2.0  # sigmoid 0.88
        logit[0, 5:10, 0] = 0.5  # sigmoid 0.62

        class Logits:
            def __init__(self, a):
                self.a = a

            def __getitem__(self, i):
                return Logits(self.a[i])

            def float(self):
                return self

            def cpu(self):
                return self

            def sigmoid(self):
                return Logits(1 / (1 + np.exp(-self.a)))

            def numpy(self):
                return self.a

        class Inputs(dict):
            attention_mask = None

            def to(self, *a, **k):
                return self

        class Processor:
            feature_extractor = types.SimpleNamespace(hop_length=320, sampling_rate=16000)

            def __call__(self, audio, sampling_rate):
                return Inputs()

            def extract_speaker_dict(self, logits, mask):
                return [[{"Start": 0.0, "End": 0.2, "Speaker": 0}]]

        class Model:
            device, dtype = "cpu", None

            def __call__(self, **inputs):
                return types.SimpleNamespace(logits=Logits(logit))

            def to(self, device):
                return self

        def load_model(*a, **k):
            # transformers refuses device_map unless accelerate is installed, which
            # the app's requirements don't include.
            if "device_map" in k:
                raise ValueError("Using a `device_map` requires `accelerate`")
            return Model()

        fake_transformers = types.SimpleNamespace(
            AutoProcessor=types.SimpleNamespace(from_pretrained=lambda *a, **k: Processor()),
            AutoModelForAudioFrameClassification=types.SimpleNamespace(from_pretrained=load_model))
        fake_torch = types.SimpleNamespace(
            inference_mode=contextlib.nullcontext,
            cuda=types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None))
        loads = []

        def fake_load(path, **k):
            # soundfile, librosa's reader, refuses an .m4a ("Format not recognised").
            if not path.endswith(".wav"):
                raise RuntimeError("Format not recognised")
            loads.append(path)
            return np.zeros(3200, "float32"), 16000

        @contextlib.contextmanager
        def fake_readable(path):
            yield path if path.endswith(".wav") else "/tmp/decoded.wav"
        import audio_extract
        monkeypatch.setattr(audio_extract, "sndfile_readable", fake_readable)
        monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
        monkeypatch.setitem(sys.modules, "torch", fake_torch)
        monkeypatch.setitem(sys.modules, "librosa", types.SimpleNamespace(load=fake_load))
        monkeypatch.setattr(diarize_nemotron, "_pyannote_embedder", lambda use_gpu: None)
        turns, prints = diarize_nemotron.diarize(source)
        assert turns == [{"start": 0.0, "end": 0.2, "speaker": "SPEAKER_00",
                          "confidence": [0.88, 0.62]}]
        assert prints == {}
        assert loads == [decoded]

    def test_a_model_that_cant_be_loaded_counts_as_no_nemotron(self, monkeypatch):
        import types
        from diarization import diarize_nemotron

        def no_model(*a, **k):
            raise OSError("not on disk and offline")
        monkeypatch.setitem(sys.modules, "transformers", types.SimpleNamespace(
            AutoProcessor=types.SimpleNamespace(from_pretrained=no_model),
            AutoModelForAudioFrameClassification=types.SimpleNamespace(from_pretrained=no_model)))
        monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace())
        monkeypatch.setitem(sys.modules, "librosa", types.SimpleNamespace())
        with pytest.raises(diarize_nemotron.NemotronUnavailable, match="couldn't be loaded"):
            diarize_nemotron.diarize("/fake/audio.wav")

    def test_nemotron_turns_are_used_when_chosen(self, monkeypatch):
        turns = [{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_03"}]
        outcome, calls = self._run(monkeypatch, {"backend": "nemotron"}, nemotron=turns)
        assert calls == ["/fake/audio.wav"]
        assert outcome[0] == "ok"
        assert outcome[1]["segments"] == turns
        assert outcome[1]["model"] == "nemotron-3-diarization"
        assert outcome[1]["embeddings"] == {"SPEAKER_03": [0.5, 0.25]}

    def test_a_missing_nemotron_falls_back_to_pyannote(self, monkeypatch):
        from diarization import diarize_nemotron
        outcome, calls = self._run(monkeypatch, {"backend": "nemotron"},
                                   nemotron=diarize_nemotron.NemotronUnavailable("no librosa"))
        assert calls == ["/fake/audio.wav"]
        assert outcome[0] == "ok"
        assert outcome[1]["model"] == "pyannote-fake"
        assert outcome[1]["backend_fallback_reason"] == "no librosa"

    def test_another_nemotron_failure_fails_the_run_instead_of_using_pyannote(self, monkeypatch):
        outcome, _ = self._run(monkeypatch, {"backend": "nemotron"}, nemotron=RuntimeError("bad audio frame"))
        assert outcome[0] == "error" and outcome[1] == "RuntimeError"

    def test_out_of_gpu_memory_reruns_nemotron_on_the_cpu(self, monkeypatch):
        from diarization import diarize_nemotron
        turns = [{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"}]
        devices = []

        def fake(audio_path, use_gpu=False, on_progress=None):
            devices.append(use_gpu)
            if use_gpu:
                raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
            return turns, {}

        monkeypatch.setattr(diarize_nemotron, "diarize", fake)
        monkeypatch.setattr(diarize, "diarize", lambda *a, **k: pytest.fail("pyannote was used"))
        result_queue = queue.Queue()
        diarize.diarize_subprocess_worker("/fake/audio.wav", None, None,
                                          {"backend": "nemotron", "use_gpu": True}, result_queue)
        outcome = _final(result_queue)
        assert devices == [True, False]
        assert outcome[1]["model"] == "nemotron-3-diarization" and outcome[1]["device"] == "cpu"
        assert outcome[1]["fell_back_to_cpu"] is True and outcome[1]["fallback_kind"] == "oom"

    def test_no_speech_stays_a_nemotron_result(self, monkeypatch):
        outcome, _ = self._run(monkeypatch, {"backend": "nemotron"}, nemotron=[])
        assert outcome[0] == "ok"
        assert outcome[1]["model"] == "nemotron-3-diarization" and outcome[1]["segments"] == []

    @pytest.mark.parametrize("options", [{"backend": "nemotron", "min_speakers": 2},
                                         {"backend": "nemotron", "max_speakers": 3}])
    def test_a_typed_range_still_runs_nemotron_and_says_it_was_ignored(self, monkeypatch, options):
        turns = [{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_03"}]
        outcome, calls = self._run(monkeypatch, options, nemotron=turns)
        assert calls == ["/fake/audio.wav"]
        assert outcome[1]["model"] == "nemotron-3-diarization" and outcome[1]["segments"] == turns
        assert outcome[1]["speaker_count_hint"] == (
            "Nemotron doesn't use a speaker range, so it was ignored; Nemotron found 1 speaker.")

    def test_without_a_token_nemotron_still_runs(self, monkeypatch):
        turns = [{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_03"}]
        outcome, _ = self._run(monkeypatch, {"backend": "nemotron"}, nemotron=turns, hf_token=None)
        assert outcome[1]["model"] == "nemotron-3-diarization"

    def test_without_a_token_a_failed_nemotron_says_pyannote_was_skipped(self, monkeypatch):
        from diarization import diarize_nemotron
        outcome, _ = self._run(monkeypatch, {"backend": "nemotron"},
                               nemotron=diarize_nemotron.NemotronUnavailable("no librosa"), hf_token=None)
        assert outcome[0] == "ok" and outcome[1]["failed_reason"] == "dependency_missing"
        assert outcome[1]["detail"] == (
            "Nemotron speaker detection didn't run (no librosa), and pyannote "
            "was skipped because no Hugging Face token is configured.")

    @pytest.mark.parametrize("options,num", [({}, None), ({"backend": "pyannote"}, 2)])
    def test_pyannote_is_used_when_chosen_and_by_default(self, monkeypatch, options, num):
        outcome, calls = self._run(monkeypatch, options, num_speakers=num, nemotron=[])
        assert calls == []
        assert outcome[1]["model"] == "pyannote-fake"


class TestNemotronVoicePrints:
    @staticmethod
    def _audio(seconds, rate=16000):
        import numpy as np
        return np.arange(int(seconds * rate), dtype="float32")

    def test_print_is_the_duration_weighted_mean_of_the_speakers_turns(self):
        from diarization import diarize_nemotron
        seen = []

        def embed(piece):
            seen.append(len(piece))
            return [float(len(piece)) / 16000, 1.0]

        turns = [{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"},
                 {"start": 4.0, "end": 10.0, "speaker": "SPEAKER_00"},
                 {"start": 10.0, "end": 12.0, "speaker": "SPEAKER_01"}]
        prints = diarize_nemotron.embeddings_from_turns(self._audio(12), 16000, turns, embed)
        # (2*2 + 6*6) / 8 = 5.0 for the first component, 1.0 for the second.
        assert prints["SPEAKER_00"] == pytest.approx([5.0, 1.0])
        assert prints["SPEAKER_01"] == pytest.approx([2.0, 1.0])

    def test_turns_under_a_second_give_no_print(self):
        from diarization import diarize_nemotron
        turns = [{"start": 0.0, "end": 0.9, "speaker": "SPEAKER_00"}]
        assert diarize_nemotron.embeddings_from_turns(
            self._audio(2), 16000, turns, lambda piece: [1.0]) == {}

    def test_long_turns_are_cut_into_pieces_and_speech_is_capped(self):
        from diarization import diarize_nemotron
        sizes = []

        def embed(piece):
            sizes.append(len(piece) / 16000)
            return [1.0]

        turns = [{"start": 0.0, "end": 900.0, "speaker": "SPEAKER_00"}]
        diarize_nemotron.embeddings_from_turns(self._audio(900), 16000, turns, embed)
        assert max(sizes) <= diarize_nemotron.PRINT_PIECE_SECONDS
        assert sum(sizes) == pytest.approx(diarize_nemotron.MAX_PRINT_SPEECH_SECONDS)


class TestEmbeddingFromLines:
    """A speaker renamed after detection has no embedding under its name; one is rebuilt from the detector labels that sit on its lines."""

    @staticmethod
    def _lines(*spans):
        from core import Line
        return [Line(idx=i, start=s, end=e, zh="x", speaker=who) for i, (s, e, who) in enumerate(spans)]

    @staticmethod
    def _save(tmp_path, turns, embeddings):
        diarize.save_turns(str(tmp_path), turns, embeddings=embeddings)

    def test_averages_clean_detector_labels_weighted_by_seconds(self, tmp_path):
        self._save(tmp_path, [{"speaker": "SPEAKER_00", "start": 0, "end": 30},
                              {"speaker": "SPEAKER_01", "start": 30, "end": 40}],
                   {"SPEAKER_00": [1.0, 0.0], "SPEAKER_01": [0.0, 1.0]})
        lines = self._lines((0, 30, "Urchin"), (30, 40, "Urchin"))
        vec = diarize.embedding_from_lines(str(tmp_path), "Urchin", lines)
        assert vec == pytest.approx([0.75, 0.25])

    def test_a_detector_label_shared_with_another_speaker_is_left_out(self, tmp_path):
        self._save(tmp_path, [{"speaker": "SPEAKER_00", "start": 0, "end": 40}],
                   {"SPEAKER_00": [1.0, 0.0]})
        lines = self._lines((0, 30, "Anvil"), (30, 40, "Urchin"))
        assert diarize.embedding_from_lines(str(tmp_path), "Anvil", lines) is None

    def test_blank_lines_do_not_count_as_another_speaker(self, tmp_path):
        self._save(tmp_path, [{"speaker": "SPEAKER_00", "start": 0, "end": 100}],
                   {"SPEAKER_00": [1.0, 0.0]})
        lines = self._lines(*[(i * 10, i * 10 + 10, "Anvil" if i < 8 else None) for i in range(10)])
        assert diarize.embedding_from_lines(str(tmp_path), "Anvil", lines) == pytest.approx([1.0, 0.0])

    def test_too_little_clean_speech_gives_none(self, tmp_path):
        self._save(tmp_path, [{"speaker": "SPEAKER_00", "start": 0, "end": 5}], {"SPEAKER_00": [1.0, 0.0]})
        assert diarize.embedding_from_lines(str(tmp_path), "Anvil", self._lines((0, 5, "Anvil"))) is None

    def test_no_saved_turns_gives_none(self, tmp_path):
        assert diarize.embedding_from_lines(str(tmp_path), "Anvil", self._lines((0, 20, "Anvil"))) is None


def test_m4a_is_decoded_before_soundfile_reads_it(monkeypatch):
    """libsndfile has no AAC decoder, and an uploaded .m4a is stored as source.m4a."""
    pytest.importorskip("torch")
    import contextlib
    import types
    import numpy as np
    import audio_extract
    reads = []

    def fake_read(path, dtype="float32", always_2d=True):
        if not path.endswith(".wav"):
            raise RuntimeError("Format not recognised")
        reads.append(path)
        return np.zeros((1, 1), dtype="float32"), 16000
    _stub_pyannote("token", turns=[(0.0, 1.0, "SPEAKER_00")])
    monkeypatch.setitem(sys.modules, "soundfile", types.SimpleNamespace(read=fake_read))

    @contextlib.contextmanager
    def fake_readable(path):
        yield "/tmp/decoded.wav"
    monkeypatch.setattr(audio_extract, "sndfile_readable", fake_readable)
    diarize.diarize("/fake/source.m4a", "hf_xxx")
    assert reads == ["/tmp/decoded.wav"]


class TestNemotronPackages:
    def _pc(self, monkeypatch, importable, transformers_version="5.20.0"):
        import diagnostics
        from diarization import diarize_nemotron
        monkeypatch.setattr(diarize_nemotron, "missing_packages", _REAL_NEMOTRON_MISSING)
        monkeypatch.setattr(diagnostics, "check_dependency", lambda name: name in importable)
        monkeypatch.setattr(diagnostics, "get_installed_version", lambda name: transformers_version)
        return diarize_nemotron

    def test_everything_installed_is_no_problem(self, monkeypatch):
        nemotron = self._pc(monkeypatch, {"transformers", "librosa", "torch"})
        assert nemotron.missing_packages() == [] and nemotron.packages_problem() is None

    def test_a_transformers_too_old_for_the_model_is_listed(self, monkeypatch):
        nemotron = self._pc(monkeypatch, {"transformers", "librosa", "torch"}, "5.17.0")
        assert nemotron.missing_packages() == ["transformers"]
        assert "Update transformers" in nemotron.packages_problem()

    def test_a_clean_pc_is_told_to_install_the_speaker_pack(self, monkeypatch):
        nemotron = self._pc(monkeypatch, set(), None)
        assert nemotron.missing_packages() == ["transformers", "librosa", "torch"]
        problem = nemotron.packages_problem()
        assert "Speaker detection pack" in problem and "Diagnostics" in problem
        with pytest.raises(nemotron.NemotronUnavailable, match="Speaker detection pack"):
            nemotron.diarize("/fake/audio.wav")


class TestLimitSpeakers:
    @staticmethod
    def _turn(start, end, speaker, *bins):
        return {"start": start, "end": end, "speaker": speaker, **({"confidence": list(bins)} if bins else {})}

    def test_an_extra_speaker_joins_the_closest_voice_print_over_the_nearest_turn(self):
        from diarization.diarize_nemotron import limit_speakers
        turns = [self._turn(0, 10, "A"), self._turn(12, 18, "B"), self._turn(18.1, 19, "C")]
        merged, prints = limit_speakers(turns, {"A": [1.0, 0.0], "B": [0.0, 1.0], "C": [0.9, 0.1]}, 2)
        assert [t["speaker"] for t in merged] == ["A", "B", "A"]
        assert prints == {"A": [1.0, 0.0], "B": [0.0, 1.0]}

    def test_alike_main_speakers_stay_apart(self):
        from diarization.diarize_nemotron import limit_speakers
        turns = [self._turn(0, 10, "A"), self._turn(12, 18, "B"), self._turn(20, 21, "C")]
        merged, _ = limit_speakers(turns, {"A": [1.0, 0.0], "B": [1.0, 0.01], "C": [0.0, 1.0]}, 2)
        assert {t["speaker"] for t in merged[:2]} == {"A", "B"}

    def test_a_speaker_without_a_print_goes_by_the_nearest_turns(self):
        from diarization.diarize_nemotron import limit_speakers
        turns = [self._turn(0, 10, "A"), self._turn(10.1, 10.6, "C"), self._turn(30, 36, "B")]
        merged, _ = limit_speakers(turns, {"A": [1.0], "B": [1.0]}, 2)
        assert [t["speaker"] for t in merged] == ["A", "A", "B"]

    def test_overlapping_turns_of_one_speaker_become_one_with_the_surest_bins(self):
        from diarization.diarize_nemotron import limit_speakers
        turns = [self._turn(0.0, 0.3, "A", 0.9, 0.6, 0.6), self._turn(0.11, 0.4, "C", 0.95, 0.5, 0.7),
                 self._turn(5.0, 5.3, "B", 0.9, 0.9, 0.9)]
        merged, _ = limit_speakers(turns, {}, 2)
        assert merged == [self._turn(0.0, 0.4, "A", 0.9, 0.95, 0.6, 0.7), turns[2]]

    def test_one_speaker_drops_the_confidence(self):
        from diarization.diarize_nemotron import limit_speakers
        merged, _ = limit_speakers([self._turn(0, 1, "A", 0.6), self._turn(2, 2.5, "C", 0.6)], {}, 1)
        assert all(t["speaker"] == "A" and "confidence" not in t for t in merged)

    def test_alone_one_usable_print_does_not_decide(self):
        from diarization.diarize_nemotron import limit_speakers
        turns = [self._turn(0, 10, "A"), self._turn(10.1, 10.6, "C"), self._turn(30, 36, "B")]
        merged, _ = limit_speakers(turns, {"B": [1.0, 0.0], "C": [-1.0, 0.0]}, 2)
        assert [t["speaker"] for t in merged] == ["A", "A", "B"]

    def test_one_speaker_typed_and_found_drops_the_confidence(self):
        from diarization.diarize_nemotron import limit_speakers
        merged, _ = limit_speakers([self._turn(0, 1, "A", 0.6)], {}, 1)
        assert merged == [self._turn(0, 1, "A")]

    def test_a_merged_in_turn_cannot_blank_a_line_that_was_labelled(self):
        from diarization.diarize_nemotron import limit_speakers
        turns = [self._turn(0.0, 1.2, "A", *[0.95] * 12), self._turn(1.2, 2.2, "C", *[0.6] * 10),
                 self._turn(5.0, 9.0, "B", *[0.9] * 40)]
        merged, _ = limit_speakers(turns, {}, 2)
        assert diarize.confident_speaker(0.0, 2.2, merged) == "A"
        # A line that only the extra speaker's turn covers stays as unsure as it was.
        assert diarize.confident_speaker(1.2, 2.2, merged) is None
