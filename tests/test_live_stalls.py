"""
tests/test_live_stalls.py -- a Live job keeps captioning when a step stalls: Whisper
that never returns for one chunk, a translator that is slow or failing, a backlog
of chunks, a chunk far longer than it should be, and Stop during any of them.

Whisper, the stream and ffmpeg are fakes; chunk files are real WAVs so the audio
window logic runs for real.
"""
import os
import sys
import threading
import time
import wave

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import background_jobs
from jobs import gpu_queue, job_launch, job_runner, job_table
import whisper_transcribe
import whisper_models
from live import live_audio
from live import live_translate as lt
from live import live_whisper
from jobs import gpu_slots
from services import live_service

RATE = 8000
PROMPT = 3.0


def _wait(cond, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _wav(path, seconds):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"\x00\x00" * int(RATE * seconds))


def _seconds(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


class FakeProc:
    error = None

    def poll(self):
        return None


class Stream:
    """A fake capture: chunk_NNNNN.wav files appear one per `add`, and
    list_completed_chunks is the real one (a chunk is done once its successor exists)."""

    def __init__(self, out_dir):
        self.out_dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.count = 0

    def add(self, n=1, seconds=10):
        for _ in range(n):
            _wav(os.path.join(self.out_dir, f"chunk_{self.count:05d}.wav"), seconds)
            self.count += 1


class FakeClock:
    """Whisper's time limit, moved by the test instead of by waiting."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class TickingClock:
    """Moves a fixed step on every read, for a runner called directly."""

    def __init__(self, step=1.0):
        self.now, self.step = 0.0, step

    def __call__(self):
        self.now += self.step
        return self.now


@pytest.fixture
def job(isolated_db, monkeypatch, tmp_path):
    # The fake stream hands over whole-slot chunks, as a capture without the first-chunk lead-in does.
    monkeypatch.setattr(live_audio, "first_chunk_lead_in", lambda *a: 0.0)
    background_jobs.clear_all_jobs()
    monkeypatch.setattr(lt, "resolve_stream_url", lambda url, **kw: "http://stream")
    monkeypatch.setattr(lt, "start_segment_capture", lambda *a, **k: FakeProc())
    monkeypatch.setattr(lt, "stop_capture", lambda *a, **k: None)
    monkeypatch.setattr(live_whisper, "POLL_SECONDS", 0.005)
    monkeypatch.setattr(live_whisper, "ABANDON_GRACE_SECONDS", 0.05)
    # Dropping the cached model must never be how a stuck call is handled.
    released = []
    monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: released.append(1))
    notes = []
    session = {"dir": None, "engine": "x"}
    out_dir = str(tmp_path / "chunks")
    clock = FakeClock()

    def record(text, key=None):
        live_service._sessions["live_notes"] = session
        live_service.add_note("live_notes", text, key=key)
        notes[:] = session.get("notes", [])

    def start(job_id, engine, **kw):
        kw.setdefault("overlap_seconds", 0)
        return job_launch.start_job(
            job_id, lt.run_live_job, job_id, "http://example.com/live", out_dir, 10, "zh",
            "small", engine, poll_interval=0.02, report_note=record,
            whisper_clock=clock, **kw)

    start.clock = clock
    start.released = released
    yield Stream(out_dir), start, notes
    for jid in list(job_table._jobs):
        background_jobs.request_cancel(jid)
    # Wiping the records first would hide the cancel from a job still looping.
    _wait(lambda: not background_jobs.list_running_jobs(), 3)
    background_jobs.clear_all_jobs()
    live_service._sessions.pop("live_notes", None)


class Engine:
    def __init__(self, delay=0.0, fail=False):
        self.delay, self.fail = delay, fail

    def translate_batch(self, lines, context):
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("api down")
        return [f"en:{t}" for t in lines]


def _texts(job_id):
    return [c["text"] for c in background_jobs.get_status(job_id).get("result") or []]


def _live_whisper_threads():
    # The owner thread stays between calls, so "a thread" means a call still running on it.
    return 0 if live_whisper.thread_label() is None else 1


def _fake_model_cache(monkeypatch):
    """core's model cache with a load counter: a load only happens on a miss."""
    cache, loads = {}, []

    def load(size, use_gpu=False, **kw):
        if size not in cache:
            loads.append(size)
            cache[size] = object()
        return cache[size]
    monkeypatch.setattr(whisper_models, "load_whisper_model", load)
    return load, loads


class TestWhisperThatNeverReturns:
    def test_a_hung_chunk_is_skipped_and_the_next_one_is_captioned(self, job, monkeypatch):
        stream, start, notes = job
        calls = []
        release = threading.Event()

        def whisper(path, **kw):
            calls.append(path)
            if len(calls) == 2:
                release.wait(20)   # the second chunk: no segment is ever produced
                return []
            return [{"start": 0.5, "end": 1.0, "text": f"t{len(calls)}"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(2)
        assert start("live_hang", Engine())
        assert _wait(lambda: _texts("live_hang") == ["t1"])
        stream.add(1)   # chunk 1 is complete now: this is the call that hangs
        assert _wait(lambda: len(calls) == 2)
        start.clock.advance(1000)
        assert _wait(lambda: "Skipped chunk 1 (Whisper did not finish in 60 s)." in notes), notes
        stream.add(1)   # the hung call is still alive: this chunk must not start a second one
        assert _wait(lambda: any("Whisper is still busy with chunk 1" in n for n in notes)), notes
        assert len(calls) == 2
        release.set()
        assert _wait(lambda: _live_whisper_threads() == 0)
        stream.add(1)
        assert _wait(lambda: _texts("live_hang") == ["t1", "t3"])
        assert background_jobs.get_status("live_hang")["status"] == "running"
        assert start.released == []

    def test_a_stuck_call_followed_by_more_chunks_has_one_thread_and_one_model_load(
            self, job, monkeypatch):
        stream, start, notes = job
        _, loads = _fake_model_cache(monkeypatch)
        release = threading.Event()
        live_counts, calls = [], []

        def whisper(path, **kw):
            whisper_models.load_whisper_model("small")
            calls.append(path)
            live_counts.append(_live_whisper_threads())
            if len(calls) == 1:
                release.wait(20)   # a CUDA call that does not come back
                return []
            return [{"start": 0.5, "end": 1.0, "text": f"t{len(calls)}"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        monkeypatch.setattr(live_whisper, "warm_up",
                            lambda size, gpu, cb=None: whisper_models.load_whisper_model(size))
        stream.add(2)
        assert start("live_one", Engine())
        assert _wait(lambda: len(calls) == 1)
        start.clock.advance(1000)
        assert _wait(lambda: any(n.startswith("Skipped chunk 1 (Whisper did not finish") or
                                 n.startswith("Skipped chunk 0 (Whisper did not finish")
                                 for n in notes)), notes
        stream.add(2)   # two more chunks while the first call is still stuck
        assert _wait(lambda: any("still busy with chunk" in n for n in notes)), notes
        assert len(calls) == 1 and _live_whisper_threads() == 1 and loads == ["small"]
        release.set()
        assert _wait(lambda: _live_whisper_threads() == 0)
        stream.add(1)
        assert _wait(lambda: len(calls) >= 2)
        assert max(live_counts) == 1 and loads == ["small"]
        assert start.released == []

    def test_whisper_starts_the_next_chunk_while_a_translation_is_held_then_it_fails(
            self, job, monkeypatch):
        stream, start, notes = job
        seen, next_whisper = [], threading.Event()
        translating, release = threading.Event(), threading.Event()

        def whisper(path, **kw):
            seen.append(os.path.basename(path))
            if len(seen) == 2:
                next_whisper.set()
            return [{"start": 0.5, "end": 1.0, "text": f"t{len(seen)}"}]

        class Held(Engine):
            def translate_batch(self, lines, context):
                translating.set()
                release.wait(20)
                return super().translate_batch(lines, context)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(3)
        assert start("live_badtr", Held(fail=True))
        assert translating.wait(PROMPT)
        assert next_whisper.wait(PROMPT) and not release.is_set()
        release.set()
        assert _wait(lambda: [c["translation"] for c in
                                 background_jobs.get_status("live_badtr")["result"] or []]
                     == ["failed", "failed"])


class TestStopIsPrompt:
    def test_stop_returns_within_a_poll_while_whisper_is_stuck(self, job, monkeypatch):
        stream, start, notes = job
        inside, release = threading.Event(), threading.Event()

        def whisper(path, **kw):
            inside.set()
            release.wait(20)
            return []
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(2)
        assert start("live_stop", Engine())
        assert inside.wait(PROMPT)
        started = time.monotonic()
        background_jobs.request_cancel("live_stop")
        assert _wait(lambda: background_jobs.get_status("live_stop")["status"] != "running", PROMPT)
        assert time.monotonic() - started < PROMPT
        # The final status names the call still running, and nothing was dropped.
        assert _wait(lambda: any("still finishing chunk 0" in n for n in notes))
        assert start.released == []
        release.set()


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    # These URLs stand for public sites; the suite has no DNS, and an
    # unresolvable name would drop the tiers and checks under test.
    monkeypatch.setattr("lib.url_guard.resolve_public", lambda url: "93.184.216.34")


@pytest.fixture(autouse=True)
def _no_leftover_whisper_worker():
    yield
    live_whisper._outstanding = None
    live_whisper._owner.abandon()


class TestWhisperRunner:
    def _runner(self, should_stop=lambda: False, clock=None):
        return live_whisper.WhisperRunner(should_stop, lambda t, key=None: None, clock=clock or FakeClock(),
                                          poll=0.005, grace=0.05)

    def test_two_runners_take_turns_instead_of_hitting_the_busy_guard(self):
        first_in, release, order = threading.Event(), threading.Event(), []

        def slow(cb):
            order.append("a")
            first_in.set()
            release.wait(5)
            return 1
        a, b = self._runner(), self._runner()
        result = {}
        t = threading.Thread(target=lambda: result.update(a=a.run(slow, 5, "a")))
        t.start()
        assert first_in.wait(5)
        u = threading.Thread(target=lambda: result.update(b=b.run(lambda cb: order.append("b") or 2, 5, "b")))
        u.start()
        time.sleep(0.05)
        assert order == ["a"]      # b waits for its turn
        release.set()
        t.join(5)
        u.join(5)
        assert result == {"a": 1, "b": 2} and order == ["a", "b"]

    def test_a_runner_waiting_for_its_turn_still_stops(self):
        hold, stopped, inside = threading.Event(), threading.Event(), threading.Event()
        a = self._runner()
        t = threading.Thread(target=lambda: a.run(lambda cb: inside.set() or hold.wait(5), 5, "a"))
        t.start()
        assert inside.wait(5)
        b = self._runner(should_stop=stopped.is_set)
        stopped.set()
        with pytest.raises(background_jobs.JobCancelled):
            b.run(lambda cb: 0, 5, "b")
        hold.set()
        t.join(5)

    def test_a_runner_that_waits_past_its_limit_times_out(self):
        hold, inside, clock = threading.Event(), threading.Event(), FakeClock()
        a = self._runner(clock=clock)
        t = threading.Thread(target=lambda: a.run(lambda cb: inside.set() or hold.wait(5), 1000, "a"))
        t.start()
        assert inside.wait(5)
        b = self._runner(clock=clock)
        timer = threading.Timer(0.05, lambda: clock.advance(100))
        timer.start()
        with pytest.raises(live_whisper.ChunkTimeout):
            b.run(lambda cb: 0, 60, "b")
        hold.set()
        t.join(5)

    def test_a_runner_only_names_its_own_call_as_still_running(self):
        hold, inside = threading.Event(), threading.Event()
        a, b = self._runner(), self._runner()
        t = threading.Thread(target=lambda: a.run(lambda cb: inside.set() or hold.wait(5), 5, "a-call"))
        t.start()
        assert inside.wait(5)
        assert _wait(lambda: a.busy_with() == "a-call")
        assert b.busy_with() is None
        hold.set()
        t.join(5)

    def test_a_stuck_call_in_one_session_makes_the_other_skip_as_busy(self):
        release, inside = threading.Event(), threading.Event()
        a = self._runner()
        stopped = threading.Event()
        a_stop = self._runner(should_stop=stopped.is_set)

        def stuck(cb):
            inside.set()
            release.wait(5)
        t = threading.Thread(target=lambda: pytest.raises(background_jobs.JobCancelled, a_stop.run, stuck, 5, "a"))
        t.start()
        assert inside.wait(5)
        stopped.set()
        t.join(5)
        with pytest.raises(live_whisper.WhisperBusy):
            a.run(lambda cb: 0, 5, "b")
        release.set()

    def test_returns_the_value_and_passes_errors_on(self):
        assert self._runner().run(lambda cb: 7, 5, "chunk 0") == 7
        with pytest.raises(ValueError):
            self._runner().run(lambda cb: (_ for _ in ()).throw(ValueError("x")), 5, "chunk 0")

    def test_the_limit_counts_from_before_the_call_starts(self):
        """A call that moves the clock before run() has read it once must still
        time out: the limit is fixed when the call is handed over."""
        clock, moved = FakeClock(), threading.Event()
        reads = []
        real_now = clock.__call__

        def slow_first_read():
            if not reads:
                moved.wait(0.3)   # gives the worker the chance to run first
            reads.append(1)
            return real_now()
        release = threading.Event()

        def call(progress_cb):
            clock.advance(1000)
            moved.set()
            release.wait(5)
            return "late"
        runner = self._runner(clock=slow_first_read)
        try:
            with pytest.raises(live_whisper.ChunkTimeout):
                runner.run(call, 60, "chunk 0")
        finally:
            release.set()
            assert _wait(lambda: runner.busy_with() is None)

    def test_the_worker_ends_at_its_next_segment_once_abandoned(self):
        reached = []

        def decode(progress_cb):
            for i in range(100):
                time.sleep(0.05)
                reached.append(i)
                progress_cb(i / 100)   # per segment, as whisper_transcribe does
            return "finished"
        runner = self._runner(clock=TickingClock())
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(decode, 3, "chunk 0")
        n = len(reached)
        assert _wait(lambda: runner.busy_with() is None)
        assert len(reached) <= n + 2 and len(reached) < 20

    def test_stop_raises_job_cancelled(self):
        flag = threading.Event()
        release = threading.Event()
        threading.Timer(0.05, flag.set).start()
        runner = self._runner(should_stop=flag.is_set)
        with pytest.raises(background_jobs.JobCancelled):
            runner.run(lambda cb: release.wait(20), 10, "chunk 0")
        release.set()

    def test_no_second_call_starts_while_an_abandoned_one_is_alive(self):
        release = threading.Event()
        runner = self._runner(clock=TickingClock())
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: release.wait(20), 3, "chunk 4")
        started = []
        with pytest.raises(live_whisper.WhisperBusy) as busy:
            runner.run(lambda cb: started.append(1), 3, "chunk 5")
        assert busy.value.label == "chunk 4" and started == []
        assert runner.close() == "chunk 4"
        release.set()
        assert _wait(lambda: runner.busy_with() is None)
        assert runner.run(lambda cb: "ok", 3, "chunk 6") == "ok"
        assert runner.close() is None

    def test_a_second_runner_is_refused_while_the_first_ones_abandoned_call_lives(self):
        release = threading.Event()
        with pytest.raises(live_whisper.ChunkTimeout):
            self._runner(clock=TickingClock()).run(lambda cb: release.wait(20), 3, "chunk 4")
        started = []
        other = self._runner()
        with pytest.raises(live_whisper.WhisperBusy):
            other.run(lambda cb: started.append(1), 3, "the model load")
        assert started == []
        release.set()
        assert _wait(lambda: other.busy_with() is None)

    def test_a_new_session_is_refused_while_the_old_sessions_whisper_call_lives(self):
        release = threading.Event()
        with pytest.raises(live_whisper.ChunkTimeout):
            self._runner(clock=TickingClock()).run(lambda cb: release.wait(20), 3, "chunk 4")
        with pytest.raises(live_service.ConflictError, match="still finishing"):
            live_service.start_session(url="https://example.com/live", engine="google")
        release.set()
        assert _wait(lambda: live_whisper.outstanding_label() is None)

    def test_an_abandoned_gpu_call_holds_a_gpu_lock_until_it_ends(self, isolated_db, monkeypatch):
        release = threading.Event()
        promoted = []
        monkeypatch.setattr(job_runner, "_promote_next_queued_gpu_job",
                            lambda: promoted.append(gpu_slots.status()[0]))
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None,
                                            clock=TickingClock(), poll=0.005, grace=0.05, gpu=True)
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: release.wait(20), 3, "chunk 4")
        assert gpu_slots.status()[0] == live_whisper.CLAIM_HOLDER
        # The Live job's own slot is released after this; a queued job still waits.
        assert not gpu_slots.take("ui:queued", max_holders=1)
        release.set()
        assert _wait(lambda: promoted)
        assert promoted == [None] and gpu_slots.status()[0] is None

    def test_a_call_that_ends_within_the_grace_leaves_no_claim(self, isolated_db):
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None,
                                            clock=TickingClock(), poll=0.005, grace=0.5, gpu=True)

        def decode(cb):
            time.sleep(0.1)
            cb(1.0)
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(decode, 3, "chunk 0")
        assert _wait(lambda: runner.busy_with() is None)
        assert gpu_slots.status()[0] is None

    def test_a_cpu_call_never_claims_the_gpu(self):
        release = threading.Event()
        with pytest.raises(live_whisper.ChunkTimeout):
            self._runner(clock=TickingClock()).run(lambda cb: release.wait(20), 3, "chunk 4")
        assert gpu_slots.status()[0] is None
        release.set()

    def test_per_segment_abort_reaches_the_real_decode_loop(self, monkeypatch, tmp_path):
        """whisper_transcribe.transcribe_for_timing calls progress_cb as each lazily yielded
        segment arrives, which is the only place a running decode can be stopped."""
        yielded = []

        class Seg:
            def __init__(self, i):
                self.start, self.end, self.text, self.words = i, i + 0.5, f"w{i}", None

        class Model:
            def transcribe(self, path, **kw):
                def gen():
                    for i in range(1000):
                        time.sleep(0.02)
                        yielded.append(i)
                        yield Seg(i)
                return gen(), type("I", (), {"duration": 1000})()
        monkeypatch.setattr(whisper_models, "load_whisper_model", lambda *a, **k: Model())
        wav = tmp_path / "a.wav"
        _wav(wav, 1)
        runner = self._runner(clock=TickingClock())
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: whisper_transcribe.transcribe_for_timing(str(wav), progress_cb=cb), 3, "chunk 0")
        n = len(yielded)
        assert _wait(lambda: runner.busy_with() is None)
        assert len(yielded) <= n + 2


