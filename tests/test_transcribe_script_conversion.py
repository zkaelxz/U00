"""A Simplified Chinese title gets no Traditional lines, whichever window Whisper drifted in."""
from types import SimpleNamespace

import pytest

pytest.importorskip("opencc")

from services import transcribe_pipeline as tp  # noqa: E402

MIXED = [
    {"start": 0.0, "end": 2.0, "text": "这个东西很好。"},
    {"start": 3.0, "end": 5.0, "text": "後面的頭髮還有這個東西。",
     "words": [{"word": "後面", "start": 3.0, "end": 3.5}, {"word": "頭髮", "start": 3.5, "end": 4.0}]},
]


def _run(language, script, segments):
    run = tp._PipelineRun.__new__(tp._PipelineRun)
    run.o = SimpleNamespace(source_language=language, chinese_script=script)
    run.segments = [dict(s) for s in segments]
    run._convert_to_simplified()
    return run


def test_simplified_title_converts_traditional_lines_and_words():
    run = _run("zh", "simplified", MIXED)
    assert [s["text"] for s in run.segments] == ["这个东西很好。", "后面的头发还有这个东西。"]
    assert [w["word"] for w in run.segments[1]["words"]] == ["后面", "头发"]
    assert [(s["start"], s["end"]) for s in run.segments] == [(0.0, 2.0), (3.0, 5.0)]


@pytest.mark.parametrize("language,script", [("zh", "traditional"), ("ja", "simplified"), ("ko", "simplified")])
def test_other_titles_are_left_alone(language, script):
    assert _run(language, script, MIXED).segments == MIXED


def test_without_opencc_the_lines_stay(monkeypatch):
    monkeypatch.setattr(tp.segment, "opencc_t2s", lambda: (_ for _ in ()).throw(ImportError("opencc")))
    assert _run("zh", "simplified", MIXED).segments == MIXED


def test_the_transcribe_install_task_brings_the_converter():
    import diagnostics
    task = next(t for t in diagnostics.INSTALL_TASKS if t["id"] == "transcribe")
    assert "opencc-python-reimplemented" in task["packages"]
    assert "opencc-python-reimplemented" in task["recommended"]
