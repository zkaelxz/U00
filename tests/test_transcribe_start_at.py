"""Start at: a run that hears the audio only from an offset puts its lines back on the original timeline."""
import json
import queue
import tempfile

import audio_extract
from core import Line
from jobs import process_worker
from services import transcribe_pipeline

ARGS_HEAD = ("a.wav", "whisper", None, "zh", "simplified", "small", 5, 300, 0.5, False, "auto",
             False, False, False, "", False, "whisper", "whisper_diff", None, 1, False, False, 2.0, 0.35,
             False, False, "normal", "standard", None, None)


def _run(monkeypatch, tmp_path, start_at, outcome, cut_bytes=4096):
    monkeypatch.setattr(process_worker, "start_own_process_group", lambda: None)
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    cuts, heard = [], []

    def fake_cut(audio, start, end, out, timeout=None):
        cuts.append((audio, start))
        with open(out, "wb") as f:
            f.write(b"x" * cut_bytes)
    monkeypatch.setattr(audio_extract, "extract_audio_slice", fake_cut)
    monkeypatch.setattr(transcribe_pipeline, "_transcribe_pipeline",
                        lambda rep, audio, *a, **k: heard.append(audio) or outcome)
    q = queue.Queue()
    transcribe_pipeline._transcribe_worker(*ARGS_HEAD, start_at, None, str(tmp_path / "scratch"), q)
    return q.get_nowait(), cuts, heard


def test_the_run_hears_the_cut_and_every_time_moves_back_by_the_offset(monkeypatch, tmp_path):
    words = json.dumps({"h": "x", "w": [[0, 1, 500, 900, 80]]}, separators=(",", ":"))
    outcome = {"lines": [Line(idx=0, start=1.0, end=2.0, zh="你好", word_timings=words)],
               "segments": [{"start": 1.0, "end": 2.0, "text": "你好", "words": [{"start": 1.0, "end": 1.5, "word": "你"}]}],
               "dropped_segments": [{"start": 3.0, "end": 4.0, "text": "x"}], "audio_path": "cut"}
    (kind, result), cuts, heard = _run(monkeypatch, tmp_path, 90.0, outcome)
    assert kind == "ok"
    assert cuts == [("a.wav", 90.0)] and heard[0].endswith("from_start.wav")
    line = result["lines"][0]
    assert (line.start, line.end) == (91.0, 92.0)
    assert json.loads(line.word_timings)["w"] == [[0, 1, 90500, 90900, 80]]
    seg = result["segments"][0]
    assert (seg["start"], seg["end"], seg["words"][0]["start"], seg["words"][0]["end"]) == (91.0, 92.0, 91.0, 91.5)
    assert result["dropped_segments"][0]["start"] == 93.0


def test_no_offset_hears_the_original_and_moves_nothing(monkeypatch, tmp_path):
    outcome = {"lines": [Line(idx=0, start=1.0, end=2.0, zh="你好")], "segments": [], "dropped_segments": []}
    (_, result), cuts, heard = _run(monkeypatch, tmp_path, 0.0, outcome)
    assert cuts == [] and heard == ["a.wav"] and result["lines"][0].start == 1.0


def test_an_offset_past_the_end_ends_as_no_lines_without_running_the_pipeline(monkeypatch, tmp_path):
    (kind, result), _, heard = _run(monkeypatch, tmp_path, 9999.0, {"lines": []}, cut_bytes=44)
    assert (kind, result["failed_reason"]) == ("ok", "no_lines") and heard == []


def test_a_failed_run_is_left_alone(monkeypatch, tmp_path):
    (_, result), _, _ = _run(monkeypatch, tmp_path, 30.0, {"failed_reason": "no_lines", "stage_summary": ""})
    assert result == {"failed_reason": "no_lines", "stage_summary": ""}


def test_an_ffmpeg_failure_past_the_end_also_ends_as_no_lines(monkeypatch, tmp_path):
    def fail(*a, **k):
        raise audio_extract.FfmpegError(1, ["ffmpeg"])
    monkeypatch.setattr(process_worker, "start_own_process_group", lambda: None)
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    monkeypatch.setattr(audio_extract, "extract_audio_slice", fail)
    q = queue.Queue()
    transcribe_pipeline._transcribe_worker(*ARGS_HEAD, 9999.0, None, str(tmp_path / "scratch"), q)
    assert q.get_nowait()[1]["failed_reason"] == "no_lines"