class TestAbandonedWorkerBlocksAdminActions:
    def _abandon(self, release, gpu=True):
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None,
                                            clock=TickingClock(), poll=0.005, grace=0.05, gpu=gpu)
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: release.wait(20), 3, "chunk 4")

    def test_reset_and_model_delete_are_refused_while_it_lives(self, isolated_db):
        from services import diagnostics_admin_service as admin_svc
        from lib.errors import ServiceError
        release = threading.Event()
        self._abandon(release)
        try:
            assert not job_launch.acquire_exclusive("x")
            with pytest.raises(ServiceError):
                admin_svc.reset_library(confirm=True, confirm_text="RESET")
            with pytest.raises(ServiceError):
                admin_svc._exclusive_delete(lambda: True, "failed")
        finally:
            release.set()
        assert _wait(lambda: job_launch.acquire_exclusive("x"))
        job_launch.release_exclusive()

    def test_wait_for_job_threads_waits_for_it(self, isolated_db):
        release = threading.Event()
        self._abandon(release)
        assert not job_runner.wait_for_job_threads(0.05)
        release.set()
        assert job_runner.wait_for_job_threads(5.0)

    def test_a_failed_thread_start_leaves_nothing_outstanding(self, isolated_db, monkeypatch):
        def refuse(self):
            raise RuntimeError("can't start new thread")
        monkeypatch.setattr(threading.Thread, "start", refuse)
        live_whisper._owner.abandon()
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None)
        with pytest.raises(RuntimeError):
            runner.run(lambda cb: None, 3, "chunk 1")
        assert live_whisper.outstanding_label() is None
        assert live_whisper.wait_for_outstanding(0.05)

    def test_cpu_call_does_not_show_the_gpu_wait_message(self, isolated_db):
        release = threading.Event()
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None,
                                            clock=TickingClock(), poll=0.005, grace=0.05, gpu=False)
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: release.wait(20), 3, "chunk 4")
        try:
            assert not live_whisper.gpu_claim_held()
            with job_table._lock:
                job_table._jobs["q2"] = {"status": "queued"}
                gpu_queue._note_gpu_wait_reason_locked("q2")
                assert job_table._jobs["q2"]["gpu_wait_external"] != live_whisper.WAIT_MESSAGE
                del job_table._jobs["q2"]
        finally:
            release.set()

    def test_queued_job_wait_text_names_the_live_call(self, isolated_db):
        release = threading.Event()
        self._abandon(release)
        try:
            job_id = "q1"
            with job_table._lock:
                job_table._jobs[job_id] = {"status": "queued"}
                gpu_queue._note_gpu_wait_reason_locked(job_id)
                assert job_table._jobs[job_id]["gpu_wait_external"] == \
                    live_whisper.WAIT_MESSAGE
                del job_table._jobs[job_id]
        finally:
            release.set()


