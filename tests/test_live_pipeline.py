"""
tests/test_live_pipeline.py -- Live translation runs on its own thread: Whisper for
the next chunk never waits for the translator, cues still land in source order, a
backlog of translations is shown untranslated (counted) instead of growing, and
Stop, cancel, stream end and an error each leave no thread behind.

Whisper, the stream, ffmpeg and the engine are fakes; chunk files are real WAVs.
Every wait is on an event or a condition, never a fixed sleep.
"""
import os
import sys
import threading
import types
import time
import wave

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import background_jobs
from jobs import job_launch, job_table
import whisper_transcribe
from live import live_pipeline
from live import live_translate as lt
from live import live_whisper
from engine_backends import shared
from engine_backends import local
from engine_backends.shared import request_translations_with_retry

RATE = 8000
PROMPT = 3.0


def _wait(cond, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _wav(path, seconds=10):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"\x00\x00" * int(RATE * seconds))


def _killed_wav(path, seconds):
    """A WAV as ffmpeg leaves one it was killed while writing: the placeholder
    sizes (0xFFFFFFFF) are still in its header."""
    _wav(path, seconds)
    with open(path, "r+b") as fh:
        data = bytearray(fh.read())
        data[4:8] = b"\xff\xff\xff\xff"
        at = data.index(b"data") + 4
        data[at:at + 4] = b"\xff\xff\xff\xff"
        fh.seek(0)
        fh.write(data)


class FakeProc:
    def __init__(self):
        self.error = None
        self.code = None

    def poll(self):
        return self.code


class Stream:
    def __init__(self, out_dir):
        self.out_dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.count = 0

    def add(self, n=1, seconds=10):
        for _ in range(n):
            _wav(os.path.join(self.out_dir, f"chunk_{self.count:05d}.wav"), seconds)
            self.count += 1


def _translator_threads():
    return [t for t in threading.enumerate() if t.name == "live-translate" and t.is_alive()]


@pytest.fixture
def job(isolated_db, monkeypatch, tmp_path):
    background_jobs.clear_all_jobs()
    # The fake stream hands over whole-slot chunks, as a capture without the first-chunk lead-in does.
    monkeypatch.setattr(lt.live_audio, "first_chunk_lead_in", lambda *a: 0.0)
    proc = FakeProc()
    stops = []
    monkeypatch.setattr(lt, "resolve_stream_url", lambda url, **kw: "http://stream")
    monkeypatch.setattr(lt, "start_segment_capture", lambda *a, **k: proc)
    monkeypatch.setattr(lt, "stop_capture", lambda p, **kw: stops.append(kw))
    monkeypatch.setattr(live_whisper, "warm_up", lambda size, gpu, cb=None: None)
    monkeypatch.setattr(live_whisper, "POLL_SECONDS", 0.005)
    monkeypatch.setattr(live_whisper, "ABANDON_GRACE_SECONDS", 0.05)
    published, stats, notes, keys = [], [], [], []
    real_set_result = background_jobs.set_result

    def record(job_id, result, **kw):
        published.append([dict(c) for c in result] if isinstance(result, list) else result)
        return real_set_result(job_id, result, **kw)
    monkeypatch.setattr(background_jobs, "set_result", record)
    out_dir = str(tmp_path / "chunks")

    def start(job_id, engine, **kw):
        kw.setdefault("overlap_seconds", 0)
        kw.setdefault("poll_interval", 0.02)
        return job_launch.start_job(
            job_id, lt.run_live_job, job_id, "http://example.com/live", out_dir, 10, "zh",
            "small", engine, report_note=lambda text, key=None: notes.append(text) or keys.append(key),
            report_stats=lambda numbers: stats.append(dict(numbers)), **kw)

    start.proc, start.stops, start.published, start.stats, start.notes = proc, stops, published, stats, notes
    start.keys = keys
    yield Stream(out_dir), start
    for jid in list(job_table._jobs):
        lt.bump_generation(jid)
        background_jobs.request_cancel(jid)
    _wait(lambda: not background_jobs.list_running_jobs(), 5)
    background_jobs.clear_all_jobs()


def _result(job_id):
    return background_jobs.get_status(job_id).get("result") or []


def _ended(job_id, timeout=8.0):
    return _wait(lambda: background_jobs.get_status(job_id)["status"] != "running", timeout)


def _whisper_by_chunk(monkeypatch, cues_per_chunk=2, block=None):
    """Whisper that returns `cues_per_chunk` lines named after the chunk; `seen`
    gets the chunk index of every call and `called[idx]` is set as it starts."""
    seen, called = [], {}

    def whisper(path, **kw):
        idx = int(os.path.basename(path)[-9:-4])
        seen.append(idx)
        called.setdefault(idx, threading.Event()).set()
        if block is not None and idx in block:
            block[idx].wait(20)
        return [{"start": i + 0.1, "end": i + 0.9, "text": f"c{idx}l{i}"} for i in range(cues_per_chunk)]
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)

    def started(idx):
        return called.setdefault(idx, threading.Event())
    return seen, started


class Gate:
    """An engine whose request for a line waits until the test opens its gate."""
    name = "fake"

    def __init__(self, held=()):
        self.held = set(held)
        self.entered = {t: threading.Event() for t in held}
        self.open = {t: threading.Event() for t in held}
        self.calls = []

    def translate_batch(self, lines, context):
        self.calls.append((list(lines), list(context.get("line_ids") or [])))
        for text in lines:
            if text in self.held:
                self.entered[text].set()
                self.open[text].wait(20)
        return [f"EN {t}" for t in lines]


