"""Live's auto language: detected per chunk, followed only on steady evidence, translated in the language heard."""
import pytest

import whisper_transcribe
from lib.errors import InvalidInputError
from live import live_language, live_pipeline
from live import live_translate as lt
from services import live_service


def test_first_chunk_sets_the_language_and_one_odd_chunk_does_not_move_it():
    follower = live_language.LanguageFollower(["ja", "zh"])
    assert follower.language_for("ja") == "ja"
    follower.observe("ja")
    follower.observe("zh")
    assert follower.language_for("zh") == "ja"
    follower.observe("ja")   # a lone disagreement is forgotten
    follower.observe("zh")
    assert follower.language_for("zh") == "ja"


def test_two_chunks_in_a_row_move_the_language():
    follower = live_language.LanguageFollower(["ja", "zh"])
    follower.observe("ja")
    follower.observe("zh")
    follower.observe("zh")
    assert follower.language_for("ja") == "zh"


def test_detection_ignores_languages_that_were_not_ticked(monkeypatch, tmp_path):
    import asr_backend
    import whisper_models

    class Model:
        def detect_language(self, audio):
            return "ru", 0.9, [("ru", 0.9), ("ko", 0.06), ("ja", 0.04)]
    monkeypatch.setattr(asr_backend, "load_audio_16k", lambda path: [0.0] * 10)
    monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: Model())
    assert live_language.detect_chunk_language("x.wav", "small", False, ["ja", "zh"], "zh") == "ja"


def _chunk(monkeypatch, tmp_path, detected, text="こんにちは"):
    import asr_backend
    import whisper_models
    heard = {}

    class Model:
        def detect_language(self, audio):
            return detected, 0.9, [(detected, 0.9)]
    monkeypatch.setattr(asr_backend, "load_audio_16k", lambda path: [0.0])
    monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: Model())
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                        lambda path, **kw: heard.update(kw) or [{"start": 0.0, "end": 1.0, "text": text}])
    path = tmp_path / "chunk_00000.wav"
    path.write_bytes(b"x")
    return str(path), heard


def test_cues_carry_the_followed_language_and_whisper_is_told_it(monkeypatch, tmp_path):
    path, heard = _chunk(monkeypatch, tmp_path, "ja")
    follower = live_language.LanguageFollower(["ja", "zh"])
    cues = lt.process_chunk(path, 0, 10, "auto", "small", None, translate=False, follower=follower)
    assert heard["language"] == "ja" and cues[0]["lang"] == "ja"


def test_a_chunk_with_no_speech_does_not_vote(monkeypatch, tmp_path):
    path, _ = _chunk(monkeypatch, tmp_path, "ko", text="  ")
    follower = live_language.LanguageFollower(["ja", "ko"])
    lt.process_chunk(path, 0, 10, "auto", "small", None, translate=False, follower=follower)
    assert follower.current is None


def test_a_fixed_language_cue_has_no_lang(monkeypatch, tmp_path):
    path, _ = _chunk(monkeypatch, tmp_path, "ja")
    cues = lt.process_chunk(path, 0, 10, "ja", "small", None, translate=False)
    assert "lang" not in cues[0]


def test_queued_chunks_are_translated_in_the_language_each_was_heard():
    def work(idx, lang):
        return live_pipeline._Work(idx, [{"id": idx, "lang": lang, "text": "x"}] if lang else [], None, 1)
    runs = live_pipeline._language_runs([work(0, "ja"), work(1, "ja"), work(2, None), work(3, "zh"), work(4, "ja")])
    assert [[w.idx for w in run] for run in runs] == [[0, 1, 2], [3], [4]]


@pytest.mark.parametrize("chosen", [["ja"], ["ja", "xx"], "ja", []])
def test_auto_needs_two_known_languages(chosen):
    with pytest.raises(InvalidInputError):
        live_service._auto_languages(chosen)


def test_auto_defaults_to_every_language_in_a_fixed_order():
    assert live_service._auto_languages(None) == ["zh", "ja", "ko", "id", "th"]
    assert live_service._auto_languages(["ko", "ja"]) == ["ja", "ko"]

