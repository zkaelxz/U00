"""
tests/test_audio_preprocess.py -- audio_preprocess.py, vocal separation
via audio-separator (Mel-Band RoFormer).

It is not installed in this sandbox (no GPU, no network, heavy
model download) -- it is faked at its own Python API boundary, the
same way other tests here fake faster_whisper.WhisperModel or
paddleocr.PaddleOCR: this exercises the real error handling, stem
selection and path plumbing, without needing the actual neural network.

Step 4g added real per-chunk progress and a genuine mid-run cancel by
chunking the input audio *outside* the backend (it exposes no
callback of its own) and recombining the results with a crossfade. That
chunking always goes through soundfile now (same "prefer soundfile over
torchaudio for a plain WAV" reasoning as Step 4c's diarize.py fix), so
every test that runs a real separation call needs an actual (tiny,
fixture) WAV file on disk rather than a placeholder path string, and
needs soundfile importable -- skipped cleanly via importorskip where a
core-only install wouldn't have it.
"""
import os
import shutil
import sys
import types
import zipfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import audio_preprocess


@pytest.fixture(autouse=True)
def _real_model_dir_untouched():
    """tests/conftest.py points MODEL_DIR at a temp dir; this fails the test
    if anything still wrote into the real ~/.cache/audio-separator-models."""
    real = os.path.join(os.path.expanduser("~"), ".cache", "audio-separator-models")
    before = sorted(os.listdir(real)) if os.path.isdir(real) else None
    assert audio_preprocess.MODEL_DIR != real
    yield
    after = sorted(os.listdir(real)) if os.path.isdir(real) else None
    assert after == before, "a test wrote into the real model directory"


def _write_wav(path, seconds, samplerate=8000, freq=220.0):
    """A short, real sine-wave fixture -- small and fast, but real audio
    data soundfile can read back, unlike a bare placeholder path."""
    import numpy as np
    import soundfile as sf
    n = int(seconds * samplerate)
    t = np.linspace(0, seconds, n, endpoint=False, dtype="float32")
    data = (0.1 * np.sin(2 * 3.14159265 * freq * t)).astype("float32")
    sf.write(path, data, samplerate)
    return data, samplerate


def _install_fake_audio_separator(monkeypatch, vocals_only=True, separate_exc=None):
    captured = {"separate_paths": []}

    class FakeSeparator:
        def __init__(self, output_dir, model_file_dir, output_single_stem, **options):
            captured["output_dir"] = output_dir
            captured["model_file_dir"] = model_file_dir
            captured["options"] = options

        def download_model_and_data(self, model_filename):
            pass

        def load_model(self, model_filename):
            captured["model"] = model_filename

        def separate(self, path):
            captured["separate_paths"].append(path)
            if separate_exc:
                raise separate_exc
            if not vocals_only:
                return []
            import soundfile as sf
            data, sr = sf.read(path, dtype="float32", always_2d=True)
            out_name = f"chunk_{len(captured['separate_paths']):04d}_(Vocals).wav"
            sf.write(os.path.join(captured["output_dir"], out_name), data, sr)
            return [out_name]

    fake_module = types.ModuleType("audio_separator.separator")
    fake_module.Separator = FakeSeparator
    fake_pkg = types.ModuleType("audio_separator")
    fake_pkg.separator = fake_module
    monkeypatch.setitem(sys.modules, "audio_separator", fake_pkg)
    monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_module)
    return captured