class TestCatchUp:
    def test_a_backlog_is_dropped_to_the_newest_chunks(self, job, monkeypatch):
        stream, start, notes = job
        seen = []
        gate = threading.Event()

        def whisper(path, **kw):
            seen.append(os.path.basename(path))
            gate.wait(5)
            return []
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(7)   # chunks 0-5 are complete: a six-chunk backlog
        assert start("live_catchup", Engine())
        assert _wait(lambda: seen)
        gate.set()
        assert _wait(lambda: any("to catch up" in n for n in notes))
        assert seen[0] == "chunk_00004.wav"   # the newest two of 0-5 are 4 and 5
        assert "Skipped 4 chunks (~40 s) to catch up." in notes
        # Skipped audio is deleted, not kept on disk.
        assert not [f for f in os.listdir(stream.out_dir) if f in ("chunk_00000.wav", "chunk_00001.wav")]

    def test_split_backlog(self):
        pending = [(i, f"p{i}") for i in range(5)]
        assert live_whisper.split_backlog(pending, 2) == (pending[:3], pending[3:])
        assert live_whisper.split_backlog(pending[:2], 2) == ([], pending[:2])


class TestAudioWindow:
    def test_a_chunk_never_reaches_whisper_longer_than_chunk_plus_overlap(self, job, monkeypatch):
        stream, start, notes = job
        lengths = []

        def whisper(path, **kw):
            lengths.append(_seconds(path))
            return [{"start": 0.0, "end": 1.0, "text": "x"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(1, seconds=95)   # a stream timestamp jump: one 95 s "chunk"
        stream.add(1, seconds=10)
        stream.add(1, seconds=10)
        assert start("live_window", Engine(), overlap_seconds=2)
        assert _wait(lambda: len(lengths) >= 2)
        assert max(lengths) <= 10 + 2 + 0.01
        assert any("skipped its first 85 s to catch up" in n for n in notes), notes

    def test_chunks_after_a_timestamp_jump_stay_on_the_stream_timeline(self, job, monkeypatch):
        stream, start, notes = job
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda p, **kw: [{"start": 1.0, "end": 2.0, "text": os.path.basename(p)}])
        cues = lambda: background_jobs.get_status("live_jump").get("result") or []
        stream.add(1, seconds=10)
        stream.add(1, seconds=95)   # the stream clock jumped back: 85 s more than a slot
        assert start("live_jump", Engine())
        # One chunk at a time, so none is dropped to catch up.
        for n in range(1, 4):
            assert _wait(lambda: len(cues()) >= n)
            stream.add(1, seconds=10)
        assert _wait(lambda: len(cues()) >= 4)
        starts = [c["start"] for c in background_jobs.get_status("live_jump")["result"]]
        # Chunk 1 really began at 10 s and its newest 10 s at 95 s; chunk 2 at 105 s.
        assert starts[:4] == pytest.approx([1.0, 96.0, 106.0, 116.0])

    def test_chunks_after_a_forward_jump_move_back_onto_the_real_timeline(self, job, monkeypatch):
        stream, start, notes = job
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda p, **kw: [{"start": 1.0, "end": 2.0, "text": os.path.basename(p)}])
        cues = lambda: background_jobs.get_status("live_fwd").get("result") or []
        # A 6 s forward jump, as ffmpeg cuts it (checked with real ffmpeg on
        # MPEG-TS): the two chunks around it hold 7 s and 7 s of their 10 s slots.
        stream.add(1, seconds=10)
        stream.add(1, seconds=7)
        assert start("live_fwd", Engine())
        for n, seconds in ((1, 7), (2, 10), (3, 10)):
            assert _wait(lambda: len(cues()) >= n)
            stream.add(1, seconds=seconds)
        assert _wait(lambda: len(cues()) >= 4)
        starts = [c["start"] for c in background_jobs.get_status("live_fwd")["result"]]
        # Chunk 2 really began 17 s in, chunk 3 at 24 s: 3 s and 6 s before their slots.
        assert starts[:4] == pytest.approx([1.0, 11.0, 18.0, 25.0])

    def test_jump_seconds(self):
        assert live_audio.jump_seconds(10.02, 10) == 0.0
        assert live_audio.jump_seconds(9.98, 10) == 0.0
        assert live_audio.jump_seconds(95, 10) == pytest.approx(85)
        assert live_audio.jump_seconds(7, 10) == pytest.approx(-3)
        # Unreadable: no length, so it moves nothing.
        assert live_audio.jump_seconds(0.0, 10) == 0.0

    def test_a_dropped_long_chunk_still_moves_the_timeline(self, job, monkeypatch):
        stream, start, notes = job
        seen = []

        def whisper(path, **kw):
            seen.append(os.path.basename(path))
            return [{"start": 1.0, "end": 2.0, "text": "x"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(1, seconds=50)   # dropped to catch up, 40 s over its slot
        stream.add(4, seconds=10)   # chunks 1-3 complete with chunk 0: a backlog of four
        assert start("live_jumpdrop", Engine())
        assert _wait(lambda: len(background_jobs.get_status("live_jumpdrop").get("result") or []) >= 2)
        assert seen[0] == "chunk_00002.wav"
        starts = [c["start"] for c in background_jobs.get_status("live_jumpdrop")["result"]]
        assert starts[:2] == pytest.approx([61.0, 71.0])

    def test_trimmed_chunk_keeps_its_timestamps_on_the_stream_timeline(self, tmp_path, monkeypatch):
        src = tmp_path / "chunk_00000.wav"
        _wav(src, 30)
        window = live_audio.window_for_chunk(str(src), 0, str(tmp_path), 10, None, 0)
        assert window.trimmed_seconds == pytest.approx(20)
        assert _seconds(window.path) == pytest.approx(10)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda p, **kw: [{"start": 1.0, "end": 2.0, "text": "x"}])
        cues = lt.process_chunk(window.path, 0, 10, "zh", "small", Engine(),
                                audio_shift=window.trimmed_seconds)
        assert cues[0]["start"] == pytest.approx(21.0)

    def test_a_normal_chunk_is_left_alone(self, tmp_path):
        src = tmp_path / "chunk_00000.wav"
        _wav(src, 10.3)
        window = live_audio.window_for_chunk(str(src), 0, str(tmp_path), 10, None, 2)
        assert window.path == str(src) and window.trimmed_seconds == 0
        assert window.tail["seconds"] == pytest.approx(2)


class TestWarmStart:
    def test_whisper_is_loaded_before_capture_starts(self, job, monkeypatch):
        stream, start, notes = job
        order = []
        monkeypatch.setattr(live_whisper, "warm_up",
                            lambda size, gpu, cb=None: order.append(("warm", size, gpu)))
        monkeypatch.setattr(lt, "start_segment_capture",
                            lambda *a, **k: order.append("capture") or FakeProc())
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda p, **kw: [])
        assert start("live_warm", Engine(), use_gpu=True)
        assert _wait(lambda: "capture" in order)
        assert order[0] == ("warm", "small", True)
        assert any(n.startswith("Whisper small ready in") for n in notes)

    def test_the_model_loads_while_the_stream_address_is_looked_up(self, job, monkeypatch):
        stream, start, notes = job
        loading, looking = threading.Event(), threading.Event()

        def resolve(url, **kw):
            looking.set()
            if not loading.wait(PROMPT):
                raise RuntimeError("the lookup ran before the load")
            return "http://stream"

        def warm(size, gpu, cb=None):
            loading.set()
            looking.wait(PROMPT)
        monkeypatch.setattr(lt, "resolve_stream_url", resolve)
        monkeypatch.setattr(live_whisper, "warm_up", warm)
        captured = []
        monkeypatch.setattr(lt, "start_segment_capture",
                            lambda *a, **k: captured.append(a[0]) or FakeProc())
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda p, **kw: [])
        started = time.monotonic()
        assert start("live_overlap_load", Engine())
        assert _wait(lambda: captured)
        assert captured == ["http://stream"] and time.monotonic() - started < PROMPT

    def test_a_bad_link_fails_with_its_message_without_waiting_for_the_load(self, job, monkeypatch):
        stream, start, notes = job
        release = threading.Event()
        monkeypatch.setattr(live_whisper, "warm_up", lambda size, gpu, cb=None: release.wait(20))

        def resolve(url, **kw):
            raise lt.LiveCaptureError("Couldn't resolve that stream URL: private video")
        monkeypatch.setattr(lt, "resolve_stream_url", resolve)
        captured = []
        monkeypatch.setattr(lt, "start_segment_capture", lambda *a, **k: captured.append(1))
        assert start("live_bad_link_fast", Engine())
        assert _wait(lambda: background_jobs.get_status("live_bad_link_fast")["status"] == "error", PROMPT)
        assert "private video" in background_jobs.get_status("live_bad_link_fast")["error"]
        # The load it gave up on is dropped like a stopped one.
        assert live_whisper.outstanding_label() is None and live_service._previous_whisper_call() is None
        assert captured == []
        release.set()

    def test_a_rejected_stream_address_fails_without_waiting_for_the_load(self, job, monkeypatch):
        stream, start, notes = job
        release = threading.Event()
        monkeypatch.setattr(live_whisper, "warm_up", lambda size, gpu, cb=None: release.wait(20))
        monkeypatch.setattr(lt, "resolve_stream_url", lambda url, **kw: "http://10.0.0.1/stream")

        def check(url):
            raise ValueError("The stream address the site returned is not a public http(s) address")
        assert start("live_bad_address", Engine(), stream_url_check=check)
        assert _wait(lambda: background_jobs.get_status("live_bad_address")["status"] == "error", PROMPT)
        assert "not a public" in background_jobs.get_status("live_bad_address")["error"]
        release.set()

    def test_a_bad_link_fails_with_its_message_after_a_quick_load(self, job, monkeypatch):
        stream, start, notes = job
        monkeypatch.setattr(live_whisper, "warm_up", lambda size, gpu, cb=None: None)

        def resolve(url, **kw):
            raise lt.LiveCaptureError("Couldn't resolve that stream URL: private video")
        monkeypatch.setattr(lt, "resolve_stream_url", resolve)
        captured = []
        monkeypatch.setattr(lt, "start_segment_capture", lambda *a, **k: captured.append(1))
        assert start("live_bad_link", Engine())
        assert _wait(lambda: background_jobs.get_status("live_bad_link")["status"] == "error")
        assert "private video" in background_jobs.get_status("live_bad_link")["error"]
        assert captured == []

    def test_the_capture_is_settled_only_once_a_chunk_is_captioned(self, job, monkeypatch):
        stream, start, notes = job
        settled = []

        class Proc(FakeProc):
            def settle(self):
                settled.append(1)
        monkeypatch.setattr(lt, "start_segment_capture", lambda *a, **k: Proc())
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda p, **kw: [{"start": 0.5, "end": 1.0, "text": "t"}])
        assert start("live_settle", Engine())
        time.sleep(0.2)  # several idle passes with no chunk
        assert settled == []
        stream.add(2)
        assert _wait(lambda: settled)

    def test_a_failed_warm_up_does_not_stop_the_job(self, job, monkeypatch):
        stream, start, notes = job

        def boom(size, gpu, cb=None):
            raise RuntimeError("no cuda")
        monkeypatch.setattr(live_whisper, "warm_up", boom)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda p, **kw: [])
        stream.add(2)
        assert start("live_warmfail", Engine())
        assert _wait(lambda: any("could not be warmed up" in n for n in notes))
        assert background_jobs.get_status("live_warmfail")["status"] == "running"

    def test_a_warm_up_that_never_ends_is_not_loaded_a_second_time_by_chunk_0(
            self, job, monkeypatch):
        stream, start, notes = job
        _, loads = _fake_model_cache(monkeypatch)
        release = threading.Event()
        entered = []

        def stuck_load(size, gpu, cb=None):
            whisper_models.load_whisper_model(size)
            entered.append(1)
            release.wait(20)
        monkeypatch.setattr(live_whisper, "warm_up", stuck_load)
        calls = []
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda p, **kw: calls.append(p) or [])
        stream.add(3)
        assert start("live_warmhang", Engine())
        assert _wait(lambda: entered)
        start.clock.advance(live_whisper.WARM_UP_TIMEOUT + 1)
        assert _wait(lambda: any("could not be warmed up" in n for n in notes)), notes
        assert _wait(lambda: any("still busy with the model load" in n for n in notes)), notes
        assert calls == [] and loads == ["small"] and _live_whisper_threads() == 1
        release.set()

    def test_stop_while_loading_returns_without_starting_capture(self, job, monkeypatch):
        stream, start, notes = job
        release = threading.Event()
        started = []
        monkeypatch.setattr(live_whisper, "warm_up", lambda size, gpu, cb=None: release.wait(20))
        monkeypatch.setattr(lt, "start_segment_capture", lambda *a, **k: started.append(1))
        assert start("live_warmstop", Engine())
        assert _wait(lambda: "Loading Whisper small" in background_jobs.get_status("live_warmstop")["message"])
        background_jobs.request_cancel("live_warmstop")
        assert _wait(lambda: background_jobs.get_status("live_warmstop")["status"] != "running", PROMPT)
        assert started == []
        # The load ends by itself, but it is no longer the stopped session's call.
        assert live_whisper.outstanding_label() is None
        assert not any("still finishing the model load" in n for n in notes)
        release.set()

    def test_a_load_that_ends_after_stop_does_not_decode(self, job, monkeypatch):
        stream, start, notes = job
        release, steps = threading.Event(), []

        def load(size, gpu, cb=None):
            release.wait(20)
            cb(0.0)
            steps.append("decode")
        monkeypatch.setattr(live_whisper, "warm_up", load)
        assert start("live_warmstop_decode", Engine())
        assert _wait(lambda: "Loading Whisper" in background_jobs.get_status("live_warmstop_decode")["message"])
        background_jobs.request_cancel("live_warmstop_decode")
        assert _wait(lambda: background_jobs.get_status("live_warmstop_decode")["status"] != "running", PROMPT)
        release.set()
        assert live_whisper.wait_for_outstanding(PROMPT)
        assert steps == []

    def test_a_load_stopped_during_the_lookup_is_not_left_outstanding(self, job, monkeypatch):
        stream, start, notes = job
        loading, release = threading.Event(), threading.Event()

        def resolve(url, **kw):
            release.wait(20)
            return "http://stream"

        def warm(size, gpu, cb=None):
            loading.set()
            release.wait(20)
            if cb:
                cb(0.0)
        monkeypatch.setattr(lt, "resolve_stream_url", resolve)
        monkeypatch.setattr(live_whisper, "warm_up", warm)
        captured = []
        monkeypatch.setattr(lt, "start_segment_capture",
                            lambda *a, **k: captured.append(a[0]) or FakeProc())
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda p, **kw: [])
        assert start("live_overlap_stop", Engine())
        assert loading.wait(PROMPT)
        stopped = time.monotonic()
        background_jobs.request_cancel("live_overlap_stop")
        assert _wait(lambda: background_jobs.get_status("live_overlap_stop")["status"] != "running"
                     and live_whisper.outstanding_label() is None, 2.0)
        assert time.monotonic() - stopped < 2.0
        # The next Start is not refused for it, and its own load reuses the model once the old load ends.
        assert live_service._previous_whisper_call() is None
        assert start("live_overlap_next", Engine())
        time.sleep(0.1)
        assert captured == []
        release.set()
        assert _wait(lambda: captured == ["http://stream"])
        assert any(n.startswith("Whisper small ready in") for n in notes), notes
        assert not any("could not be warmed up" in n for n in notes), notes

    def test_the_real_warm_up_decodes_noise_with_the_vad_filter_off(self, monkeypatch):
        numpy = pytest.importorskip("numpy")
        seen = {"consumed": False}

        class Model:
            def transcribe(self, audio, **kw):
                seen.update(kw, audio=audio)

                def gen():
                    seen["consumed"] = True
                    yield "segment"
                return gen(), None
        monkeypatch.setattr(whisper_models, "load_whisper_model", lambda size, use_gpu=False, **k: Model())
        # transcribe_for_timing always enables the VAD filter, so it must not be the path.
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda *a, **k: pytest.fail("the warm-up must call the model directly"))
        ticks = []
        live_whisper.warm_up.real("small", True, ticks.append)
        audio = seen["audio"]
        # One tick when the load is done, one per decoded segment.
        assert seen["vad_filter"] is False and seen["consumed"] and ticks == [0.0, 0.0]
        assert audio.dtype == numpy.float32 and len(audio) >= 16000
        assert 0 < float(numpy.abs(audio).max()) < 0.2   # not silence, and not loud