class TestTranslationOnItsOwnThread:
    def test_whisper_for_the_next_chunk_starts_while_the_previous_chunk_is_translated(
            self, job, monkeypatch):
        stream, start = job
        seen, whisper_started = _whisper_by_chunk(monkeypatch)
        engine = Gate(held=["c0l0"])
        stream.add(3)
        assert start("live_overlap", engine)
        assert engine.entered["c0l0"].wait(PROMPT)
        # Chunk 0's translation is still held; Whisper must reach chunk 1 anyway.
        assert whisper_started(1).wait(PROMPT)
        assert _wait(lambda: len(_result("live_overlap")) == 4)
        assert not engine.open["c0l0"].is_set()
        assert [c["translation"] for c in _result("live_overlap")] == ["pending"] * 4
        engine.open["c0l0"].set()
        assert _wait(lambda: [c["translation"] for c in _result("live_overlap")] == ["done"] * 4)
        result = _result("live_overlap")
        assert [c["id"] for c in result] == [0, 1, 2, 3]
        assert [c["translated"] for c in result] == ["EN c0l0", "EN c0l1", "EN c1l0", "EN c1l1"]

    def test_every_published_list_is_in_source_order_and_never_loses_a_cue(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch)
        engine = Gate(held=["c0l0", "c1l0"])
        stream.add(2)
        assert start("live_order", engine)
        assert engine.entered["c0l0"].wait(PROMPT)
        stream.add(2)
        assert _wait(lambda: len(_result("live_order")) == 6)
        engine.open["c0l0"].set()
        assert engine.entered["c1l0"].wait(PROMPT)
        engine.open["c1l0"].set()
        assert _wait(lambda: [c["translation"] for c in _result("live_order")] == ["done"] * 6)
        for snapshot in start.published:
            ids = [c["id"] for c in snapshot]
            assert ids == list(range(len(ids)))
        # Translations land chunk by chunk, oldest first.
        done_order = []
        for snapshot in start.published:
            for c in snapshot:
                if c["translation"] == "done" and c["id"] not in done_order:
                    done_order.append(c["id"])
        assert done_order == sorted(done_order)

    def test_a_failed_translation_keeps_the_transcript_with_a_redacted_note(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)

        class Down:
            name = "fake"

            def translate_batch(self, lines, context):
                raise RuntimeError("api down, key sk-ant-abcdefghijklmnopqrstu")
        stream.add(3)
        assert start("live_fail", Down())
        assert _wait(lambda: len(_result("live_fail")) == 2
                     and all(c["translation"] == "failed" for c in _result("live_fail")))
        for c in _result("live_fail"):
            assert c["text"].startswith("c") and c["translated"].startswith("[translation failed")
            assert "sk-ant" not in c["translated"]

    def test_chunks_that_waited_go_together_in_one_request_by_id(self, job, monkeypatch):
        stream, start = job
        seen, whisper_started = _whisper_by_chunk(monkeypatch)
        engine = Gate(held=["c0l0"])
        stream.add(2)
        assert start("live_merge", engine)
        assert engine.entered["c0l0"].wait(PROMPT)
        for idx in (1, 2):
            stream.add(1)
            assert whisper_started(idx).wait(PROMPT)
        assert _wait(lambda: len(_result("live_merge")) == 6)
        engine.open["c0l0"].set()
        assert _wait(lambda: [c["translation"] for c in _result("live_merge")] == ["done"] * 6)
        assert [c["translated"] for c in _result("live_merge")] == [
            "EN c0l0", "EN c0l1", "EN c1l0", "EN c1l1", "EN c2l0", "EN c2l1"]
        # Chunk 0 alone, then chunks 1 and 2 in one request whose lines carry their own ids.
        assert [lines for lines, _ in engine.calls] == [["c0l0", "c0l1"], ["c1l0", "c1l1", "c2l0", "c2l1"]]
        assert len(set(engine.calls[1][1])) == 4
        assert start.stats[-1]["translations_skipped"] == 0
        assert _wait(lambda: start.stats[-1]["chunks_measured"] == 3)

    def test_a_failing_sentence_in_merged_chunks_fails_only_its_own_chunk(self, job, monkeypatch):
        from live import live_cue_translation
        stream, start = job
        _, whisper_started = _whisper_by_chunk(monkeypatch)

        class NoMergedReply(Gate):
            def translate_batch(self, lines, context):
                replies = super().translate_batch(lines, context)
                return [] if len(lines) > 2 else replies
        real = live_cue_translation.CueTranslator.translate

        def translate(self, text):
            if text == "c1l0":
                raise RuntimeError("term lookup broke")
            return real(self, text)
        monkeypatch.setattr(live_cue_translation.CueTranslator, "translate", translate)
        engine = NoMergedReply(held=["c0l0"])
        stream.add(2)
        assert start("live_merge_fail", engine)
        assert engine.entered["c0l0"].wait(PROMPT)
        for idx in (1, 2):
            stream.add(1)
            assert whisper_started(idx).wait(PROMPT)
        assert _wait(lambda: len(_result("live_merge_fail")) == 6)
        engine.open["c0l0"].set()
        assert _wait(lambda: "pending" not in [c["translation"] for c in _result("live_merge_fail")])
        result = _result("live_merge_fail")
        assert [c["translation"] for c in result] == ["done", "done", "failed", "failed", "done", "done"]
        assert [c["translated"] for c in result[4:]] == ["EN c2l0", "EN c2l1"]
        assert "term lookup broke" in result[2]["translated"]

    def test_a_full_queue_skips_the_oldest_waiting_chunk_and_whisper_never_waits(
            self, job, monkeypatch):
        stream, start = job
        monkeypatch.setattr(live_pipeline, "MAX_TRANSLATE_BACKLOG", 1)
        seen, whisper_started = _whisper_by_chunk(monkeypatch)
        engine = Gate(held=["c0l0"])
        stream.add(2)
        assert start("live_full", engine)
        assert engine.entered["c0l0"].wait(PROMPT)
        # Chunks 1, 2 and 3 are transcribed while chunk 0 is still being translated.
        for idx in (1, 2, 3):
            stream.add(1)
            assert whisper_started(idx).wait(PROMPT)
        assert _wait(lambda: [c["translation"] for c in _result("live_full")][2:6]
                     == ["skipped", "skipped", "skipped", "skipped"])
        assert _wait(lambda: start.stats and start.stats[-1]["translations_skipped"] == 4)
        engine.open["c0l0"].set()
        assert _wait(lambda: [c["translation"] for c in _result("live_full")]
                     == ["done", "done", "skipped", "skipped", "skipped", "skipped", "done", "done"])
        skipped = [c for c in _result("live_full") if c["translation"] == "skipped"]
        assert all(c["translated"] == "" and c["text"] for c in skipped)
        assert any("Skipped translating 4 lines" in n for n in start.notes), start.notes
        # The engine was never asked for the skipped lines.
        asked = {t for lines, _ in engine.calls for t in lines}
        assert not asked & {"c1l0", "c1l1", "c2l0", "c2l1"}