class TestSeparateVocalsAudioSeparator:
    def test_writes_the_vocals_stem_to_out_path(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        captured = _install_fake_audio_separator(monkeypatch)
        in_path, out_path = str(tmp_path / "audio.wav"), str(tmp_path / "vocals.wav")
        _write_wav(in_path, seconds=0.5, samplerate=8000)

        result = audio_preprocess.separate_vocals_audio_separator(in_path, out_path)

        assert result == out_path
        assert os.path.exists(out_path)
        assert len(captured["separate_paths"]) == 1

    def test_missing_audio_separator_raises_a_clear_actionable_error(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "audio_separator", None)
        monkeypatch.setitem(sys.modules, "audio_separator.separator", None)
        with pytest.raises(audio_preprocess.VocalSeparationError, match="pip install audio-separator"):
            audio_preprocess.separate_vocals_audio_separator("/fake/audio.wav", "/fake/vocals.wav")

    def test_separation_failure_is_wrapped_not_raised_raw(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        _install_fake_audio_separator(monkeypatch, separate_exc=RuntimeError("gpu oom"))
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        with pytest.raises(audio_preprocess.VocalSeparationError, match="gpu oom"):
            audio_preprocess.separate_vocals_audio_separator(in_path, str(tmp_path / "vocals.wav"))

    def test_no_vocals_output_raises_a_clear_error(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        _install_fake_audio_separator(monkeypatch, vocals_only=False)
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        with pytest.raises(audio_preprocess.VocalSeparationError, match="wrote no vocals stem"):
            audio_preprocess.separate_vocals_audio_separator(in_path, str(tmp_path / "vocals.wav"))

    def test_gpu_off_is_refused_before_the_model_is_loaded(self, monkeypatch, tmp_path):
        captured = _install_fake_audio_separator(monkeypatch)
        events = []
        with pytest.raises(audio_preprocess.VocalSeparationError,
                           match="can't be limited to the CPU here. Turn GPU on to separate vocals."):
            audio_preprocess.separate_vocals_audio_separator(
                "/fake/audio.wav", str(tmp_path / "vocals.wav"), use_gpu=False,
                event_cb=lambda e, v: events.append((e, v)))
        assert "model" not in captured and "output_dir" not in captured
        assert events == []

    @pytest.mark.parametrize("use_gpu", [True, None])
    def test_gpu_on_or_unset_runs_as_before_and_reports_the_device(self, monkeypatch, tmp_path, use_gpu):
        pytest.importorskip("soundfile")
        captured = _install_fake_audio_separator(monkeypatch)
        in_path, out_path = str(tmp_path / "audio.wav"), str(tmp_path / "vocals.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        events = []
        result = audio_preprocess.separate_vocals_audio_separator(
            in_path, out_path, use_gpu=use_gpu, event_cb=lambda e, v: events.append((e, v)))
        assert result == out_path and os.path.exists(out_path)
        assert captured["model"] == audio_preprocess.MEL_ROFORMER_VOCAL_MODEL
        assert [e for e, _ in events] == ["loading", "device"]
        # Half precision reaches the model, and its own overlap and batch size (from its
        # config) are left alone: forcing 4 windows doubled a two-hour stream's separation.
        assert captured["options"] == {"use_autocast": True}

    def test_the_model_is_loaded_once_however_many_chunks_there_are(self, monkeypatch, tmp_path):
        """A per-chunk model reload would be a real slowdown: the separator
        is built and its model loaded exactly once per call."""
        pytest.importorskip("soundfile")
        captured = _install_fake_audio_separator(monkeypatch)
        loads = []
        real_load = sys.modules["audio_separator.separator"].Separator.load_model
        sys.modules["audio_separator.separator"].Separator.load_model = (
            lambda self, model_filename: (loads.append(model_filename), real_load(self, model_filename))[1])
        real_chunked = audio_preprocess._separate_vocals_chunked
        monkeypatch.setattr(
            audio_preprocess, "_separate_vocals_chunked",
            lambda *a, **kw: real_chunked(*a, **{**kw, "chunk_seconds": 0.2, "overlap_seconds": 0.02}))
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=1.0, samplerate=8000)
        audio_preprocess.separate_vocals_audio_separator(in_path, str(tmp_path / "vocals.wav"))
        assert len(captured["separate_paths"]) > 1
        assert len(loads) == 1


def _install_reusable_fake_separator(monkeypatch, fail=False):
    """A fake that, like audio-separator, writes its stems into the model
    instance's output folder, copied from the Separator's at load."""
    built = []

    class FakeSeparator:
        def __init__(self, output_dir, model_file_dir, output_single_stem, **options):
            self.output_dir = output_dir
            built.append(self)

        def download_model_and_data(self, model_filename):
            pass

        def load_model(self, model_filename):
            self.model_instance = types.SimpleNamespace(output_dir=self.output_dir)

        def separate(self, path):
            if fail:
                raise RuntimeError("gpu oom")
            import soundfile as sf
            data, sr = sf.read(path, dtype="float32", always_2d=True)
            out = os.path.join(self.model_instance.output_dir, "chunk_(Vocals).wav")
            sf.write(out, data, sr)
            return [out]

    fake_module = types.ModuleType("audio_separator.separator")
    fake_module.Separator = FakeSeparator
    monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
    monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_module)
    monkeypatch.setattr(audio_preprocess, "_kept_separator", None)
    return built


class TestKeptSeparator:
    """A warm transcription worker keeps the separator loaded between calls."""

    def test_a_kept_separator_is_reused_and_writes_into_each_calls_own_folder(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        monkeypatch.setattr(audio_preprocess, "keep_separator_loaded", True)
        built = _install_reusable_fake_separator(monkeypatch)
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        events = []
        for name in ("first", "second"):
            (tmp_path / name).mkdir()
            out = str(tmp_path / name / "vocals.wav")
            assert audio_preprocess.separate_vocals_audio_separator(
                in_path, out, event_cb=lambda e, v: events.append(e)) == out
            assert os.path.exists(out)
            assert os.listdir(tmp_path / name) == ["vocals.wav"]   # its work folder is gone
        assert len(built) == 1
        assert events == ["loading", "device", "device"]

    def test_a_kept_separator_skips_the_memory_check_it_already_passed(self, monkeypatch):
        checked = []
        monkeypatch.setattr(audio_preprocess.memory_headroom, "check_separation", checked.append)
        monkeypatch.setitem(audio_preprocess._BACKENDS, "audio_separator", lambda *a, **k: "out")
        model = audio_preprocess.separation_model()
        monkeypatch.setattr(audio_preprocess, "_kept_separator", (model, object()))
        audio_preprocess.separate_vocals("in.wav", "out.wav", use_gpu=True)
        assert checked == []
        # Another model is loaded beside the kept one (which goes once the call succeeds).
        monkeypatch.setattr(audio_preprocess, "_kept_separator", ("another-model.ckpt", object()))
        audio_preprocess.separate_vocals("in.wav", "out.wav", use_gpu=True)
        monkeypatch.setattr(audio_preprocess, "_kept_separator", None)
        audio_preprocess.separate_vocals("in.wav", "out.wav", use_gpu=True)
        assert checked == [True, True]

    def test_a_failed_call_keeps_nothing(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        monkeypatch.setattr(audio_preprocess, "keep_separator_loaded", True)
        _install_reusable_fake_separator(monkeypatch, fail=True)
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        with pytest.raises(audio_preprocess.VocalSeparationError, match="gpu oom"):
            audio_preprocess.separate_vocals_audio_separator(in_path, str(tmp_path / "vocals.wav"))
        assert audio_preprocess._kept_separator is None

    def test_without_the_switch_each_call_builds_its_own(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        built = _install_reusable_fake_separator(monkeypatch)
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        for name in ("a.wav", "b.wav"):
            audio_preprocess.separate_vocals_audio_separator(in_path, str(tmp_path / name))
        assert len(built) == 2 and audio_preprocess._kept_separator is None


class TestSeparateVocals:
    @pytest.mark.parametrize("backend", ["auto", "audio_separator", "demucs"])
    def test_every_default_name_runs_the_default_model(self, monkeypatch, tmp_path, backend):
        """"demucs" is a value an older title, series default or saved profile
        can still hold; it must not fail with a KeyError."""
        pytest.importorskip("soundfile")
        monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(tmp_path / "models"))
        captured = _install_fake_audio_separator(monkeypatch)
        in_path, out_path = str(tmp_path / "audio.wav"), str(tmp_path / "vocals.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        assert audio_preprocess.separate_vocals(in_path, out_path, backend=backend) == out_path
        assert captured["model"] == audio_preprocess.MEL_ROFORMER_FV4_MODEL

    def test_the_original_model_can_still_be_chosen(self, monkeypatch, tmp_path):
        pytest.importorskip("soundfile")
        monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(tmp_path / "models"))
        captured = _install_fake_audio_separator(monkeypatch)
        in_path, out_path = str(tmp_path / "audio.wav"), str(tmp_path / "vocals.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        audio_preprocess.separate_vocals(in_path, out_path, backend="mel_roformer_original")
        assert captured["model"] == audio_preprocess.MEL_ROFORMER_VOCAL_MODEL

    def test_an_unknown_backend_name_is_rejected(self):
        with pytest.raises(KeyError):
            audio_preprocess.separate_vocals("/fake/audio.wav", "/fake/vocals.wav", backend="nonsense")

    def test_gpu_off_is_refused_with_no_other_engine_to_fall_back_to(self, monkeypatch, tmp_path):
        _install_fake_audio_separator(monkeypatch)
        with pytest.raises(audio_preprocess.VocalSeparationError, match="Turn GPU on"):
            audio_preprocess.separate_vocals("/fake/audio.wav", str(tmp_path / "v.wav"),
                                             backend="auto", use_gpu=False)

    def test_a_cancel_propagates_as_a_cancel(self, monkeypatch):
        def _cancelling_backend(audio_path, out_path, progress_cb=None, cancel_check_cb=None, **_):
            raise audio_preprocess.VocalSeparationCancelled("stopped")

        monkeypatch.setitem(audio_preprocess._BACKENDS, "audio_separator", _cancelling_backend)
        with pytest.raises(audio_preprocess.VocalSeparationCancelled):
            audio_preprocess.separate_vocals("/fake/audio.wav", "/fake/vocals.wav", backend="auto")


class TestSeparateVocalsChunked:
    """Step 4g: the actual new machinery -- chunking the input outside
    the backend, reporting progress per chunk, checking
    for a cancel before each chunk starts, and recombining with a
    crossfade. Tested here directly against _separate_vocals_chunked
    with a tiny chunk_seconds, so a short fixture exercises real
    multi-chunk behavior without needing a large, slow fixture (the
    public separate_vocals_audio_separator wrapper doesn't expose
    chunk_seconds -- it's an internal tuning knob, not a user-facing
    setting)."""

    @staticmethod
    def _identity_process_chunk(chunk_path, chunk_out_path):
        import soundfile as sf
        data, sr = sf.read(chunk_path, dtype="float32", always_2d=True)
        sf.write(chunk_out_path, data, sr)

    def test_a_short_file_within_one_chunk_round_trips_unchanged(self, tmp_path):
        pytest.importorskip("soundfile")
        import soundfile as sf
        in_path, out_path = str(tmp_path / "in.wav"), str(tmp_path / "out.wav")
        data, sr = _write_wav(in_path, seconds=0.5, samplerate=8000)
        seen = []
        audio_preprocess._separate_vocals_chunked(
            in_path, out_path, self._identity_process_chunk,
            chunk_seconds=1.0, overlap_seconds=0.1, progress_cb=lambda f: seen.append(f))
        assert seen == [1.0]
        out_data, out_sr = sf.read(out_path, dtype="float32", always_2d=True)
        assert out_sr == sr
        assert out_data.shape[0] == data.shape[0]

    def test_a_longer_file_is_split_into_multiple_chunks_with_increasing_progress(self, tmp_path):
        pytest.importorskip("soundfile")
        import soundfile as sf
        in_path, out_path = str(tmp_path / "in.wav"), str(tmp_path / "out.wav")
        data, sr = _write_wav(in_path, seconds=1.0, samplerate=8000)
        seen = []
        audio_preprocess._separate_vocals_chunked(
            in_path, out_path, self._identity_process_chunk,
            chunk_seconds=0.3, overlap_seconds=0.05, progress_cb=lambda f: seen.append(f))
        assert len(seen) > 1
        assert seen == sorted(seen)          # strictly increasing
        assert len(seen) == len(set(seen))   # no repeats
        assert seen[-1] == 1.0
        out_data, out_sr = sf.read(out_path, dtype="float32", always_2d=True)
        # Crossfade blending shouldn't meaningfully change the overall
        # length -- close to the original, not wildly off.
        assert abs(out_data.shape[0] - data.shape[0]) < sr * 0.1

    def test_chunked_output_is_equivalent_to_a_single_whole_file_call(self, tmp_path):
        """Exit condition: the chunked path must produce output
        equivalent to running the same (fake) backend once over the
        whole file -- checked here as a waveform-length/RMS sanity
        check, since there's no real model in this sandbox to compare
        actual separation quality against."""
        pytest.importorskip("soundfile")
        import numpy as np
        import soundfile as sf
        in_path = str(tmp_path / "in.wav")
        _write_wav(in_path, seconds=1.0, samplerate=8000)

        single_out = str(tmp_path / "single.wav")
        self._identity_process_chunk(in_path, single_out)
        single_data, sr = sf.read(single_out, dtype="float32", always_2d=True)

        chunked_out = str(tmp_path / "chunked.wav")
        audio_preprocess._separate_vocals_chunked(
            in_path, chunked_out, self._identity_process_chunk,
            chunk_seconds=0.25, overlap_seconds=0.05)
        chunked_data, _ = sf.read(chunked_out, dtype="float32", always_2d=True)

        assert abs(len(chunked_data) - len(single_data)) < sr * 0.1
        assert float(np.sqrt(np.mean(chunked_data ** 2))) == pytest.approx(
            float(np.sqrt(np.mean(single_data ** 2))), rel=0.15)

    def test_chunks_written_as_they_finish_match_one_crossfaded_array(self, tmp_path):
        """Writing each finished chunk out (instead of growing one array) must
        give the very same samples as crossfading the whole thing in memory."""
        pytest.importorskip("soundfile")
        import numpy as np
        import soundfile as sf
        in_path, out_path = str(tmp_path / "in.wav"), str(tmp_path / "out.wav")
        _write_wav(in_path, seconds=1.0, samplerate=8000)
        audio_preprocess._separate_vocals_chunked(
            in_path, out_path, self._identity_process_chunk,
            chunk_seconds=0.25, overlap_seconds=0.05)

        data, sr = sf.read(in_path, dtype="float32", always_2d=True)
        window, overlap = int(0.25 * sr), int(0.05 * sr)
        expected = None
        for start in range(0, len(data), window - overlap):
            chunk = data[start:start + window]
            expected = chunk if expected is None else audio_preprocess._crossfade_append(
                expected, chunk, overlap)
        sf.write(str(tmp_path / "expected.wav"), expected, sr)
        want, _ = sf.read(str(tmp_path / "expected.wav"), dtype="float32", always_2d=True)
        got, _ = sf.read(out_path, dtype="float32", always_2d=True)
        assert np.array_equal(got, want)
        assert sorted(os.listdir(tmp_path)) == ["expected.wav", "in.wav", "out.wav"]

    def test_cancel_check_stops_before_the_next_chunk_starts(self, tmp_path):
        pytest.importorskip("soundfile")
        in_path, out_path = str(tmp_path / "in.wav"), str(tmp_path / "out.wav")
        _write_wav(in_path, seconds=1.0, samplerate=8000)
        calls = []

        def _process_chunk(chunk_path, chunk_out_path):
            calls.append(chunk_path)
            self._identity_process_chunk(chunk_path, chunk_out_path)

        seen_checks = {"n": 0}

        def _cancel_check():
            seen_checks["n"] += 1
            return seen_checks["n"] > 2  # cancel right before the 3rd chunk

        with pytest.raises(audio_preprocess.VocalSeparationCancelled):
            audio_preprocess._separate_vocals_chunked(
                in_path, out_path, _process_chunk,
                chunk_seconds=0.2, overlap_seconds=0.02, cancel_check_cb=_cancel_check)
        assert len(calls) == 2  # never started a 3rd chunk
        assert not os.path.exists(out_path)  # nothing partial written to the real out_path
        assert sorted(os.listdir(tmp_path)) == ["in.wav"]  # nor beside it

    def test_a_real_separation_failure_still_propagates_as_is(self, tmp_path):
        pytest.importorskip("soundfile")
        in_path, out_path = str(tmp_path / "in.wav"), str(tmp_path / "out.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)

        def _boom(chunk_path, chunk_out_path):
            raise audio_preprocess.VocalSeparationError("model exploded")

        with pytest.raises(audio_preprocess.VocalSeparationError, match="model exploded"):
            audio_preprocess._separate_vocals_chunked(in_path, out_path, _boom, chunk_seconds=1.0)


class TestModelDirRespectsPortableModeOverride:
    """Step 10: BAIHE_AUDIO_SEP_MODEL_DIR (set by portable.py's
    activate_portable_mode() under portable mode) overrides the default
    ~/.cache/audio-separator-models -- _MODEL_DIR is a module-level
    constant, so this reimports the module with the env var already set,
    the same as it would be by the time a real process reaches this
    import."""

    def test_env_var_set_overrides_the_default(self, monkeypatch):
        import importlib
        monkeypatch.setenv("BAIHE_AUDIO_SEP_MODEL_DIR", "/portable/model_cache/audio-separator-models")
        try:
            importlib.reload(audio_preprocess)
            assert audio_preprocess.MODEL_DIR == "/portable/model_cache/audio-separator-models"
        finally:
            monkeypatch.delenv("BAIHE_AUDIO_SEP_MODEL_DIR", raising=False)
            importlib.reload(audio_preprocess)

    def test_no_env_var_falls_back_to_the_home_cache_dir(self, monkeypatch):
        import importlib
        monkeypatch.delenv("BAIHE_AUDIO_SEP_MODEL_DIR", raising=False)
        importlib.reload(audio_preprocess)
        assert audio_preprocess.MODEL_DIR == os.path.join(
            os.path.expanduser("~"), ".cache", "audio-separator-models")


class TestModelDownloadGuard:
    """audio-separator downloads the checkpoint to its final name itself, so
    the guard around load_model must keep a cut-off file from surviving --
    and must never delete a complete one."""

    MODEL = audio_preprocess.MEL_ROFORMER_VOCAL_MODEL
    DEAD = 99999999  # no such pid

    @pytest.fixture
    def model_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(tmp_path))
        monkeypatch.setattr(audio_preprocess, "MIN_CHECKPOINT_BYTES", 100)
        monkeypatch.setattr(audio_preprocess.time, "sleep", lambda s: None)
        return tmp_path

    def _complete(self, model_dir, fill=b"x"):
        """A torch-style zip checkpoint over the size floor."""
        import zipfile
        with zipfile.ZipFile(model_dir / self.MODEL, "w") as zf:
            zf.writestr("archive/data.pkl", fill * 500)
        return (model_dir / self.MODEL).read_bytes()

    def _truncated(self, model_dir):
        data = self._complete(model_dir)
        (model_dir / self.MODEL).write_bytes(data[:len(data) // 2])  # no end record

    def _marker(self, model_dir, pid, tag="abcd"):
        import json
        path = model_dir / f"{self.MODEL}.part-{pid}-{tag}"
        path.write_text(json.dumps({"pid": pid, "start": None}))
        return path

    def test_cancel_mid_download_leaves_no_final_file(self, model_dir):
        def load():
            (model_dir / self.MODEL).write_bytes(b"x" * 10)  # half-written
            raise KeyboardInterrupt  # cancel arrives mid-download

        with pytest.raises(KeyboardInterrupt):
            audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert os.listdir(model_dir) == []

    def test_failed_download_leaves_no_final_file(self, model_dir):
        def load():
            (model_dir / self.MODEL).write_bytes(b"x" * 10)
            raise OSError("connection reset")

        with pytest.raises(OSError):
            audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert os.listdir(model_dir) == []

    def test_complete_file_survives_a_load_exception(self, model_dir):
        def load():
            self._complete(model_dir)  # downloaded fine, then the model failed to load
            raise MemoryError("out of memory")

        with pytest.raises(MemoryError):
            audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert os.listdir(model_dir) == [self.MODEL]

    def test_existing_complete_file_survives_a_load_exception(self, model_dir):
        self._complete(model_dir)

        def load():
            raise RuntimeError("wrong device")

        with pytest.raises(RuntimeError):
            audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert (model_dir / self.MODEL).exists()

    def test_complete_file_with_a_dead_marker_keeps_the_file(self, model_dir):
        data = self._complete(model_dir)
        marker = self._marker(model_dir, self.DEAD)
        audio_preprocess._load_with_download_guard(self.MODEL, lambda: None)
        assert not marker.exists()
        assert (model_dir / self.MODEL).read_bytes() == data

    def test_truncated_file_with_a_dead_marker_is_redownloaded(self, model_dir):
        self._truncated(model_dir)
        self._marker(model_dir, self.DEAD)
        seen = []

        def load():
            seen.append((model_dir / self.MODEL).exists())
            self._complete(model_dir, b"y")

        audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert seen == [False]
        assert os.listdir(model_dir) == [self.MODEL]

    def test_truncated_file_without_a_marker_is_replaced_before_load(self, model_dir):
        self._truncated(model_dir)
        seen = []

        def load():
            seen.append((model_dir / self.MODEL).exists())
            self._complete(model_dir, b"y")

        audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert seen == [False]
        assert audio_preprocess._checkpoint_ok(str(model_dir / self.MODEL))

    def test_small_file_without_a_marker_is_replaced_before_load(self, model_dir):
        (model_dir / self.MODEL).write_bytes(b"x" * 10)
        seen = []

        def load():
            seen.append((model_dir / self.MODEL).exists())
            self._complete(model_dir)

        audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert seen == [False]

    def test_complete_file_is_kept_and_loaded(self, model_dir):
        data = self._complete(model_dir)
        loaded = []
        audio_preprocess._load_with_download_guard(self.MODEL, lambda: loaded.append(1))
        assert loaded == [1]
        assert (model_dir / self.MODEL).read_bytes() == data
        assert os.listdir(model_dir) == [self.MODEL]

    def test_incomplete_result_is_an_error_and_removed(self, model_dir):
        def load():
            (model_dir / self.MODEL).write_bytes(b"x" * 10)

        with pytest.raises(audio_preprocess.VocalSeparationError):
            audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert os.listdir(model_dir) == []

    def test_live_other_downloader_is_not_deleted_or_loaded(self, model_dir, monkeypatch):
        self._truncated(model_dir)  # its half-written file
        marker = self._marker(model_dir, 1)  # pid 1: alive, never ours
        monkeypatch.setattr(audio_preprocess, "DOWNLOAD_WAIT_SECONDS", 0.0)
        loaded = []
        with pytest.raises(audio_preprocess.VocalSeparationError, match="in progress"):
            audio_preprocess._load_with_download_guard(self.MODEL, lambda: loaded.append(1))
        assert loaded == []
        assert marker.exists() and (model_dir / self.MODEL).exists()

    def test_waiting_for_another_downloader_respects_cancel(self, model_dir):
        self._marker(model_dir, 1)
        with pytest.raises(audio_preprocess.VocalSeparationCancelled):
            audio_preprocess._load_with_download_guard(
                self.MODEL, lambda: None, cancel_check_cb=lambda: True)

    def test_failed_load_keeps_file_while_another_live_process_downloads(self, model_dir):
        def load():
            (model_dir / self.MODEL).write_bytes(b"x" * 10)
            self._marker(model_dir, 1)  # another process started meanwhile
            raise OSError("boom")

        with pytest.raises(OSError):
            audio_preprocess._load_with_download_guard(self.MODEL, load)
        assert (model_dir / self.MODEL).exists()

    def test_two_threads_never_download_the_same_model_together(self, model_dir):
        import threading
        inside, overlap = [], []
        gate = threading.Event()

        def load():
            inside.append(1)
            if len(inside) > 1:
                overlap.append(1)
            if not (model_dir / self.MODEL).exists():
                gate.wait(0.3)
                self._complete(model_dir)
            inside.pop()

        threads = [threading.Thread(target=audio_preprocess._load_with_download_guard,
                                    args=(self.MODEL, load)) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert overlap == []
        assert os.listdir(model_dir) == [self.MODEL]

    def test_marker_of_a_live_process_is_left_alone(self, model_dir):
        marker = self._marker(model_dir, 1)
        self._complete(model_dir)
        assert audio_preprocess.sweep_interrupted_downloads(str(model_dir)) == 0
        assert marker.exists() and (model_dir / self.MODEL).exists()

    def test_old_marker_of_our_own_pid_is_stale(self, model_dir):
        """A previous process with the same pid left it; not in this
        process's registry, so it is not a live download."""
        marker = self._marker(model_dir, os.getpid())
        self._truncated(model_dir)
        assert audio_preprocess.sweep_interrupted_downloads(str(model_dir)) == 1
        assert os.listdir(model_dir) == []
        assert not marker.exists()

    def test_marker_with_a_different_start_time_is_stale(self, model_dir, monkeypatch):
        import json
        marker = model_dir / f"{self.MODEL}.part-1-abcd"
        marker.write_text(json.dumps({"pid": 1, "start": "old"}))
        monkeypatch.setattr(audio_preprocess, "_process_start", lambda pid: "new")
        assert not audio_preprocess._marker_alive(str(marker))

    def test_marker_older_than_the_age_limit_is_stale(self, model_dir):
        marker = self._marker(model_dir, 1)
        old = audio_preprocess.time.time() - audio_preprocess.MARKER_MAX_AGE_SECONDS - 60
        os.utime(marker, (old, old))
        assert not audio_preprocess._marker_alive(str(marker))

    def test_startup_sweep_removes_a_killed_download(self, model_dir, isolated_db):
        import storage
        self._truncated(model_dir)
        self._marker(model_dir, self.DEAD)
        storage.sweep_stale_temp()
        assert os.listdir(model_dir) == []

    def test_startup_sweep_keeps_a_complete_file(self, model_dir, isolated_db):
        import storage
        self._complete(model_dir)
        self._marker(model_dir, self.DEAD)
        storage.sweep_stale_temp()
        assert os.listdir(model_dir) == [self.MODEL]


    def test_the_later_of_two_racing_starters_backs_off(self, model_dir, monkeypatch):
        import json
        # An earlier live marker appears when we list the folder; it then
        # finishes (is removed) so the second pass downloads.
        earlier = model_dir / f"{self.MODEL}.part-1-early"
        earlier.write_text(json.dumps({"pid": 1, "start": "5"}))
        monkeypatch.setattr(audio_preprocess.uuid, "uuid4",
                            lambda: types.SimpleNamespace(hex="mine0000"))
        monkeypatch.setattr(audio_preprocess, "_process_start", lambda pid: "5" if pid == 1 else "10")
        calls = {"waits": 0}
        real_wait = audio_preprocess._wait_for_other_downloads

        def wait(model, cancel):
            calls["waits"] += 1
            if calls["waits"] == 2:
                earlier.unlink()  # the other starter finished meanwhile
                self._complete(model_dir)
            # first pass: pretend the earlier marker is not yet visible
            if calls["waits"] == 1:
                return
            real_wait(model, cancel)

        monkeypatch.setattr(audio_preprocess, "_wait_for_other_downloads", wait)
        loaded = []
        audio_preprocess._load_with_download_guard(self.MODEL, lambda: loaded.append(1))
        assert calls["waits"] == 2  # backed off once, then saw the finished file
        assert os.listdir(model_dir) == [self.MODEL]

    def test_a_failed_marker_write_leaves_no_registered_marker(self, model_dir, monkeypatch):
        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(audio_preprocess.json, "dump", boom)
        with pytest.raises(OSError):
            audio_preprocess._load_with_download_guard(self.MODEL, lambda: None)
        assert os.listdir(model_dir) == []
        assert not audio_preprocess._active_markers


class TestCancelWhileWaitingThroughTheRealWrapper:
    @pytest.mark.parametrize("backend", ["audio_separator", "auto"])
    def test_cancel_while_waiting_is_a_cancel(self, monkeypatch, tmp_path, backend):
        import json
        pytest.importorskip("soundfile")
        _install_fake_audio_separator(monkeypatch)
        monkeypatch.setattr(audio_preprocess.time, "sleep", lambda s: None)
        (tmp_path / "models").mkdir()
        (tmp_path / "models" / f"{audio_preprocess.MEL_ROFORMER_VOCAL_MODEL}.part-1-abcd").write_text(
            json.dumps({"pid": 1, "start": None}))
        monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(tmp_path / "models"))
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        with pytest.raises(audio_preprocess.VocalSeparationCancelled):
            audio_preprocess.separate_vocals(in_path, str(tmp_path / "v.wav"), backend=backend,
                                             cancel_check_cb=lambda: True)

    def test_guard_errors_are_not_prefixed_as_a_model_load_failure(self, monkeypatch, tmp_path):
        import json
        pytest.importorskip("soundfile")
        _install_fake_audio_separator(monkeypatch)
        monkeypatch.setattr(audio_preprocess, "DOWNLOAD_WAIT_SECONDS", 0.0)
        monkeypatch.setattr(audio_preprocess.time, "sleep", lambda s: None)
        (tmp_path / "models").mkdir()
        (tmp_path / "models" / f"{audio_preprocess.MEL_ROFORMER_VOCAL_MODEL}.part-1-abcd").write_text(
            json.dumps({"pid": 1, "start": None}))
        monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(tmp_path / "models"))
        in_path = str(tmp_path / "audio.wav")
        _write_wav(in_path, seconds=0.3, samplerate=8000)
        with pytest.raises(audio_preprocess.VocalSeparationError) as info:
            audio_preprocess.separate_vocals_audio_separator(in_path, str(tmp_path / "v.wav"))
        assert "failed to load model" not in str(info.value)
        assert "in progress" in str(info.value)


class TestLevelAudio:
    """The Difficult audio levelling copy: one ffmpeg call, never the stored file."""

    @pytest.fixture
    def ffmpeg(self, monkeypatch):
        from lib import proc
        calls = []
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: "/usr/bin/ffmpeg")

        def fake_run(cmd, timeout, **kw):
            calls.append((cmd, timeout, kw))
            with open(cmd[-1], "wb") as f:
                f.write(b"RIFF")
            return proc.CapturedRun(0, "", "", False, False)
        monkeypatch.setattr(proc, "run_captured", fake_run)
        return calls

    def test_builds_a_dynaudnorm_command_for_a_separate_copy(self, ffmpeg, tmp_path):
        src, out = str(tmp_path / "stored.wav"), str(tmp_path / "leveled.wav")
        assert audio_preprocess.level_audio(src, out) == out
        cmd, timeout, kw = ffmpeg[0]
        assert cmd[0] == "ffmpeg" and cmd[cmd.index("-i") + 1] == src and cmd[-1] == out
        assert cmd[cmd.index("-af") + 1] == audio_preprocess.LEVEL_FILTER
        assert cmd[cmd.index("-ar") + 1] == "16000" and cmd[cmd.index("-ac") + 1] == "1"
        assert "-protocol_whitelist" in cmd and timeout == audio_preprocess.LEVEL_TIMEOUT_SECONDS
        assert audio_preprocess.LEVEL_FILTER.startswith("dynaudnorm=")

    def test_without_ffmpeg_it_says_so_and_runs_nothing(self, monkeypatch, tmp_path):
        from lib import proc
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: None)
        monkeypatch.setattr(proc, "run_captured", lambda *a, **k: pytest.fail("ran ffmpeg"))
        with pytest.raises(audio_preprocess.AudioLevelingUnavailable, match="ffmpeg was not found"):
            audio_preprocess.level_audio("a.wav", str(tmp_path / "out.wav"))

    @pytest.mark.parametrize("result", [
        dict(returncode=1, timed_out=False), dict(returncode=None, timed_out=True)])
    def test_a_failed_run_leaves_no_partial_copy(self, monkeypatch, tmp_path, result):
        from lib import proc
        out = str(tmp_path / "out.wav")
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: "ffmpeg")

        def fake_run(cmd, timeout, **kw):
            open(cmd[-1], "wb").close()
            return proc.CapturedRun(result["returncode"], "", "boom /secret/path", result["timed_out"], False)
        monkeypatch.setattr(proc, "run_captured", fake_run)
        with pytest.raises(audio_preprocess.AudioLevelingUnavailable) as caught:
            audio_preprocess.level_audio("a.wav", out)
        assert not os.path.exists(out) and "/secret/path" not in str(caught.value)

    def test_a_cancel_leaves_no_partial_copy(self, monkeypatch, tmp_path):
        from lib import proc
        out = str(tmp_path / "out.wav")
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: "ffmpeg")

        def fake_run(cmd, timeout, cancel=None, **kw):
            assert cancel() is True
            open(cmd[-1], "wb").close()
            return proc.CapturedRun(-9, "", "", False, True)
        monkeypatch.setattr(proc, "run_captured", fake_run)
        with pytest.raises(audio_preprocess.AudioLevelingCancelled):
            audio_preprocess.level_audio("a.wav", out, cancel=lambda: True)
        assert not os.path.exists(out)

    def test_a_crash_while_running_leaves_no_partial_copy(self, monkeypatch, tmp_path):
        from lib import proc
        out = str(tmp_path / "out.wav")
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: "ffmpeg")

        def fake_run(cmd, timeout, **kw):
            open(cmd[-1], "wb").close()
            raise KeyboardInterrupt
        monkeypatch.setattr(proc, "run_captured", fake_run)
        with pytest.raises(KeyboardInterrupt):
            audio_preprocess.level_audio("a.wav", out)
        assert not os.path.exists(out)

    def test_a_worker_keeps_ffmpeg_in_its_own_process_group(self, ffmpeg, tmp_path):
        audio_preprocess.level_audio("a.wav", str(tmp_path / "o.wav"), own_group=False)
        assert ffmpeg[0][2]["own_group"] is False
        audio_preprocess.level_audio("a.wav", str(tmp_path / "o2.wav"))
        assert ffmpeg[1][2]["own_group"] is True

    def test_an_ffmpeg_that_cannot_start_is_a_plain_unavailable(self, monkeypatch, tmp_path):
        from lib import proc
        out = str(tmp_path / "out.wav")
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: "/usr/bin/ffmpeg")

        def fake_run(cmd, timeout, **kw):
            raise PermissionError(13, "Permission denied: '/usr/bin/ffmpeg'")
        monkeypatch.setattr(proc, "run_captured", fake_run)
        with pytest.raises(audio_preprocess.AudioLevelingUnavailable) as caught:
            audio_preprocess.level_audio("a.wav", out)
        assert "could not be started" in str(caught.value) and "/usr/bin" not in str(caught.value)
        assert not os.path.exists(out)

    def test_too_little_disk_space_skips_levelling_before_ffmpeg_runs(self, monkeypatch, tmp_path):
        import media_inspect
        from lib import proc
        monkeypatch.setattr(audio_preprocess.shutil, "which", lambda name: "ffmpeg")
        monkeypatch.setattr(media_inspect, "run_ffprobe", lambda path, timeout: {"format": {"duration": "7200"}})
        monkeypatch.setattr(audio_preprocess.shutil, "disk_usage",
                            lambda path: types.SimpleNamespace(free=100 * 1024 * 1024))
        monkeypatch.setattr(proc, "run_captured", lambda *a, **k: pytest.fail("ran ffmpeg"))
        with pytest.raises(audio_preprocess.AudioLevelingUnavailable, match="not enough free disk space"):
            audio_preprocess.level_audio("a.wav", str(tmp_path / "out.wav"))

    def test_enough_disk_space_for_two_hours_lets_it_run(self, ffmpeg, monkeypatch, tmp_path):
        import media_inspect
        monkeypatch.setattr(media_inspect, "run_ffprobe", lambda path, timeout: {"format": {"duration": "7200"}})
        monkeypatch.setattr(audio_preprocess.shutil, "disk_usage",
                            lambda path: types.SimpleNamespace(free=3 * 1024 ** 3))
        out = str(tmp_path / "out.wav")
        assert audio_preprocess.level_audio("a.wav", out) == out

    @pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
    def test_real_ffmpeg_lifts_quiet_speech_without_clipping_loud_speech(self, tmp_path):
        import math
        import struct
        import wave
        src = str(tmp_path / "in.wav")
        frames = []
        for amp in (400, 20000, 400, 20000):
            frames += [int(amp * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(16000 * 4)]
        with wave.open(src, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(struct.pack(f"<{len(frames)}h", *frames))
        before = os.path.getsize(src)
        out = audio_preprocess.level_audio(src, str(tmp_path / "out.wav"))
        with wave.open(out, "rb") as w:
            data = struct.unpack(f"<{w.getnframes()}h", w.readframes(w.getnframes()))
        peak = lambda k: max(abs(x) for x in data[16000 * (4 * k + 1):16000 * (4 * k + 3)])
        assert peak(2) > 400 * 5 and peak(3) < 32000
        assert os.path.getsize(src) == before


class TestSeparationModel:
    @pytest.fixture
    def models(self, monkeypatch, tmp_path):
        monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(tmp_path))
        monkeypatch.setattr(audio_preprocess, "MIN_CHECKPOINT_BYTES", 1)

        def put(name):
            with zipfile.ZipFile(tmp_path / name, "w") as z:
                z.writestr("w", "x")
        return put

    def test_the_default_is_fv4_when_nothing_is_downloaded(self, models):
        assert audio_preprocess.separation_model("auto") == audio_preprocess.MEL_ROFORMER_FV4_MODEL

    def test_a_pc_with_only_the_original_keeps_it_and_downloads_nothing(self, models):
        models(audio_preprocess.MEL_ROFORMER_VOCAL_MODEL)
        for name in audio_preprocess.DEFAULT_SEPARATION_NAMES:
            assert audio_preprocess.separation_model(name) == audio_preprocess.MEL_ROFORMER_VOCAL_MODEL
        assert audio_preprocess.separation_model("mel_roformer_fv4") == audio_preprocess.MEL_ROFORMER_FV4_MODEL

    def test_fv4_wins_once_it_is_downloaded(self, models):
        models(audio_preprocess.MEL_ROFORMER_VOCAL_MODEL)
        models(audio_preprocess.MEL_ROFORMER_FV4_MODEL)
        assert audio_preprocess.separation_model("auto") == audio_preprocess.MEL_ROFORMER_FV4_MODEL
        assert audio_preprocess.separation_model("mel_roformer_original") == audio_preprocess.MEL_ROFORMER_VOCAL_MODEL

    def test_a_cut_off_fv4_download_does_not_count(self, models, tmp_path):
        models(audio_preprocess.MEL_ROFORMER_VOCAL_MODEL)
        (tmp_path / audio_preprocess.MEL_ROFORMER_FV4_MODEL).write_bytes(b"not a zip")
        assert audio_preprocess.separation_model("auto") == audio_preprocess.MEL_ROFORMER_VOCAL_MODEL

    def test_an_unknown_name_is_a_key_error(self, models):
        with pytest.raises(KeyError):
            audio_preprocess.separation_model("nonsense")

    @staticmethod
    def _write_zip(path):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(zipfile.ZipInfo("w", date_time=(2026, 1, 1, 0, 0, 0)), "x")

    def _fake_separator(self, monkeypatch, tmp_path, calls):
        write_zip = self._write_zip

        class FakeSeparator:
            def __init__(self, model_file_dir=None, **kw):
                pass

            def download_model_and_data(self, model_filename):
                calls.append("download")
                write_zip(tmp_path / model_filename)

            def load_model(self, model_filename):
                calls.append("load")

        fake_module = types.ModuleType("audio_separator.separator")
        fake_module.Separator = FakeSeparator
        monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
        monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_module)

    def _pin_to_the_fake_zip(self, monkeypatch, tmp_path):
        probe = tmp_path / "probe"
        self._write_zip(probe)
        monkeypatch.setitem(audio_preprocess.PINNED_SHA256, audio_preprocess.MEL_ROFORMER_FV4_MODEL,
                            audio_preprocess._file_sha256(str(probe)))

    def test_download_of_a_pinned_model_with_other_bytes_is_removed(self, models, monkeypatch, tmp_path):
        self._fake_separator(monkeypatch, tmp_path, [])
        with pytest.raises(audio_preprocess.VocalSeparationError, match="checksum"):
            audio_preprocess.download_separation_model(audio_preprocess.MEL_ROFORMER_FV4_MODEL)
        assert not (tmp_path / audio_preprocess.MEL_ROFORMER_FV4_MODEL).exists()

    def test_download_of_a_pinned_model_with_the_pinned_bytes_is_kept(self, models, monkeypatch, tmp_path):
        self._fake_separator(monkeypatch, tmp_path, [])
        self._pin_to_the_fake_zip(monkeypatch, tmp_path)
        audio_preprocess.download_separation_model(audio_preprocess.MEL_ROFORMER_FV4_MODEL)
        assert (tmp_path / audio_preprocess.MEL_ROFORMER_FV4_MODEL).exists()

    def test_a_run_never_loads_a_pinned_model_whose_bytes_differ(self, models, monkeypatch, tmp_path):
        calls = []
        self._fake_separator(monkeypatch, tmp_path, calls)
        model = audio_preprocess.MEL_ROFORMER_FV4_MODEL
        separator = sys.modules["audio_separator.separator"].Separator()

        def guarded():
            audio_preprocess._load_with_download_guard(
                model, lambda: separator.load_model(model), fetch=lambda: separator.download_model_and_data(model))

        with pytest.raises(audio_preprocess.VocalSeparationError, match="checksum"):
            guarded()
        assert calls == ["download"] and not (tmp_path / model).exists()
        # A file already on disk is held to the pin too, before it loads.
        self._write_zip(tmp_path / model)
        calls.clear()
        with pytest.raises(audio_preprocess.VocalSeparationError, match="checksum"):
            guarded()
        assert calls == [] and not (tmp_path / model).exists()

    def test_a_fetched_pinned_model_that_is_not_a_zip_is_refused_before_load(self, models, monkeypatch, tmp_path):
        calls = []
        self._fake_separator(monkeypatch, tmp_path, calls)
        model = audio_preprocess.MEL_ROFORMER_FV4_MODEL
        separator = sys.modules["audio_separator.separator"].Separator()
        monkeypatch.setattr(type(separator), "download_model_and_data",
                            lambda self, name: (tmp_path / name).write_bytes(b"not a zip"))
        with pytest.raises(audio_preprocess.VocalSeparationError, match="checksum"):
            audio_preprocess._load_with_download_guard(
                model, lambda: calls.append("load"), fetch=lambda: separator.download_model_and_data(model))
        assert calls == [] and not (tmp_path / model).exists()

    def test_a_run_loads_a_pinned_model_whose_bytes_match_without_hashing_twice(self, models, monkeypatch, tmp_path):
        calls = []
        self._fake_separator(monkeypatch, tmp_path, calls)
        self._pin_to_the_fake_zip(monkeypatch, tmp_path)
        audio_preprocess._pin_verified.clear()
        model = audio_preprocess.MEL_ROFORMER_FV4_MODEL
        separator = sys.modules["audio_separator.separator"].Separator()
        hashes = []
        real = audio_preprocess._file_sha256
        monkeypatch.setattr(audio_preprocess, "_file_sha256", lambda p: hashes.append(p) or real(p))
        for _ in range(2):
            audio_preprocess._load_with_download_guard(
                model, lambda: separator.load_model(model), fetch=lambda: separator.download_model_and_data(model))
        assert calls == ["download", "load", "load"] and len(hashes) == 1

    def test_download_fetches_without_loading(self, models, monkeypatch, tmp_path):
        calls = []

        class FakeSeparator:
            def __init__(self, model_file_dir, **kw):
                calls.append(("dir", model_file_dir))

            def download_model_and_data(self, model_filename):
                calls.append(("download", model_filename))
                with zipfile.ZipFile(tmp_path / model_filename, "w") as z:
                    z.writestr("w", "x")

            def load_model(self, model_filename):
                raise AssertionError("a download must not load the model")

        fake_module = types.ModuleType("audio_separator.separator")
        fake_module.Separator = FakeSeparator
        monkeypatch.setitem(sys.modules, "audio_separator", types.ModuleType("audio_separator"))
        monkeypatch.setitem(sys.modules, "audio_separator.separator", fake_module)
        monkeypatch.setattr(audio_preprocess, "PINNED_SHA256", {})
        audio_preprocess.download_separation_model(audio_preprocess.MEL_ROFORMER_FV4_MODEL)
        assert calls == [("dir", str(tmp_path)), ("download", audio_preprocess.MEL_ROFORMER_FV4_MODEL)]
        assert audio_preprocess.separation_model("auto") == audio_preprocess.MEL_ROFORMER_FV4_MODEL