class TestTimingsAndNotes:
    def test_the_status_names_the_speed_of_the_last_chunk(self, job, monkeypatch):
        stream, start, notes = job
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda p, **kw: [{"start": 0.0, "end": 1.0, "text": "x"}])
        gate = threading.Event()

        class SlowEngine(Engine):
            def translate_batch(self, lines, context):
                gate.wait(5)
                return super().translate_batch(lines, context)
        stream.add(2)
        assert start("live_speed", SlowEngine())
        assert _wait(lambda: "translating with" in background_jobs.get_status("live_speed")["message"])
        message = background_jobs.get_status("live_speed")["message"]
        assert "transcribed 10 s of audio in" in message and "than real time" in message
        gate.set()

    def test_notes_reach_the_session_status_without_paths(self, isolated_db, monkeypatch):
        live_service._sessions["live_n"] = {"dir": None, "engine": "x"}
        monkeypatch.setattr(background_jobs, "get_status", lambda sid: {"status": "running", "message": "m"})
        try:
            for i in range(9):
                live_service.add_note("live_n", f"note {i} at /home/user/secret/dir/x")
            notes = live_service.get_session("live_n")["notes"]
            assert len(notes) == live_service.MAX_NOTES
            assert notes[-1].startswith("note 8") and "/home" not in " ".join(notes)
        finally:
            live_service._sessions.pop("live_n", None)

    def test_a_keyed_note_replaces_its_earlier_one_and_becomes_the_newest(self, isolated_db):
        live_service._sessions["live_k"] = {"dir": None, "engine": "x"}
        try:
            live_service.add_note("live_k", "skipped 1", key="skip")
            for i in range(3):
                live_service.add_note("live_k", f"other {i}")
            live_service.add_note("live_k", "skipped 2", key="skip")
            notes = live_service._sessions["live_k"]["notes"]
            assert notes == ["other 0", "other 1", "other 2", "skipped 2"]
        finally:
            live_service._sessions.pop("live_k", None)

    def test_skips_are_counted_into_one_note_per_reason_and_survive_other_notes(self, isolated_db):
        live_service._sessions["live_s"] = {"dir": None, "engine": "x"}
        try:
            record = lambda text, key=None: live_service.add_note("live_s", text, key=key)  # noqa: E731
            skips = live_whisper.SkipNotes(record, 5)
            for _ in range(5):
                skips.catch_up(1)
                record("something else happened")
            skips.timed_out(7, 60)
            skips.timed_out(9, 60)
            skips.busy(10, "chunk 9")
            skips.busy(11, "chunk 9")
            notes = live_service._sessions["live_s"]["notes"]
            assert "Skipped 5 chunks (~25 s) to catch up." in notes
            assert "Skipped 2 chunks (Whisper did not finish in 60 s; latest: chunk 9)." in notes
            assert "Skipped 2 chunks (~10 s): Whisper is still busy with chunk 9." in notes
            assert len([n for n in notes if "catch up" in n]) == 1
        finally:
            live_service._sessions.pop("live_s", None)

    def test_slower_than_real_time_is_noted_once(self, job, monkeypatch):
        stream, start, notes = job

        def whisper(path, **kw):
            time.sleep(0.03)   # more than the 5 ms of audio below
            return [{"start": 0.0, "end": 0.001, "text": "x"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", whisper)
        stream.add(3, seconds=0.005)
        assert start("live_slowonce", Engine())
        assert _wait(lambda: len(_texts("live_slowonce")) >= 2)
        assert len([n for n in notes if "slower than the stream" in n]) == 1


class TestChunkDiagnostics:
    def test_a_chunk_over_three_times_its_audio_gets_a_status_line_and_a_log_line(
            self, monkeypatch):
        import diagnostics_torch
        monkeypatch.setattr(diagnostics_torch, "external_gpu_load", lambda: {
            "memory_free_mb": 1200.0, "memory_total_mb": 8192.0})
        logged, notes = [], []
        monkeypatch.setattr(live_whisper, "_log", lambda level, text: logged.append(text))
        live_whisper.log_chunk(1, 10.0, 2.0, 200.0, 5.0, False, lambda t, k=None: notes.append(t),
                               use_gpu=True)
        assert logged and "GPU free 1200 of 8192 MB" in logged[0] and "Whisper 200.0 s" in logged[0]
        assert len(notes) == 1 and "took 207 s for 10 s of audio" in notes[0]
        live_whisper.log_chunk(2, 10.0, 0.5, 4.0, 1.0, False, lambda t, k=None: notes.append(t))
        assert len(notes) == 1   # 5.5 s for 10 s of audio is healthy

    def test_nvidia_smi_runs_only_for_a_slow_gpu_chunk(self, monkeypatch):
        import diagnostics_torch
        calls = []
        monkeypatch.setattr(diagnostics_torch, "external_gpu_load", lambda: calls.append(1))
        monkeypatch.setattr(live_whisper, "_log", lambda level, text: None)
        note = lambda t, k=None: None
        live_whisper.log_chunk(0, 10.0, 0.1, 2.0, 1.0, False, note, use_gpu=True)
        live_whisper.log_chunk(1, 10.0, 0.5, 200.0, 1.0, False, note, use_gpu=False)
        assert calls == []
        live_whisper.log_chunk(2, 10.0, 0.5, 200.0, 1.0, False, note, use_gpu=True)
        assert calls == [1]

    def test_a_missing_nvidia_smi_is_not_an_error(self, monkeypatch):
        import diagnostics_torch
        monkeypatch.setattr(diagnostics_torch, "external_gpu_load", lambda: None)
        logged = []
        monkeypatch.setattr(live_whisper, "_log", lambda level, text: logged.append(text))
        live_whisper.log_chunk(0, 10.0, 0.1, 2.0, 1.0, True, lambda t, k=None: None)
        assert "GPU" not in logged[0] and "not loaded yet" in logged[0]


def test_speed_text_says_faster_or_slower_than_real_time():
    assert live_whisper.speed_text(0.67, 10) == "10 s of audio in 0.7 s (about 15x faster than real time)"
    assert live_whisper.speed_text(25, 10) == "10 s of audio in 25.0 s (2.5x slower than real time)"
    assert live_whisper.speed_text(None, 10) == ""


class TestModelPrefetch:
    def test_reads_a_downloaded_model_once_and_skips_while_capturing(self, tmp_path, monkeypatch):
        (tmp_path / "model.bin").write_bytes(b"x" * 100)
        monkeypatch.setattr(live_whisper, "_prefetched", {})
        monkeypatch.setattr(live_whisper.whisper_models, "model_snapshot_folder",
                            lambda size: str(tmp_path) if size == "have" else None)
        assert live_whisper.prefetch_model_files("missing") is False
        assert live_whisper.prefetch_model_files("have", busy=lambda: True) is False
        assert live_whisper.prefetch_model_files("have") is True
        assert live_whisper.prefetch_model_files("have") is False   # not again within the interval


class _Model:
    pass


def _cache_model(key, model=None):
    """What load_whisper_model does on a miss: caches the model and notes the loading thread."""
    model = model if model is not None else _Model()
    whisper_models._whisper_model_cache[key] = model
    whisper_models._loader_thread[key] = threading.get_ident()
    return model


class TestIdleUnload:
    """The owner thread frees the model it loaded after the idle time, on that same thread."""

    @pytest.fixture(autouse=True)
    def _fast(self, monkeypatch):
        monkeypatch.setenv("BAIHE_LIVE_WHISPER_IDLE_SECONDS", "1")
        monkeypatch.setattr("jobs.gpu_slots.holder_count", lambda *a, **k: 0)
        yield
        whisper_models._whisper_model_cache.clear()
        whisper_models._thread_owned.clear()
        whisper_models._loader_thread.clear()

    def _runner(self):
        return live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None, poll=0.005, grace=0.05)

    def _freed_on(self, monkeypatch):
        freed = []

        def release(keys):
            freed.append(threading.get_ident())
            for key in keys:
                whisper_models._whisper_model_cache.pop(key, None)
        monkeypatch.setattr(whisper_models, "release_whisper_model_keys", release)
        return freed

    def test_a_model_the_owner_loaded_is_freed_on_the_thread_that_loaded_it(self, monkeypatch):
        freed = self._freed_on(monkeypatch)
        loader = []

        def load(cb):
            loader.append(threading.get_ident())
            _cache_model("k_gpu")
        self._runner().run(load, 5, "load")
        assert _wait(lambda: freed)
        assert freed == loader
        assert _wait(lambda: live_whisper._owner._thread is None)

    def test_a_new_call_after_the_unload_loads_again_and_is_freed_again(self, monkeypatch):
        freed = self._freed_on(monkeypatch)
        for n in range(3):
            self._runner().run(lambda cb: _cache_model("k_gpu"),
                               5, f"load {n}")
            assert _wait(lambda: len(freed) == n + 1)
            assert _wait(lambda: live_whisper._owner._thread is None)

    def test_a_call_during_the_wait_reuses_the_model(self, monkeypatch):
        freed = self._freed_on(monkeypatch)
        self._runner().run(lambda cb: _cache_model("k_gpu"), 5, "a")
        self._runner().run(lambda cb: None, 5, "b")
        assert not freed and whisper_models._whisper_model_cache
        assert _wait(lambda: freed)

    def test_a_model_someone_else_loaded_is_left_alone(self, monkeypatch):
        freed = self._freed_on(monkeypatch)
        whisper_models._whisper_model_cache["k_gpu"] = object()
        self._runner().run(lambda cb: None, 5, "decode only")
        time.sleep(1.5)
        assert not freed and whisper_models._whisper_model_cache

    def test_nothing_is_freed_while_a_gpu_job_holds_a_slot(self, monkeypatch):
        freed = self._freed_on(monkeypatch)
        monkeypatch.setattr("jobs.gpu_slots.holder_count", lambda *a, **k: 1)
        self._runner().run(lambda cb: _cache_model("k_gpu"), 5, "a")
        time.sleep(1.5)
        assert not freed
        monkeypatch.setattr("jobs.gpu_slots.holder_count", lambda *a, **k: 0)
        assert _wait(lambda: freed)

    def test_a_call_that_arrives_during_the_unload_waits_for_it_then_runs(self, monkeypatch):
        in_release, go = threading.Event(), threading.Event()

        def slow_release(keys):
            in_release.set()
            go.wait(5)
            for key in keys:
                whisper_models._whisper_model_cache.pop(key, None)
        monkeypatch.setattr(whisper_models, "release_whisper_model_keys", slow_release)
        self._runner().run(lambda cb: _cache_model("k_gpu"), 5, "a")
        assert in_release.wait(5)
        result = {}
        t = threading.Thread(target=lambda: result.update(v=self._runner().run(lambda cb: "ok", 5, "b")))
        t.start()
        time.sleep(0.2)
        assert not result
        go.set()
        t.join(5)
        assert result == {"v": "ok"}

    def test_a_model_a_job_put_in_the_cache_is_left_alone(self, monkeypatch):
        freed = self._freed_on(monkeypatch)
        theirs = object()
        self._runner().run(lambda cb: _cache_model("a_gpu"), 5, "a")
        whisper_models._whisper_model_cache["b_gpu"] = theirs
        assert _wait(lambda: freed)
        assert whisper_models._whisper_model_cache == {"b_gpu": theirs}

    def test_a_failed_call_does_not_keep_the_model_alive_past_the_unload(self, monkeypatch):
        import gc
        import weakref

        class Model:
            pass
        model = Model()
        ref = weakref.ref(model)
        holder = [model]

        def load_then_fail(cb):
            local = holder.pop()
            _cache_model("k_gpu", local)
            raise RuntimeError("decode failed")
        with pytest.raises(RuntimeError):
            self._runner().run(load_then_fail, 5, "a")
        del model
        monkeypatch.setattr(whisper_models, "release_whisper_model_keys",
                            lambda keys: [whisper_models._whisper_model_cache.pop(k, None) for k in keys])
        assert _wait(lambda: not whisper_models._whisper_model_cache)
        gc.collect()
        assert ref() is None

    def _load_on_owner(self, monkeypatch):
        """Loads a model on the owner thread and returns (freed_on, loader)."""
        monkeypatch.setenv("BAIHE_LIVE_WHISPER_IDLE_SECONDS", "3600")
        freed, loader = [], []
        real = whisper_models.release_whisper_model_keys

        def release(keys):
            freed.append(threading.get_ident())
            real(keys)
        monkeypatch.setattr(whisper_models, "release_whisper_model_keys", release)

        def load(cb):
            loader.append(threading.get_ident())
            _cache_model("k_gpu")
        self._runner().run(load, 5, "load")
        assert _wait(lambda: "k_gpu" in whisper_models._thread_owned)
        return freed, loader

    def test_a_job_ending_inside_the_idle_wait_leaves_the_free_to_the_owner(self, monkeypatch):
        freed, loader = self._load_on_owner(monkeypatch)
        whisper_models.release_gpu_models()   # what a transcription job calls when it ends
        assert not whisper_models._whisper_model_cache
        assert freed == loader

    def test_free_inside_the_idle_wait_leaves_the_free_to_the_owner(self, monkeypatch):
        freed, loader = self._load_on_owner(monkeypatch)
        whisper_models.release_whisper_models()
        assert not whisper_models._whisper_model_cache
        assert freed == loader

    def test_a_job_that_cannot_fit_its_model_asks_the_owner_for_the_room(self, monkeypatch):
        import memory_headroom
        freed, loader = self._load_on_owner(monkeypatch)
        calls = []

        def before_load(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise memory_headroom.HeadroomError("no room")
        monkeypatch.setattr(memory_headroom, "before_load", before_load)
        with pytest.raises(Exception) as err:   # past the check, the sandbox has no faster-whisper to load
            whisper_models.load_whisper_model("small", use_gpu=True)
        assert len(calls) == 2 and freed == loader
        assert not isinstance(err.value, memory_headroom.HeadroomError)

    def test_a_job_with_room_does_not_evict_the_owners_model(self, monkeypatch):
        import memory_headroom
        freed, _ = self._load_on_owner(monkeypatch)
        monkeypatch.setattr(memory_headroom, "before_load", lambda *a, **k: None)
        with pytest.raises(Exception):
            whisper_models.load_whisper_model("small", use_gpu=True)
        assert not freed and "k_gpu" in whisper_models._whisper_model_cache

    def test_a_busy_owner_is_left_alone_and_the_caller_is_not_held_up(self, monkeypatch):
        freed, _ = self._load_on_owner(monkeypatch)
        release = threading.Event()
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None,
                                            clock=TickingClock(), poll=0.005, grace=0.05, gpu=False)
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: release.wait(20), 3, "stuck")
        start = time.monotonic()
        assert not whisper_models.request_owned_unload(timeout=0.3)
        assert time.monotonic() - start < 2
        assert "k_gpu" in whisper_models._whisper_model_cache
        release.set()

    def test_the_guard_asks_the_owner_to_free_the_idle_model(self, monkeypatch):
        from jobs import gpu_guard
        freed, loader = self._load_on_owner(monkeypatch)
        gpu_guard.reset_for_tests()
        gpu_guard.tick(reading=(500.0, 60.0))
        assert freed == loader and not whisper_models._whisper_model_cache

    def test_a_model_a_job_thread_built_during_a_live_call_is_not_claimed(self, monkeypatch):
        job_thread_done = threading.Event()

        def call(cb):
            def job():
                _cache_model("job_gpu")
                job_thread_done.set()
            threading.Thread(target=job).start()
            assert job_thread_done.wait(5)
        self._runner().run(call, 5, "a")
        assert "job_gpu" not in whisper_models._thread_owned
        whisper_models.release_gpu_models()
        assert "job_gpu" not in whisper_models._whisper_model_cache

    def test_an_owned_model_is_not_dropped_by_the_caller_of_forget(self, monkeypatch):
        freed, loader = self._load_on_owner(monkeypatch)
        whisper_models.forget_whisper_model("k", use_gpu=True)
        assert freed == loader and not whisper_models._whisper_model_cache

    def test_a_timed_out_request_is_cancelled(self, monkeypatch):
        freed, _ = self._load_on_owner(monkeypatch)
        release = threading.Event()
        runner = live_whisper.WhisperRunner(lambda: False, lambda t, key=None: None,
                                            clock=TickingClock(), poll=0.005, grace=0.05, gpu=False)
        with pytest.raises(live_whisper.ChunkTimeout):
            runner.run(lambda cb: release.wait(20), 3, "stuck")
        whisper_models.request_owned_unload(timeout=0.2)
        release.set()
        time.sleep(0.5)
        assert not freed and "k_gpu" in whisper_models._whisper_model_cache

    def test_a_job_still_holding_a_slot_beside_another_keeps_the_owners_model(self, monkeypatch):
        freed, _ = self._load_on_owner(monkeypatch)
        monkeypatch.setattr("jobs.gpu_slots.holder_count", lambda *a, **k: 2)
        whisper_models.release_gpu_models()
        assert not freed and "k_gpu" in whisper_models._whisper_model_cache
