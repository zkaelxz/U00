"""transcribe_for_timing's decode_randomness: what reaches faster-whisper's transcribe()."""
import types

import pytest

import whisper_models
import whisper_transcribe


class _Model:
    def __init__(self):
        self.calls = []

    def transcribe(self, path, **kwargs):
        self.calls.append(kwargs)
        return iter([]), types.SimpleNamespace(duration=1.0)


@pytest.fixture
def model(monkeypatch):
    m = _Model()
    monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: m)
    monkeypatch.setattr(whisper_transcribe, "_fit_to_speech", lambda *a, **k: None)
    monkeypatch.setattr(whisper_transcribe, "_decode_whole", lambda path: None)
    return m


def _run(**kw):
    whisper_transcribe.transcribe_for_timing("a.wav", model_size="large-v3", **kw)


def test_default_decodes_at_temperature_0_only(model):
    _run()
    assert model.calls[0]["temperature"] == 0.0


def test_sampled_leaves_faster_whispers_own_ladder(model):
    _run(decode_randomness="sampled")
    assert "temperature" not in model.calls[0]


def test_a_lab_case_saved_with_temperature_0_still_runs_the_default(model):
    _run(decode_randomness="temperature_0")
    assert model.calls[0]["temperature"] == 0.0


def test_unknown_choice_is_refused(model):
    with pytest.raises(ValueError):
        _run(decode_randomness="wild")


def test_the_file_is_decoded_once_for_the_decode_and_the_fit_to_speech(monkeypatch):
    import numpy as np
    heard, decoded = [], []

    class Model:
        def transcribe(self, audio, **kwargs):
            heard.append(audio)
            return iter([]), types.SimpleNamespace(duration=1.0)

    samples = np.zeros(16000, dtype=np.float32)
    monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: Model())
    monkeypatch.setattr(whisper_transcribe, "_decode_whole", lambda path: decoded.append(path) or samples)
    monkeypatch.setattr(whisper_transcribe, "_fit_to_speech",
                        lambda result, path, trim_starts=True, audio=None: heard.append(audio))
    _run()
    assert decoded == ["a.wav"]
    assert heard[0] is samples and heard[1] is samples


class _Capped:
    """A model whose one window used `tokens` tokens, across segments."""

    def __init__(self, tokens, accepts=True):
        self.tokens, self.calls = tokens, []
        if not accepts:
            self.transcribe = self._old_transcribe

    def transcribe(self, path, max_new_tokens=None, **kwargs):
        self.calls.append(max_new_tokens)
        segs = [types.SimpleNamespace(start=0.0, end=2.0, text="你好你好", tokens=[1] * self.tokens, words=None)]
        return iter(segs), types.SimpleNamespace(duration=2.0)

    def _old_transcribe(self, path, **kwargs):
        self.calls.append("old")
        return iter([]), types.SimpleNamespace(duration=2.0)


def _patch(monkeypatch, model):
    monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: model)
    monkeypatch.setattr(whisper_transcribe, "_fit_to_speech", lambda *a, **k: None)
    monkeypatch.setattr(whisper_transcribe, "_decode_whole", lambda path: None)


def test_the_token_cap_reaches_the_decode_and_a_loop_that_used_it_is_reported(monkeypatch):
    model = _Capped(tokens=190)
    _patch(monkeypatch, model)
    reports = []
    whisper_transcribe.transcribe_for_timing(
        "a.wav", model_size="large-v3", max_new_tokens=200, on_token_cap=lambda used, cap: reports.append((used, cap)))
    assert model.calls[0] == 200 and reports == [(190, 200)]


def test_a_decode_well_under_the_cap_is_not_reported(monkeypatch):
    model = _Capped(tokens=60)
    _patch(monkeypatch, model)
    reports = []
    whisper_transcribe.transcribe_for_timing(
        "a.wav", model_size="large-v3", max_new_tokens=200, on_token_cap=lambda *a: reports.append(a))
    assert reports == []


def test_no_cap_asked_leaves_the_decode_alone(monkeypatch):
    model = _Capped(tokens=400)
    _patch(monkeypatch, model)
    whisper_transcribe.transcribe_for_timing("a.wav", model_size="large-v3")
    assert model.calls == [None]


def test_the_cap_leaves_room_for_the_prompt_because_faster_whisper_refuses_more_than_448(monkeypatch):
    # prompt + max_new_tokens above the model's 448 raises inside the decode and loses the chunk.
    model = _Capped(tokens=10)
    model.hf_tokenizer = types.SimpleNamespace(
        encode=lambda text, add_special_tokens=False: types.SimpleNamespace(ids=[0] * 150))
    _patch(monkeypatch, model)
    whisper_transcribe.transcribe_for_timing(
        "a.wav", model_size="large-v3", max_new_tokens=440, initial_prompt="names")
    assert 150 + model.calls[0] + 4 <= 448 and model.calls[0] >= 200


def test_a_prompt_that_cannot_be_counted_is_treated_as_a_full_one(monkeypatch):
    model = _Capped(tokens=10)
    _patch(monkeypatch, model)
    whisper_transcribe.transcribe_for_timing(
        "a.wav", model_size="large-v3", max_new_tokens=440, initial_prompt="names")
    assert model.calls[0] + (448 // 2 - 1) + 4 <= 448