class TestStopsLeaveNothingBehind:
    @staticmethod
    def _abortable(entered):
        """Like Ollama: a request that polls the abort check the job sets."""
        class Abortable:
            name = "fake"

            def translate_batch(self, lines, context):
                entered.set()
                check = local.abort_check_var.get()
                assert check is not None, "the worker thread must carry the abort check"
                while not check():
                    time.sleep(0.005)
                raise shared.TranslationCancelled("cancelled")
        return Abortable()

    def test_stop_now_ends_the_worker_and_publishes_nothing_more(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch)
        entered = threading.Event()
        stream.add(2)
        assert start("live_stopnow", self._abortable(entered))
        assert entered.wait(PROMPT)
        before = len(start.published)
        lt.bump_generation("live_stopnow")
        background_jobs.request_cancel("live_stopnow")
        assert _ended("live_stopnow", PROMPT)
        assert _translator_threads() == []
        assert len(start.published) == before
        assert start.stops == [{"kill": True}]

    def test_a_plain_cancel_marks_the_untranslated_lines_cancelled(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch)
        entered = threading.Event()
        stream.add(2)
        assert start("live_cancel", self._abortable(entered))
        assert entered.wait(PROMPT)
        background_jobs.request_cancel("live_cancel")
        assert _ended("live_cancel", PROMPT)
        assert _translator_threads() == []
        assert [c["translation"] for c in _result("live_cancel")] == ["cancelled", "cancelled"]

    def test_stop_once_transcribes_the_waiting_chunks_and_the_final_partial_one(
            self, job, monkeypatch):
        stream, start = job
        hold = {0: threading.Event()}
        seen, whisper_started = _whisper_by_chunk(monkeypatch, cues_per_chunk=1, block=hold)
        engine = Gate()
        stream.add(3)   # 0 and 1 complete, 2 is the one ffmpeg was still writing
        assert start("live_finish", engine)
        assert whisper_started(0).wait(PROMPT)
        assert live_pipeline.request_finish("live_finish")
        assert not live_pipeline.request_finish("live_finish")   # once only
        hold[0].set()
        assert _ended("live_finish")
        assert seen == [0, 1, 2]
        assert [(c["text"], c["translation"]) for c in _result("live_finish")] == [
            ("c0l0", "done"), ("c1l0", "done"), ("c2l0", "done")]
        assert background_jobs.get_status("live_finish")["cancel_requested"] is False
        assert start.stops == [{}]   # a graceful stop: ffmpeg flushes its last segment
        assert _translator_threads() == []

    def test_stop_translates_every_waiting_chunk_while_the_engine_is_busy(self, job, monkeypatch):
        stream, start = job
        hold = {1: threading.Event()}
        seen, whisper_started = _whisper_by_chunk(monkeypatch, cues_per_chunk=1, block=hold)
        engine = Gate(held=["c0l0"])
        stream.add(3)
        assert start("live_drain", engine)
        assert engine.entered["c0l0"].wait(PROMPT)
        assert whisper_started(1).wait(PROMPT)
        stream.add(1)
        assert live_pipeline.request_finish("live_drain")
        hold[1].set()
        # Chunks 1-3 are now handed over while chunk 0's request is still held.
        assert _wait(lambda: start.stats and (start.stats[-1]["translate_queue"] == 3
                                              or start.stats[-1]["translations_skipped"]))
        engine.open["c0l0"].set()
        assert _ended("live_drain")
        assert seen == [0, 1, 2, 3]
        assert [(c["text"], c["translation"]) for c in _result("live_drain")] == [
            ("c0l0", "done"), ("c1l0", "done"), ("c2l0", "done"), ("c3l0", "done")]

    def test_the_stream_ending_captions_the_final_chunk(self, job, monkeypatch):
        stream, start = job
        seen, _ = _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        stream.add(2)
        assert start("live_end", Gate())
        assert _wait(lambda: [c["translation"] for c in _result("live_end")] == ["done"])
        start.proc.code = 0
        assert _ended("live_end")
        assert seen == [0, 1]
        assert [c["translation"] for c in _result("live_end")] == ["done", "done"]
        assert _translator_threads() == []

    def test_an_error_before_any_chunk_drops_the_waiting_chunks(self, job, monkeypatch):
        # Once a chunk is captioned, a break reconnects instead (TestStreamBreaks).
        stream, start = job
        seen, _ = _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        stream.add(3)
        start.proc.error = "The stream stopped sending data."
        assert start("live_err", Gate())
        assert _ended("live_err")
        assert background_jobs.get_status("live_err")["status"] == "error"
        assert seen == []
        assert _translator_threads() == []

    def test_a_finish_request_wakes_an_idle_loop_at_once(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        stream.add(2)
        # A poll this long would hold the job for a minute if Stop did not wake it.
        assert start("live_wake", Gate(), poll_interval=60)
        assert _wait(lambda: [c["translation"] for c in _result("live_wake")] == ["done"])
        assert _wait(lambda: "Capturing audio" in background_jobs.get_status("live_wake")["message"])
        began = time.monotonic()
        assert live_pipeline.request_finish("live_wake")
        assert _ended("live_wake", PROMPT)
        assert time.monotonic() - began < PROMPT

    def test_the_idle_wait_defaults_to_a_quarter_second(self):
        import inspect
        assert inspect.signature(lt.run_live_job).parameters["poll_interval"].default == 0.25


class TestLagFigures:
    def test_stats_are_numbers_only_and_follow_the_chunks(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        stream.add(2)
        assert start("live_stats", Gate())
        # ">=": the two chunks already waiting can both finish between two polls.
        for done in (1, 2, 3):
            assert _wait(lambda: len([c for c in _result("live_stats")
                                      if c["translation"] == "done"]) >= done)
            stream.add(1)
        # The last add() lets a fourth chunk finish too, so the newest figures may already
        # count 4: look for the ones published when the third chunk was measured.
        third = lambda: [s for s in start.stats if s["chunks_measured"] == 3]  # noqa: E731
        assert _wait(third)
        last = third()[-1]
        assert set(last) == {"lag_seconds", "processing_seconds", "translations_skipped",
                             "translate_queue", "chunks_measured", "reconnect_attempt",
                             "overlap_matched", "overlap_fallback"}
        assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in last.values())
        # The lag of the newest chunk is at least its own audio (10 s).
        assert last["lag_seconds"] >= 10.0
        assert 0.0 <= last["processing_seconds"] < last["lag_seconds"]

    def test_the_median_is_rolling_over_the_last_chunks(self):
        stats = live_pipeline.LagStats(lambda numbers: None)
        for total in (100.0, 1.0, 2.0, 3.0, 4.0, 5.0):
            stats.chunk_done(10.0, total)
        assert stats.figures()["processing_seconds"] == 3.0   # 100 s fell out of the window
        assert stats.figures()["lag_seconds"] == 15.0


class TestCpuNoteWhenBehind:
    @staticmethod
    def _noted(device):
        notes = []
        stage = live_pipeline.Stage(lambda *a, **k: None, lambda text, key=None: notes.append(text),
                                    "ja-1.5b", device, 60.0, None, 10)
        stage.audio = 10.0
        stage.transcribed(0, 17.5)
        return notes

    def test_a_cpu_session_that_falls_behind_is_told_to_tick_gpu(self):
        (note,) = self._noted("CPU")
        assert "slower than the stream" in note and "on the CPU" in note and "tick GPU" in note

    def test_a_gpu_session_gets_only_the_plain_note(self):
        (note,) = self._noted("GPU")
        assert "slower than the stream" in note and "CPU" not in note


class TestOverlapJoinCounts:
    def test_the_stats_count_matched_and_fallback_joins_separately(self):
        stats = live_pipeline.LagStats(lambda numbers: None)
        for outcome in ("matched", "matched", "fallback"):
            stats.overlap_joined(outcome)
        figures = stats.figures()
        assert (figures["overlap_matched"], figures["overlap_fallback"]) == (2, 1)


class TestOneRequestPerChunk:
    def test_a_chunk_is_one_id_keyed_request(self, job, monkeypatch):
        stream, start = job
        _whisper_by_chunk(monkeypatch, cues_per_chunk=3)
        engine = Gate()
        stream.add(2)
        assert start("live_batch", engine)
        assert _wait(lambda: [c["translation"] for c in _result("live_batch")] == ["done"] * 3)
        assert engine.calls == [(["c0l0", "c0l1", "c0l2"], [1, 2, 3])]


class IdKeyedEngine:
    """The real id-keyed request path with a scripted model reply."""
    name = "fake"

    def __init__(self, reply):
        self.reply = reply
        self.requests = []

    def translate_batch(self, lines, context):
        def call_model(numbered):
            self.requests.append(numbered)
            return self.reply(numbered)
        return request_translations_with_retry(lines, None, call_model, max_retries=0)


class TestChunkTranslator:
    def _feed(self, engine, texts):
        from live import live_cue_feed
        from live import live_cue_translation
        cues = live_cue_feed.pending_cues(
            [{"start": i, "end": i + 1, "text": t} for i, t in enumerate(texts)], 0.0, 0)
        translator = live_cue_translation.CueTranslator(engine, "zh")
        live_cue_feed.translate_cues(cues, translator, lambda: None)
        return cues, translator

    def test_a_reordered_reply_is_matched_by_id(self):
        import json
        engine = IdKeyedEngine(lambda numbered: json.dumps({"3": "C", "1": "A", "2": "B"}))
        cues, _ = self._feed(engine, ["a", "b", "c"])
        assert [c["translated"] for c in cues] == ["A", "B", "C"]
        assert len(engine.requests) == 1

    def test_only_the_missing_ids_are_asked_again_one_by_one(self):
        import json

        def reply(numbered):
            if numbered.count("\n") >= 1:   # the whole chunk: id 2 is left out
                return json.dumps({"1": "A", "3": "C"})
            line_id = numbered.split(".", 1)[0]
            return json.dumps({line_id: "B"})
        engine = IdKeyedEngine(reply)
        cues, _ = self._feed(engine, ["a", "b", "c"])
        assert [(c["translated"], c["translation"]) for c in cues] == [
            ("A", "done"), ("B", "done"), ("C", "done")]
        assert len(engine.requests) == 2 and "b" in engine.requests[1]
        assert "a" not in engine.requests[1] and "c" not in engine.requests[1]

    def test_a_failed_chunk_request_falls_back_to_one_request_per_cue(self):
        calls = []

        class FailsOnBatches:
            name = "fake"

            def translate_batch(self, lines, context):
                calls.append(list(lines))
                if len(lines) > 1:
                    raise RuntimeError("too long")
                return [f"EN {lines[0]}"]
        cues, _ = self._feed(FailsOnBatches(), ["a", "b"])
        assert [c["translated"] for c in cues] == ["EN a", "EN b"]
        assert calls == [["a", "b"], ["a"], ["b"]]

    def test_the_chunk_request_carries_the_last_four_pairs_as_context(self):
        contexts = []

        class Capturing:
            name = "fake"

            def translate_batch(self, lines, context):
                contexts.append(context)
                return [f"EN {t}" for t in lines]
        from live import live_cue_feed
        from live import live_cue_translation
        translator = live_cue_translation.CueTranslator(Capturing(), "zh")
        for chunk in (["a", "b", "c"], ["d", "e", "f"]):
            cues = live_cue_feed.pending_cues(
                [{"start": 0, "end": 1, "text": t} for t in chunk], 0.0, 0)
            live_cue_feed.translate_cues(cues, translator, lambda: None)
        assert [s for s, _ in contexts[-1]["recent_context"]] == ["a", "b", "c"]
        assert contexts[-1]["line_ids"] == [4, 5, 6]
        assert contexts[-1]["recent_as_data"] is True


class TestCueBoardOrder:
    def test_a_cue_never_starts_before_the_one_above_it(self, monkeypatch):
        published = []
        monkeypatch.setattr(background_jobs, "set_result", lambda job_id, result, **kw: published.append(result))
        board = live_pipeline.CueBoard("board_order", lambda: True)
        board.add([{"id": 0, "start": 10.0, "end": 12.0, "text": "a"},
                   {"id": 1, "start": 19.0, "end": 20.0, "text": "b"}])
        board.add([{"id": 2, "start": 17.0, "end": 18.5, "text": "c"},
                   {"id": 3, "start": 21.0, "end": 22.0, "text": "d"}])
        assert [(c["start"], c["end"]) for c in published[-1]] == [
            (10.0, 12.0), (19.0, 20.0), (19.0, 20.5), (21.0, 22.0)]


class TestStreamBreaks:
    """A break once the session has captioned a chunk reconnects: the page link
    is resolved again, a new capture carries on the chunk numbering, and the
    captions and translator stay. Delays are shrunk; the stream is a fake."""

    @pytest.fixture
    def breaks(self, job, monkeypatch):
        stream, start = job
        monkeypatch.setattr(lt, "RECONNECT_DELAYS", (0.01,))
        resolves, captures = [], []

        def resolve(url, **kw):
            resolves.append(kw)
            outcome = breaks.resolve_outcomes.pop(0) if breaks.resolve_outcomes else "http://stream2"
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        def capture(url, out_dir, seconds, **kw):
            captures.append((url, kw))
            start.proc = FakeProc()
            return start.proc
        monkeypatch.setattr(lt, "resolve_stream_url", resolve)
        monkeypatch.setattr(lt, "start_segment_capture", capture)

        class Breaks:
            pass
        breaks = Breaks()
        breaks.stream, breaks.start = stream, start
        breaks.resolves, breaks.captures, breaks.resolve_outcomes = resolves, captures, []
        return breaks

    def test_a_break_reconnects_and_keeps_the_captions_and_numbering(self, breaks, monkeypatch):
        b = breaks
        seen, _ = _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        engine = Gate()
        b.stream.add(2)
        assert b.start("live_break", engine)
        assert _wait(lambda: [c["text"] for c in _result("live_break")] == ["c0l0"])
        b.start.proc.error = "The stream stopped sending audio."
        # The broken capture's last (partial) chunk is captioned, then a new capture starts.
        assert _wait(lambda: len(b.captures) == 2)
        assert [c["text"] for c in _result("live_break")] == ["c0l0", "c1l0"]
        url, kw = b.captures[1]
        assert url == "http://stream2" and kw["start_number"] == 2 and kw["live_only"] is True
        assert b.resolves[-1]["live_only"] is True
        assert any(s.get("reconnect_attempt") == 1 for s in b.start.stats)
        assert "reconnecting" in background_jobs.get_status("live_break")["message"].lower() \
            or "stream found again" in background_jobs.get_status("live_break")["message"].lower()
        assert any(n.startswith("Stream broke off: The stream stopped sending audio.")
                   for n in b.start.notes)
        b.stream.add(2)   # chunk_00002 and its successor from the new capture
        assert _wait(lambda: [c["text"] for c in _result("live_break")] == ["c0l0", "c1l0", "c2l0"])
        assert _wait(lambda: any(n.startswith("Reconnected after") for n in b.start.notes))
        assert _wait(lambda: b.start.stats[-1]["reconnect_attempt"] == 0)
        assert seen == [0, 1, 2]
        # One translator for the whole session: the new chunk is sent with the earlier lines.
        assert _wait(lambda: [c["translation"] for c in _result("live_break")] == ["done"] * 3)
        assert background_jobs.get_status("live_break")["status"] == "running"

    def test_a_break_moves_later_lines_by_the_time_it_lasted(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        clock = {"lost": 0.0}
        monkeypatch.setattr(lt, "_timeline_clock", lambda: time.monotonic() + clock["lost"])
        b.stream.add(2)
        assert b.start("live_gap", Gate())
        assert _wait(lambda: len(_result("live_gap")) == 1)
        clock["lost"] = 100   # about 10 s of audio heard in 100 s: 90 s were lost to the break
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(b.captures) == 2)
        b.stream.add(2)
        assert _wait(lambda: len(_result("live_gap")) == 3)
        starts = [round(c["start"], 1) for c in _result("live_gap")]
        # Chunk 1 is the broken capture's partial last chunk; chunk 2 follows the gap.
        assert starts[0] == 0.1 and starts[1] == 10.1
        assert starts[2] == pytest.approx(100.1, abs=0.5)

    def test_a_permanent_failure_ends_at_once(self, breaks, monkeypatch):
        from live import live_fetch
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_perm", Gate())
        assert _wait(lambda: len(_result("live_perm")) == 1)
        b.start.proc.error = live_fetch.UNSUPPORTED
        assert _ended("live_perm")
        assert background_jobs.get_status("live_perm")["status"] == "error"
        assert len(b.captures) == 1

    def test_a_stream_that_is_no_longer_live_finishes_with_its_captions(self, breaks, monkeypatch):
        from live.live_resolve import StreamEnded
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.resolve_outcomes[:] = ["http://stream", StreamEnded("The stream is no longer live.")]
        b.stream.add(2)
        assert b.start("live_over", Gate())
        assert _wait(lambda: len(_result("live_over")) == 1)
        b.start.proc.code = 1
        assert _ended("live_over")
        assert background_jobs.get_status("live_over")["status"] == "done"
        assert [c["translation"] for c in _result("live_over")] == ["done", "done"]
        assert "Capture stopped: the stream is no longer live." in b.start.notes
        assert len(b.captures) == 1

    def test_gives_up_after_the_reconnect_window(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        monkeypatch.setattr(lt, "RECONNECT_DELAYS", (0.01, 0.05))
        monkeypatch.setattr(lt, "RECONNECT_GIVE_UP_SECONDS", 0.3)
        b.resolve_outcomes[:] = ["http://stream"] + [lt.LiveCaptureError("offline")] * 100
        b.stream.add(2)
        assert b.start("live_gone", Gate())
        assert _wait(lambda: len(_result("live_gone")) == 1)
        b.start.proc.error = "The stream could not be reached."
        assert _ended("live_gone")
        assert background_jobs.get_status("live_gone")["status"] == "done"
        assert len(b.resolves) > 2 and len(b.captures) == 1
        assert any("could not be reconnected" in n for n in b.start.notes)
        assert [c["translation"] for c in _result("live_gone")] == ["done", "done"]

    def test_stop_during_the_reconnect_wait_finishes_promptly(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        monkeypatch.setattr(lt, "RECONNECT_DELAYS", (60,))
        b.stream.add(2)
        assert b.start("live_wait", Gate())
        assert _wait(lambda: len(_result("live_wait")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: "Reconnecting in 60 s" in background_jobs.get_status("live_wait")["message"])
        began = time.monotonic()
        assert live_pipeline.request_finish("live_wait")
        assert _ended("live_wait", PROMPT)
        assert time.monotonic() - began < PROMPT
        assert background_jobs.get_status("live_wait")["status"] == "done"
        assert _wait(lambda: b.start.stats[-1]["reconnect_attempt"] == 0)

    def test_a_recording_where_the_broadcast_was_ends_the_session(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_rec", Gate())
        assert _wait(lambda: len(_result("live_rec")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(b.captures) == 2)
        # The pump found a finished playlist; ffmpeg exits non-zero on the empty input.
        b.start.proc.ended_live = True
        b.start.proc.code = 183
        assert _ended("live_rec")
        assert background_jobs.get_status("live_rec")["status"] == "done"
        assert "Capture stopped: the stream is no longer live." in b.start.notes
        assert len(b.captures) == 2 and b.start.stats[-1]["reconnect_attempt"] == 0

    def test_stop_before_the_first_new_chunk_clears_the_reconnect_status(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_early", Gate())
        assert _wait(lambda: len(_result("live_early")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: "Stream found again" in background_jobs.get_status("live_early")["message"])
        assert live_pipeline.request_finish("live_early")
        assert _ended("live_early")
        assert b.start.stats[-1]["reconnect_attempt"] == 0

    def test_a_refused_address_on_reconnect_ends_with_an_error(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)

        def check(url):
            if url != "http://stream":
                raise ValueError("not public")
        b.resolve_outcomes[:] = ["http://stream", "http://10.0.0.1/x"]
        b.stream.add(2)
        assert b.start("live_refused", Gate(), stream_url_check=check)
        assert _wait(lambda: len(_result("live_refused")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _ended("live_refused")
        assert background_jobs.get_status("live_refused")["status"] == "error"
        assert len(b.captures) == 1

    def test_a_tiny_last_chunk_before_the_break_does_not_push_later_lines_on(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(1)
        b.stream.add(1, seconds=0.2)   # what ffmpeg wrote of chunk 1 before the break
        assert b.start("live_tiny", Gate())
        assert _wait(lambda: len(_result("live_tiny")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(b.captures) == 2)
        b.stream.add(2)
        assert _wait(lambda: len(_result("live_tiny")) == 2)
        # Chunk 2 follows the 10.2 s actually heard, not two full 10 s slots.
        assert _result("live_tiny")[1]["start"] == pytest.approx(10.3, abs=0.6)

    def test_a_chunk_ffmpeg_was_killed_writing_counts_only_the_audio_it_holds(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(1)
        # Its header still claims 4 GiB of samples (37 h at 16 kHz mono).
        _killed_wav(os.path.join(b.stream.out_dir, "chunk_00001.wav"), 6)
        b.stream.count = 2
        assert b.start("live_killed", Gate())
        assert _wait(lambda: len(_result("live_killed")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(b.captures) == 2)
        b.stream.add(2)
        assert _wait(lambda: len(_result("live_killed")) == 3)
        starts = [round(c["start"], 1) for c in _result("live_killed")]
        assert starts[:2] == [0.1, 10.1]
        # Chunk 2 follows the 16 s really heard.
        assert starts[2] == pytest.approx(16.1, abs=0.6)
        assert not any("to catch up" in n for n in b.start.notes)

    def test_several_breaks_share_one_reconnected_note(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_twice", Gate())
        assert _wait(lambda: len(_result("live_twice")) == 1)
        for n in (1, 2):
            b.start.proc.error = "The stream stopped sending audio."
            assert _wait(lambda: len(b.captures) == n + 1)
            b.stream.add(2)
            assert _wait(lambda: sum(t.startswith("Reconnected") for t in b.start.notes) == n)
        reconnected = [t for t in b.start.notes if t.startswith("Reconnected")]
        assert reconnected[0].startswith("Reconnected after")
        assert reconnected[1].startswith("Reconnected 2 times (last after")
        keys = {k for t, k in zip(b.start.notes, b.start.keys)
                if t.startswith(("Reconnected", "Stream broke off"))}
        assert keys == {lt.RECONNECT_NOTE_KEY}

    def test_a_failed_address_lookup_on_reconnect_is_retried(self, breaks, monkeypatch):
        from lib.errors import DependencyUnavailableError
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        checks = []

        def check(url):
            checks.append(url)
            if url == "http://stream2" and checks.count(url) == 1:
                raise DependencyUnavailableError("The address could not be resolved.")
        b.resolve_outcomes[:] = ["http://stream", "http://stream2", "http://stream2"]
        b.stream.add(2)
        assert b.start("live_dns", Gate(), stream_url_check=check)
        assert _wait(lambda: len(_result("live_dns")) == 1)
        b.start.proc.code = 1   # ffmpeg exits with an error once the stream has worked
        assert _wait(lambda: len(b.captures) == 2)
        assert checks == ["http://stream", "http://stream2", "http://stream2"]
        assert background_jobs.get_status("live_dns")["status"] == "running"
        assert "Stream broke off: ffmpeg stopped reading the stream. Reconnecting; the captions " \
               "so far are kept." in b.start.notes

    def test_stop_during_the_reconnect_lookup_ends_at_once_without_a_new_capture(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        looking, release = threading.Event(), threading.Event()
        b.stream.add(2)
        assert b.start("live_lookup", Gate())
        assert _wait(lambda: len(_result("live_lookup")) == 1)

        def slow_resolve(url, **kw):
            looking.set()
            release.wait(30)
            return "http://stream2"
        monkeypatch.setattr(lt, "resolve_stream_url", slow_resolve)
        b.start.proc.error = "The stream stopped sending audio."
        assert looking.wait(8)
        began = time.monotonic()
        assert live_pipeline.request_finish("live_lookup")
        assert _ended("live_lookup", PROMPT)
        assert time.monotonic() - began < PROMPT
        release.set()
        assert background_jobs.get_status("live_lookup")["status"] == "done"
        assert len(b.captures) == 1
        assert _wait(lambda: b.start.stats[-1]["reconnect_attempt"] == 0)

    def test_the_lookup_returning_as_stop_is_pressed_starts_no_capture(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_late", Gate())
        assert _wait(lambda: len(_result("live_late")) == 1)

        def resolve_then_stop(url, **kw):
            live_pipeline.request_finish("live_late")
            return "http://stream2"
        monkeypatch.setattr(lt, "resolve_stream_url", resolve_then_stop)
        # A poll longer than the fake lookup, so the lookup ends before Stop is noticed.
        monkeypatch.setattr(lt, "_run_abortable", lambda fn, should_stop, poll=0.25: fn())
        b.start.proc.error = "The stream stopped sending audio."
        assert _ended("live_late")
        assert background_jobs.get_status("live_late")["status"] == "done"
        assert len(b.captures) == 1

    def test_a_lookup_that_outlasts_the_reconnect_window_gives_up_at_its_end(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        monkeypatch.setattr(lt, "RECONNECT_GIVE_UP_SECONDS", 0.5)
        release = threading.Event()
        b.stream.add(2)
        assert b.start("live_slowdns", Gate())
        assert _wait(lambda: len(_result("live_slowdns")) == 1)
        monkeypatch.setattr(lt, "resolve_stream_url", lambda url, **kw: release.wait(30) and "http://stream2")
        b.start.proc.error = "The stream stopped sending audio."
        began = time.monotonic()
        assert _ended("live_slowdns", PROMPT)
        assert time.monotonic() - began < PROMPT
        release.set()
        assert background_jobs.get_status("live_slowdns")["status"] == "done"
        assert any("could not be reconnected" in n for n in b.start.notes)
        assert len(b.captures) == 1

    def test_stop_during_the_reconnect_address_check_ends_at_once(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        checking, release = threading.Event(), threading.Event()

        def check(url):
            if url == "http://stream2":
                checking.set()
                release.wait(30)
        b.resolve_outcomes[:] = ["http://stream", "http://stream2"]
        b.stream.add(2)
        assert b.start("live_slowcheck", Gate(), stream_url_check=check)
        assert _wait(lambda: len(_result("live_slowcheck")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert checking.wait(8)
        began = time.monotonic()
        assert live_pipeline.request_finish("live_slowcheck")
        assert _ended("live_slowcheck", PROMPT)
        assert time.monotonic() - began < PROMPT
        release.set()
        assert background_jobs.get_status("live_slowcheck")["status"] == "done"
        assert len(b.captures) == 1

    def test_a_finished_run_drops_its_generation(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_gen", Gate())
        assert _wait(lambda: len(_result("live_gen")) == 1)
        assert "live_gen" in lt._generations
        assert live_pipeline.request_finish("live_gen")
        assert _ended("live_gen")
        assert _wait(lambda: "live_gen" not in lt._generations)

    # The delayed player's recorders fetch the same expiring URLs as the capture, so a
    # break stops them; after the reconnect they start again on the new URL, or the
    # session says the player is off so the page shows the embed.

    @pytest.fixture
    def players(self, monkeypatch):
        from live import live_player

        class FakePlayer:
            def __init__(self, url):
                self.url, self.failed, self.stopped = url, False, False

            def failure(self):
                return "broke" if self.failed else None

            def stop(self, kill=False):
                self.stopped = True

        started, outcomes, cleared = [], [], []

        def start_if_possible(height, url, audio_url, out_dir, note, *a, **k):
            if outcomes and outcomes.pop(0) is None:
                note(live_player.UNAVAILABLE_NOTE, "player")
                return None
            player = FakePlayer(audio_url)
            started.append(player)
            return player
        monkeypatch.setattr(live_player, "start_if_possible", start_if_possible)
        monkeypatch.setattr(live_player, "clear", lambda out_dir: cleared.append(out_dir))
        return started, outcomes, cleared

    def _run(self, breaks, monkeypatch, job_id, running):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.resolve_outcomes[:] = ["http://stream"]
        b.stream.add(2)
        assert b.start(job_id, Gate(), delayed_player=480, report_player=running.append)
        assert _wait(lambda: len(_result(job_id)) == 1)
        return b

    def test_the_player_starts_again_on_the_new_url_after_a_reconnect(self, breaks, players, monkeypatch):
        from live import live_player
        started, _, cleared = players
        running = []
        b = self._run(breaks, monkeypatch, "live_player_back", running)
        assert running == [True] and started[0].url == "http://stream"
        started[0].failed = True
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(started) == 2)
        assert started[0].stopped and started[1].url == "http://stream2"
        assert _wait(lambda: running == [True, False, True])
        assert cleared   # the stale copy is gone before the new one records
        assert live_player.RESTARTED_NOTE in b.start.notes

    def test_a_player_that_cannot_start_again_is_reported_off(self, breaks, players, monkeypatch):
        started, outcomes, _ = players
        running = []
        b = self._run(breaks, monkeypatch, "live_player_gone", running)
        outcomes[:] = [None]
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(b.captures) == 2)
        assert _wait(lambda: running[-1] is False)
        assert len(started) == 1 and started[0].stopped

    # The picture lookup (yt-dlp, up to 13 s in the saved logs) runs beside the caption loop: the
    # captions never wait for it, and nothing it starts outlives the session.

    @pytest.fixture
    def slow_lookup(self, monkeypatch):
        from live import live_player

        class FakePlayer:
            stopped = False

            def failure(self):
                return None

            def stop(self, kill=False):
                self.stopped = True

        state = types.SimpleNamespace(release=threading.Event(), started=[], running=0, most=0,
                                      fail=False, lock=threading.Lock())

        def start_if_possible(height, url, audio_url, out_dir, note, should_stop, *a, **k):
            with state.lock:
                state.running += 1
                state.most = max(state.most, state.running)
            try:
                while not state.release.is_set():
                    if should_stop():
                        raise background_jobs.JobCancelled("live player lookup")
                    time.sleep(0.005)
                if state.fail:
                    note(live_player.UNAVAILABLE_NOTE, "player")
                    return None
                player = FakePlayer()
                state.started.append(player)
                return player
            finally:
                with state.lock:
                    state.running -= 1
        monkeypatch.setattr(live_player, "start_if_possible", start_if_possible)
        monkeypatch.setattr(live_player, "clear", lambda out_dir: None)
        return state

    def test_captions_do_not_wait_for_the_player_lookup(self, breaks, slow_lookup, monkeypatch):
        running = []
        b = self._run(breaks, monkeypatch, "live_player_late", running)
        assert [c["text"] for c in _result("live_player_late")] == ["c0l0"] and running == []
        slow_lookup.release.set()
        assert _wait(lambda: running == [True])
        assert len(slow_lookup.started) == 1 and not slow_lookup.started[0].stopped
        assert live_pipeline.request_finish("live_player_late")
        assert _ended("live_player_late")
        assert slow_lookup.started[0].stopped

    def test_a_lookup_that_fails_leaves_the_captions_running_and_reports_the_player_off(
            self, breaks, slow_lookup, monkeypatch):
        from live import live_player
        slow_lookup.fail = True
        running = []
        b = self._run(breaks, monkeypatch, "live_player_fail", running)
        slow_lookup.release.set()
        assert _wait(lambda: running == [False])
        assert live_player.UNAVAILABLE_NOTE in b.start.notes
        b.stream.add(2)
        assert _wait(lambda: len(_result("live_player_fail")) >= 2)

    def test_a_stop_while_the_lookup_runs_ends_it_and_starts_no_recorder(
            self, breaks, slow_lookup, monkeypatch):
        running = []
        self._run(breaks, monkeypatch, "live_player_stop", running)
        background_jobs.request_cancel("live_player_stop")
        assert _ended("live_player_stop", PROMPT)
        assert _wait(lambda: slow_lookup.running == 0)
        slow_lookup.release.set()
        assert slow_lookup.started == [] and running == []

    def test_a_recorder_that_finishes_starting_after_the_stop_is_stopped_with_the_session(
            self, breaks, slow_lookup, monkeypatch):
        running = []
        self._run(breaks, monkeypatch, "live_player_after", running)
        slow_lookup.release.set()
        assert live_pipeline.request_finish("live_player_after")
        assert _ended("live_player_after", PROMPT)
        assert all(p.stopped for p in slow_lookup.started)

    def test_a_break_during_the_first_lookup_never_runs_two_lookups_at_once(
            self, breaks, slow_lookup, monkeypatch):
        running = []
        b = self._run(breaks, monkeypatch, "live_player_twice", running)
        b.start.proc.error = "The stream stopped sending audio."
        time.sleep(0.2)
        slow_lookup.release.set()
        assert _wait(lambda: len(b.captures) == 2)
        assert _wait(lambda: len(slow_lookup.started) == 2)
        assert slow_lookup.most == 1
        assert slow_lookup.started[0].stopped and not slow_lookup.started[1].stopped

    # The app log is what a user's report of a long session is read from.

    def test_a_reconnect_resolves_again_and_logs_it_without_any_url(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.resolve_outcomes[:] = ["http://stream/first?sig=SECRET1", "http://stream2/next?sig=SECRET2"]
        b.stream.add(2)
        assert b.start("live_log", Gate())
        assert _wait(lambda: len(_result("live_log")) == 1)
        b.start.proc.error = "The stream stopped sending audio."
        assert _wait(lambda: len(b.captures) == 2)
        # The new capture fetches the newly resolved address, not the expired one.
        assert len(b.resolves) == 2 and b.captures[1][0] == "http://stream2/next?sig=SECRET2"
        b.stream.add(2)
        assert _wait(lambda: len(_result("live_log")) == 3)
        assert live_pipeline.request_finish("live_log")
        assert _ended("live_log")
        log = _app_log()
        assert "Live: stream broke off (The stream stopped sending audio.)" in log
        assert "Live: re-resolved stream address after 0 min" in log
        assert "Live: after reconnect: chunk 2" in log
        assert "Live: resources (reconnect): RSS" in log
        assert "Live: session ended: Stop" in log
        assert "://" not in log and "SECRET" not in log and "stream2" not in log

    def test_the_end_reason_names_the_time_limit(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(1)
        assert b.start("live_limit", Gate(), max_seconds=0.3)
        assert _ended("live_limit")
        assert "Live: session ended: max-minutes" in _app_log()

    def test_the_end_reason_names_a_real_stream_end(self, breaks, monkeypatch):
        b = breaks
        _whisper_by_chunk(monkeypatch, cues_per_chunk=1)
        b.stream.add(2)
        assert b.start("live_over_log", Gate())
        assert _wait(lambda: len(_result("live_over_log")) == 1)
        b.start.proc.code = 0
        assert _ended("live_over_log")
        assert "Live: session ended: the stream ended" in _app_log()


def _app_log():
    import db
    path = os.path.join(db.LIBRARY_DIR, "logs", "app.log")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class TestSessionLog:
    """Notes for the long-session risks, on a fake clock."""

    class Clock:
        def __init__(self):
            self.now = 1000.0

        def __call__(self):
            return self.now

    def _log(self, spend=None):
        notes, clock = [], self.Clock()
        stats = live_pipeline.LagStats(None)
        log = live_pipeline.SessionLog(lambda text, key=None: notes.append(text), stats,
                                       spend=spend, clock=clock)
        return log, stats, notes, clock

    def test_more_than_three_reconnects_in_ten_minutes_shows_the_stalling_note(self):
        log, _, notes, clock = self._log()
        for n in range(1, 4):
            log.broke("The stream stopped sending audio.", n, n, 10.0 * n, 0)
            clock.now += 60
        assert live_pipeline.STALLING_NOTE not in notes
        log.broke("The stream stopped sending audio.", 4, 4, 40.0, 0)
        assert notes.count(live_pipeline.STALLING_NOTE) == 1

    def test_a_twitch_ad_shows_one_note_and_its_seconds_in_the_stats_line(self):
        log, _, notes, _ = self._log()
        log.ads(False, {})
        assert live_pipeline.AD_NOTE not in notes
        log.ads(True, {"stitched-ad-1-0": 30.2})
        log.ads(True, {"stitched-ad-1-0": 30.2, "stitched-ad-2-0": 15.0})
        log.ads(False, {"stitched-ad-1-0": 30.2})
        assert notes.count(live_pipeline.AD_NOTE) == 1
        assert "ads 45 s" in self._stats_line(log)

    def test_the_ad_note_is_taken_down_when_the_ad_ends(self):
        log, _, notes, _ = self._log()
        log.ads(True, {"stitched-ad-1-0": 30.2})
        assert notes == [live_pipeline.AD_NOTE]
        log.ads(False, {"stitched-ad-1-0": 30.2})
        assert notes == [live_pipeline.AD_NOTE, None]   # None: the keyed note is removed
        log.ads(False, {"stitched-ad-1-0": 30.2})
        log.ads(True, {"stitched-ad-1-0": 30.2, "stitched-ad-2-0": 15.0})
        log.ads(False, {"stitched-ad-1-0": 30.2, "stitched-ad-2-0": 15.0})
        assert notes == [live_pipeline.AD_NOTE, None]

    def test_a_session_without_ads_has_no_ad_figure_in_the_stats_line(self):
        log, _, notes, _ = self._log()
        log.ads(False, {})
        assert "ads" not in self._stats_line(log).split("errors:")[1]
        assert live_pipeline.AD_NOTE not in notes

    @staticmethod
    def _stats_line(log):
        lines = []
        log._log = lambda text, level="info": lines.append(text)
        log.session_stats("end")
        return lines[0]

    def test_reconnects_spread_over_more_than_ten_minutes_show_no_note(self):
        log, _, notes, clock = self._log()
        for n in range(1, 6):
            log.broke("The stream stopped sending audio.", n, n, 10.0 * n, 0)
            clock.now += 301
        assert live_pipeline.STALLING_NOTE not in notes

    def test_lag_past_thirty_seconds_shows_the_falling_behind_note(self):
        log, stats, notes, _ = self._log()
        stats.chunk_done(10.0, 15.0)
        log.tick()
        assert live_pipeline.LAG_NOTE not in notes
        stats.chunk_done(10.0, 25.0)
        log.tick()
        log.tick()
        assert notes.count(live_pipeline.LAG_NOTE) == 1

    def test_spend_shows_a_note_once_it_reaches_eighty_percent(self):
        spent = {"usd": 1.0}
        log, _, notes, _ = self._log(spend=lambda: (spent["usd"], 2.0))
        log.tick()
        assert not any("spend limit" in n for n in notes)
        spent["usd"] = 1.6
        log.tick()
        log.tick()
        assert [n for n in notes if "spend limit" in n] == [
            "This session has used 80% of its spend limit ($1.60 of $2.00)."]


def test_start_timeline_logs_each_milestone_once_with_seconds_since_start(monkeypatch):
    lines = []
    monkeypatch.setattr(live_whisper, "_log", lambda level, text: lines.append(text))
    ticks = iter([0.0, 2.5, 9.0])
    timeline = live_pipeline.StartTimeline(clock=lambda: next(ticks))
    timeline.mark("Whisper ready")
    timeline.mark("Whisper ready")
    timeline.mark("first English")
    assert lines == ["Live: start +2.5 s: Whisper ready", "Live: start +9.0 s: first English"]
    assert timeline.has("first English") and not timeline.has("first chunk closed")


def test_session_stats_line_ends_with_the_language_whisper_size_and_engine_when_given(monkeypatch):
    lines = []
    monkeypatch.setattr(live_whisper, "_log", lambda level, text: lines.append(text))
    log = live_pipeline.SessionLog(lambda *a, **k: None, live_pipeline.LagStats(None),
                                   setup="language ja, whisper small, engine some-model")
    log.session_stats("end")
    assert lines[0].endswith("errors: none; language ja, whisper small, engine some-model")


def test_session_stats_line_has_counts_and_error_kinds_only(monkeypatch):
    lines = []
    monkeypatch.setattr(live_whisper, "_log", lambda level, text: lines.append(text))
    stats = live_pipeline.LagStats(None)
    for total in (4.0, 6.0, 5.0):
        stats.chunk_done(10.0, total)
    stats.failed(RuntimeError("429 Too Many Requests for /home/alex/clip.mkv"))
    log = live_pipeline.SessionLog(lambda *a, **k: None, stats)
    log.session_stats("end")
    assert lines == ["Live: stats (end): 3 chunks, median 5.0 s each, worst lag 16.0 s, "
                     "0 translations skipped, errors: 429 1"]
