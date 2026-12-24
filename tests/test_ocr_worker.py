"""The text reader's helper process: GPU choice, fallbacks to the CPU, restarts and the child's loop
(mocked; no models, no GPU)."""

import multiprocessing
import sys
import threading
import time
import types

import pytest

from image_ocr import ocr
from image_ocr import ocr_worker


class _Result:
    def __init__(self, text):
        self.txts = (text,)
        self.scores = (0.9,)
        self.boxes = [[[0, 0], [1, 0], [1, 1], [0, 1]]]


@pytest.fixture
def worker(monkeypatch):
    """A fresh worker state with the GPU allowed and params that only say which device they are for."""
    _fresh(monkeypatch)
    monkeypatch.setattr(ocr_worker, "_params_cache", {})
    monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)
    monkeypatch.setattr(ocr, "_rapidocr_params", lambda key, gpu=False: {"gpu": gpu})
    monkeypatch.setattr(ocr_worker, "_gpu_allowed", lambda key: key in ocr_worker.GPU_KEYS)
    yield monkeypatch
    if hasattr(ocr, "_rapidocr_instances"):
        delattr(ocr, "_rapidocr_instances")


def _fresh(monkeypatch):
    monkeypatch.setattr(ocr_worker, "_cpu", ocr_worker._Helper("cpu"))
    monkeypatch.setattr(ocr_worker, "_gpu", ocr_worker._Helper("gpu"))
    monkeypatch.setattr(ocr_worker, "_gpu_off_reason", None)
    monkeypatch.setattr(ocr_worker, "_ko_off_reason", None)
    monkeypatch.setattr(ocr_worker, "_gpu_checked_at", {})


def _fake_rapidocr(monkeypatch, engine):
    fake = types.SimpleNamespace(RapidOCR=lambda params=None: (lambda source: engine(params, source)))
    monkeypatch.setitem(sys.modules, "rapidocr", fake)


def test_medium_reads_on_the_gpu_and_other_keys_on_the_cpu(worker):
    seen = []
    _fake_rapidocr(worker, lambda params, source: seen.append(params["gpu"]) or _Result("ok"))
    assert ocr_worker.read("medium", "/fake/page.png").txts == ("ok",)
    ocr_worker.read("small", "/fake/page.png")
    assert seen == [True, False]


def _record_asks(worker, inline):
    """read() with the helpers replaced by a recorder: which helper each read was sent to."""
    asked = []
    worker.setattr(ocr_worker, "inline", inline)
    worker.setattr(ocr_worker, "_gpu_ready_or_nearly", lambda key: True)
    worker.setattr(ocr_worker, "_ask", lambda helper, message: asked.append(helper.device) or (
        "ok", ("t",), (0.9,), [[[0, 0], [1, 0], [1, 1], [0, 1]]]))
    return asked


def test_reads_inside_cpu_only_never_ask_the_gpu_helper_and_it_ends_after_an_error(worker):
    asked = _record_asks(worker, inline=False)
    ocr_worker.read("medium", "/fake/page.png")
    with pytest.raises(RuntimeError):
        with ocr_worker.cpu_only():
            ocr_worker.read("medium", "/fake/page.png")
            raise RuntimeError("boom")
    ocr_worker.read("medium", "/fake/page.png")
    assert asked == ["gpu", "cpu", "gpu"]


def test_a_jobs_own_process_keeps_its_gpu_engine_inside_cpu_only(worker):
    asked = _record_asks(worker, inline=True)
    with ocr_worker.cpu_only():
        ocr_worker.read("medium", "/fake/page.png")
    assert asked == ["gpu"]


def test_a_gpu_fault_moves_the_rest_of_the_run_to_the_cpu(worker):
    worker.setattr(ocr_worker, "_gpu_allowed", lambda key: ocr_worker._gpu_off_reason is None)
    seen = []

    def engine(params, source):
        seen.append(params["gpu"])
        if params["gpu"]:
            raise RuntimeError("CUDA is not available.")
        return _Result("cpu")
    _fake_rapidocr(worker, engine)
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",)
    assert ocr_worker.read("medium", "/fake/b.png").txts == ("cpu",)
    assert seen == [True, False, False], "a broken GPU is tried once, not on every read"
    assert "CUDA is not available" in ocr_worker._gpu_off_reason


def test_an_out_of_memory_read_is_redone_on_the_cpu_and_the_gpu_kept(worker):
    class OutOfMemoryError(Exception):
        pass
    worker.setitem(sys.modules, "torch", types.SimpleNamespace(
        cuda=types.SimpleNamespace(OutOfMemoryError=OutOfMemoryError, empty_cache=lambda: None)))
    full = [True]
    seen = []

    def engine(params, source):
        seen.append(params["gpu"])
        if params["gpu"] and full:
            full.clear()
            raise OutOfMemoryError()
        return _Result("gpu" if params["gpu"] else "cpu")
    _fake_rapidocr(worker, engine)
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",)
    assert ocr_worker.read("medium", "/fake/b.png").txts == ("gpu",)
    assert seen == [True, False, True] and ocr_worker._gpu_off_reason is None


def test_a_cpu_failure_is_an_error_with_secrets_removed(worker):
    def engine(params, source):
        raise ValueError("bad image sk-ant-api03-" + "x" * 40)
    _fake_rapidocr(worker, engine)
    with pytest.raises(RuntimeError) as err:
        ocr_worker.read("small", "/fake/a.png")
    assert "ValueError" in str(err.value) and "x" * 40 not in str(err.value)


def test_gpu_models_that_cannot_be_fetched_read_on_the_cpu_for_now(worker):
    worker.setattr(ocr_worker, "_gpu_allowed", lambda key: ocr_worker._gpu_off_reason is None)

    def params(key, gpu=False):
        if gpu:
            raise ocr.RapidOcrModelUnavailable("Could not download the RapidOCR model.")
        return {"gpu": False}
    worker.setattr(ocr, "_rapidocr_params", params)
    _fake_rapidocr(worker, lambda p, source: _Result("cpu"))
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",)
    assert ocr_worker._gpu_off_reason is None and "medium" in ocr_worker._gpu_checked_at, \
        "a failed download is tried again after the recheck interval, not given up on"


class TestGpuAllowed:
    @pytest.fixture(autouse=True)
    def _state(self, monkeypatch):
        import stored_settings
        import vram
        from jobs import gpu_guard
        _fresh(monkeypatch)
        self.settings = {"use_gpu": True}
        monkeypatch.setattr(stored_settings, "read", lambda key: self.settings[key])
        self.hold = None
        monkeypatch.setattr(gpu_guard, "hold_reason", lambda: self.hold)
        self.free = 16000
        self.readings = 0

        def free_vram_mb():
            self.readings += 1
            return self.free
        monkeypatch.setattr(vram, "free_vram_mb", free_vram_mb)
        monkeypatch.setattr(vram.memory_headroom, "check_need", lambda *a, **k: None)

    def test_a_card_with_room_is_used(self):
        assert ocr_worker._gpu_allowed("medium")
        assert not ocr_worker._gpu_allowed("ko"), "Korean needs onnxruntime-gpu"

    def test_settings_the_gpu_guard_or_no_card_keep_the_cpu(self):
        self.settings["use_gpu"] = False
        assert not ocr_worker._gpu_allowed("medium")
        self.settings["use_gpu"] = True
        self.hold = "GPU jobs are waiting: the GPU is short of memory."
        assert not ocr_worker._gpu_allowed("medium")
        self.hold = None
        self.free = None
        assert not ocr_worker._gpu_allowed("medium")

    def test_an_idle_warm_worker_is_retired_to_make_room_and_the_card_read_once_more(self, monkeypatch):
        from jobs import warm_worker
        retired = []
        self.free = 500
        monkeypatch.setattr(warm_worker, "has_idle", lambda: True)

        def retire(reason, keep_key=None):
            retired.append(reason)
            self.free = 16000
        monkeypatch.setattr(warm_worker, "retire_idle", retire)
        assert ocr_worker._gpu_allowed("medium")
        assert len(retired) == 1 and self.readings == 2

    def test_a_card_still_full_after_the_warm_worker_goes_stays_on_the_cpu(self, monkeypatch):
        from jobs import warm_worker
        self.free = 500
        monkeypatch.setattr(warm_worker, "has_idle", lambda: True)
        monkeypatch.setattr(warm_worker, "retire_idle", lambda reason, keep_key=None: None)
        assert not ocr_worker._gpu_allowed("medium")

    def test_a_card_that_cannot_be_read_after_the_retire_stays_on_the_cpu(self, monkeypatch):
        from jobs import warm_worker
        self.free = 500
        monkeypatch.setattr(warm_worker, "has_idle", lambda: True)

        def retire(reason, keep_key=None):
            self.free = None
        monkeypatch.setattr(warm_worker, "retire_idle", retire)
        assert not ocr_worker._gpu_allowed("medium")

    def test_a_full_card_is_not_read_again_on_every_page(self):
        self.free = 500
        assert not ocr_worker._gpu_allowed("medium")
        assert not ocr_worker._gpu_allowed("medium")
        assert self.readings == 1
        assert "medium" in ocr_worker._gpu_checked_at
        ocr_worker._gpu_checked_at["medium"] -= ocr_worker.GPU_RECHECK_SECONDS + 1
        self.free = 16000
        assert ocr_worker._gpu_allowed("medium") and self.readings == 2

    def test_a_full_card_for_one_key_does_not_hold_the_other_keys_check(self, monkeypatch):
        monkeypatch.setattr(ocr_worker, "_ort_gpu_installed", lambda: True)
        self.free = 500
        assert not ocr_worker._gpu_allowed("medium")
        self.free = 16000
        assert ocr_worker._gpu_allowed("ko") and self.readings == 2
        assert not ocr_worker._gpu_allowed("medium"), "medium still waits out its own interval"

    def test_a_fault_turns_the_gpu_off_for_a_while_not_for_the_rest_of_the_process(self):
        ocr_worker._gpu_off("CUDA error")
        assert not ocr_worker._gpu_allowed("medium")
        ocr_worker._gpu_off_at -= ocr_worker.GPU_OFF_SECONDS + 1
        assert ocr_worker._gpu_allowed("medium")

    def test_why_the_cpu_is_used_is_logged_once_per_reason(self, monkeypatch):
        lines = []
        monkeypatch.setattr(ocr_worker, "_log", lambda text, warning=False: lines.append(text))
        monkeypatch.setattr(ocr_worker, "_last_gpu_skip", None)
        self.free = None
        for _ in range(3):
            ocr_worker._gpu_allowed("medium")
            ocr_worker._gpu_checked_at.clear()
        assert len(lines) == 1 and "could not be read" in lines[0]


class _FakeProcess:
    def __init__(self):
        self.alive = True
        self.killed = False

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        pass

    def kill(self):
        self.killed = True
        self.alive = False


class _FakeConn:
    """Answers each message from its script in order; `held` replies wait for release()."""

    def __init__(self, replies, held=()):
        self.replies = list(replies)
        self.held = set(held)
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def poll(self, timeout=None):
        return bool(self.replies) and 0 not in self.held

    def release(self):
        self.held.clear()

    def recv(self):
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def close(self):
        pass


@pytest.fixture
def helpers(worker):
    """Real helper bookkeeping with scripted processes: `starts` lists the conns handed out."""
    worker.setattr(ocr_worker, "inline", False)
    scripts = []
    starts = []

    def start():
        conn = scripts.pop(0)
        starts.append(conn)
        return _FakeProcess(), conn
    worker.setattr(ocr_worker, "_start", start)
    return types.SimpleNamespace(scripts=scripts, starts=starts, monkeypatch=worker)


def test_pages_are_read_on_the_cpu_while_the_gpu_helper_loads(helpers):
    gpu = _FakeConn([("ready",), ("ok", ("gpu",), None, None)], held={0})
    cpu = _FakeConn([("ok", ("cpu",), None, None)])
    helpers.scripts += [gpu, cpu]
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",)
    assert gpu.sent == [("load", "medium:gpu", "medium", ocr_worker.GPU_IDLE_EXIT_SECONDS)], "the GPU load starts in its own helper"
    assert not ocr_worker.on_gpu()
    gpu.release()
    assert ocr_worker.read("medium", "/fake/b.png").txts == ("gpu",)
    assert ocr_worker.on_gpu()
    assert gpu.sent[-1][:2] == ("read", "medium:gpu") and len(cpu.sent) == 1


def test_the_small_pair_never_starts_the_gpu_helper(helpers):
    helpers.scripts.append(_FakeConn([("ok", ("small",), None, None)]))
    assert ocr_worker.read("small", "/fake/a.png").txts == ("small",)
    assert len(helpers.starts) == 1 and not ocr_worker._gpu.alive()


def test_a_gpu_engine_that_cannot_load_keeps_the_cpu(helpers):
    gpu = _FakeConn([("gpu_failed", "DeviceConfigError: CUDA is not available.")])
    cpu = _FakeConn([("ok", ("cpu",), None, None)] * 3)
    helpers.scripts += [gpu, cpu]
    helpers.monkeypatch.setattr(ocr_worker, "_gpu_allowed", lambda key: ocr_worker._gpu_off_reason is None)
    for _ in range(3):
        assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",)
    assert "CUDA is not available" in ocr_worker._gpu_off_reason
    assert not ocr_worker._gpu.alive() and len(helpers.starts) == 2


@pytest.mark.parametrize("last_words", [[], [EOFError()], [("gpu_failed", "bad driver")]])
def test_a_gpu_helper_that_crashes_while_loading_is_not_started_again_by_every_read(helpers, last_words):
    gpu = _FakeConn([], held={0})
    helpers.scripts += [gpu, _FakeConn([("ok", ("cpu",), None, None)] * 3)]
    helpers.monkeypatch.setattr(ocr_worker, "_gpu_allowed", lambda key: ocr_worker._gpu_off_reason is None)
    ocr_worker.read("medium", "/fake/a.png")
    child = ocr_worker._gpu.child
    assert child is not None
    child[0].alive = False
    gpu.replies += last_words
    gpu.release()
    for _ in range(2):
        assert ocr_worker.read("medium", "/fake/b.png").txts == ("cpu",)
    assert len(helpers.starts) == 2 and ocr_worker._gpu_off_reason is not None


def test_a_gpu_helper_that_loaded_and_left_for_being_idle_is_loaded_again(helpers):
    helpers.scripts += [_FakeConn([("ready",)]), _FakeConn([("ok", ("cpu",), None, None)] * 2), _FakeConn([], held={0})]
    ocr_worker.read("medium", "/fake/a.png")
    child = ocr_worker._gpu.child
    assert child is not None
    child[0].alive = False
    ocr_worker.read("medium", "/fake/b.png")
    assert len(helpers.starts) == 3 and ocr_worker._gpu_off_reason is None


def test_a_card_that_fills_while_loading_is_asked_again_later(helpers):
    helpers.scripts += [_FakeConn([("gpu_later",)]), _FakeConn([("ok", ("cpu",), None, None)] * 2)]
    ocr_worker.read("medium", "/fake/a.png")
    ocr_worker.read("medium", "/fake/b.png")
    assert "medium" in ocr_worker._gpu_checked_at and ocr_worker._gpu_off_reason is None
    assert not ocr_worker._gpu.alive(), "the GPU helper is stopped so its memory goes back"


def test_a_gpu_helper_that_went_away_hands_the_read_to_the_cpu(helpers):
    reload = _FakeConn([], held={0})
    helpers.scripts += [_FakeConn([("ready",)]), _FakeConn([("ok", ("cpu",), None, None)] * 2), reload]
    ocr_worker.read("medium", "/fake/a.png")       # starts the load, reads on the CPU
    assert ocr_worker._gpu_ready("medium")         # the load has answered
    child = ocr_worker._gpu.child
    assert child is not None
    child[0].alive = False                         # its idle exit
    assert ocr_worker.read("medium", "/fake/b.png").txts == ("cpu",)
    assert reload.sent == [("load", "medium:gpu", "medium", ocr_worker.GPU_IDLE_EXIT_SECONDS)], "the next read loads it again"


def test_a_cpu_helper_that_went_away_is_started_again_once(helpers):
    helpers.scripts += [_FakeConn([EOFError()]), _FakeConn([("ok", ("again",), None, None)])]
    assert ocr_worker.read("small", "/fake/a.png").txts == ("again",)
    assert len(helpers.starts) == 2


def test_a_cpu_helper_that_keeps_dying_is_an_error(helpers):
    helpers.scripts += [_FakeConn([EOFError()]), _FakeConn([EOFError()])]
    with pytest.raises(RuntimeError, match="stopped unexpectedly"):
        ocr_worker.read("small", "/fake/a.png")


def test_a_stuck_read_is_stopped(helpers):
    helpers.scripts.append(_FakeConn([]))
    helpers.monkeypatch.setattr(ocr_worker, "READ_TIMEOUT_SECONDS", 0)
    with pytest.raises(RuntimeError, match="too long"):
        ocr_worker.read("small", "/fake/a.png")
    assert ocr_worker._cpu.child is None


def test_freeing_the_apps_models_stops_both_helpers(helpers):
    gpu = _FakeConn([("ready",), ("ok", ("gpu",), None, None)])
    cpu = _FakeConn([("ok", ("cpu",), None, None)])
    helpers.scripts += [gpu, cpu]
    ocr_worker.read("medium", "/fake/a.png")
    ocr_worker.read("medium", "/fake/b.png")
    assert ocr_worker.on_gpu()
    assert ("RapidOCR text reader", "cuda") in ocr.loaded_gpu_models()
    ocr.release_models(empty_cuda=False)
    assert not ocr_worker.on_gpu() and ocr_worker._cpu.child is None
    assert gpu.sent[-1] == ("stop",) and cpu.sent[-1] == ("stop",)
    assert ("RapidOCR text reader", "cuda") not in ocr.loaded_gpu_models()


def _loaded_gpu_helper(helpers):
    gpu = _FakeConn([("ready",), ("ok", ("gpu",), None, None)])
    cpu = _FakeConn([("ok", ("cpu",), None, None)])
    helpers.scripts += [gpu, cpu]
    ocr_worker.read("medium", "/fake/a.png")
    ocr_worker.read("medium", "/fake/b.png")
    assert ocr_worker.on_gpu()
    return gpu, cpu


def test_a_gpu_job_starting_beside_the_reader_leaves_it_when_the_card_has_room(helpers):
    import vram
    helpers.monkeypatch.setattr(vram, "free_vram_mb", lambda: ocr_worker.GPU_JOB_ROOM_MB + 1)
    gpu, _ = _loaded_gpu_helper(helpers)
    assert ocr_worker.stop_gpu_unless_room() is False
    assert ocr_worker.on_gpu() and gpu.sent[-1] != ("stop",)


@pytest.mark.parametrize("free", [ocr_worker.GPU_JOB_ROOM_MB - 1, None])
def test_a_tight_or_unreadable_card_frees_only_the_gpu_helper_for_the_job(helpers, free):
    import vram
    helpers.monkeypatch.setattr(vram, "free_vram_mb", lambda: free)
    gpu, cpu = _loaded_gpu_helper(helpers)
    assert ocr_worker.stop_gpu_unless_room() is True
    assert not ocr_worker.on_gpu() and gpu.sent[-1] == ("stop",)
    assert ocr_worker._cpu.child is not None and cpu.sent[-1] != ("stop",)


def test_the_gpu_helper_waits_five_minutes_for_the_next_page():
    assert ocr_worker.GPU_IDLE_EXIT_SECONDS == 300


def _fake_torch(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(
        set_num_threads=lambda n: None,
        cuda=types.SimpleNamespace(OutOfMemoryError=MemoryError, empty_cache=lambda: None)))


def test_the_childs_loop_loads_reads_and_stops(monkeypatch):
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setattr(ocr_worker, "_lower_priority", lambda: None)
    monkeypatch.setattr(ocr, "_rapidocr_params", lambda key, gpu=False: {"gpu": gpu})
    _fake_torch(monkeypatch)
    built = []

    class Engine:
        def __init__(self, params=None):
            built.append(params)

        def _load_det_model(self):
            built.append("det")

        def __call__(self, source):
            return _Result(source)
    monkeypatch.setitem(sys.modules, "rapidocr", types.SimpleNamespace(RapidOCR=Engine))
    parent, child = multiprocessing.Pipe()
    loop = threading.Thread(target=ocr_worker._child_main, args=(child, 2), daemon=True)
    loop.start()
    parent.send(("load", "medium:gpu", "medium", 120))
    assert parent.recv() == ("ready",)
    assert built == [{"gpu": True}, "det"], "the GPU engine builds its own params and loads now"
    parent.send(("read", "medium:gpu", None, "a.png"))
    assert parent.recv()[1] == ("a.png",)
    parent.send(("read", "ko:cpu", {"gpu": False}, "b.png"))
    parent.send(("read", "ko:cpu", {"gpu": False}, "c.png"))
    assert parent.recv()[1] == ("b.png",) and parent.recv()[1] == ("c.png",)
    assert len(built) == 3, "each engine is built once and kept"
    parent.send(("stop",))
    loop.join(10)
    assert not loop.is_alive()
    import os
    assert os.environ["OMP_NUM_THREADS"] == "2"


def test_a_failed_gpu_load_says_why(monkeypatch):
    def broken(params=None):
        raise RuntimeError("CUDA is not available.")
    monkeypatch.setattr(ocr, "_rapidocr_params", lambda key, gpu=False: {})
    monkeypatch.setitem(sys.modules, "rapidocr", types.SimpleNamespace(RapidOCR=broken))
    _fake_torch(monkeypatch)
    reply = ocr_worker._load_gpu_engine({}, "medium:gpu", "medium", 2)
    assert reply[0] == "gpu_failed" and "CUDA is not available" in reply[1]
    def oom(params=None):
        raise MemoryError()
    monkeypatch.setitem(sys.modules, "rapidocr", types.SimpleNamespace(RapidOCR=oom))
    assert ocr_worker._load_gpu_engine({}, "medium:gpu", "medium", 2) == ("gpu_later",)


def test_a_failed_weights_download_is_tried_again_later(monkeypatch):
    def unavailable(key, gpu=False):
        raise ocr.RapidOcrModelUnavailable("Could not download the RapidOCR model.")
    monkeypatch.setattr(ocr, "_rapidocr_params", unavailable)
    _fake_torch(monkeypatch)
    assert ocr_worker._load_gpu_engine({}, "medium:gpu", "medium", 2) == ("gpu_later",)


def test_a_stuck_gpu_read_is_redone_on_the_cpu(helpers):
    gpu = _FakeConn([("ready",)])
    helpers.scripts += [gpu, _FakeConn([("ok", ("cpu",), None, None)] * 2)]
    ocr_worker.read("medium", "/fake/a.png")
    assert ocr_worker._gpu_ready("medium")
    helpers.monkeypatch.setattr(ocr_worker, "READ_TIMEOUT_SECONDS", 0)
    assert ocr_worker.read("medium", "/fake/b.png").txts == ("cpu",)
    assert ocr_worker._gpu_off_reason and not ocr_worker._gpu.alive()


def test_a_helper_that_died_without_answering_is_replaced_at_once(helpers):
    helpers.monkeypatch.setattr(ocr_worker, "READ_TIMEOUT_SECONDS", 3600)
    dead = _FakeConn([])
    helpers.scripts += [dead, _FakeConn([("ok", ("cpu",), None, None)])]
    real_start = ocr_worker._start

    def start():
        process, conn = real_start()
        process.alive = conn is not dead
        return process, conn
    helpers.monkeypatch.setattr(ocr_worker, "_start", start)
    assert ocr_worker.read("small", "/fake/a.png").txts == ("cpu",)
    assert len(helpers.starts) == 2


def _medium_on_the_gpu(helpers, gpu_reply=("ok", ("medium-gpu",), None, None)):
    """A loaded medium GPU helper and a CPU helper that answers every read with ("cpu",)."""
    medium = _FakeConn([("ready",), gpu_reply])
    helpers.scripts += [medium, _FakeConn([("ok", ("cpu",), None, None)] * 10)]
    ocr_worker.read("medium", "/fake/warm.png")
    assert ocr_worker._gpu_ready("medium")
    return medium


def _read_in_the_gap(helpers, other_key):
    """Has another thread read `other_key` after a medium read found the GPU ready and before it
    sends its request, the window in which that thread can swap the GPU helper's engine."""
    real = ocr_worker._gpu_ready_or_nearly
    other = {}

    def gap(key):
        ready = real(key)
        if key == "medium" and not other:
            other["started"] = True
            thread = threading.Thread(
                target=lambda: other.update(txts=ocr_worker.read(other_key, "/fake/other.png").txts))
            thread.start()
            thread.join(10)
        return ready
    helpers.monkeypatch.setattr(ocr_worker, "_gpu_ready_or_nearly", gap)
    return other


def test_a_read_never_takes_the_reply_meant_for_another_keys_load(helpers):
    _medium_on_the_gpu(helpers)
    ko = _FakeConn([("ready",), ("ok", ("ko-gpu",), None, None)])
    helpers.scripts.append(ko)
    other = _read_in_the_gap(helpers, "ko")
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",), "its engine was swapped out"
    assert other["txts"] == ("cpu",)
    assert ko.sent == [("load", "ko:gpu", "ko", ocr_worker.GPU_IDLE_EXIT_SECONDS)], \
        "the medium read never reaches the Korean helper"
    assert ocr_worker.read("ko", "/fake/b.png").txts == ("ko-gpu",), "Korean still gets its own load reply"
    assert ocr_worker._gpu_off_reason is None and ocr_worker._ko_off_reason is None


def test_a_korean_load_fault_does_not_turn_the_chinese_gpu_reader_off(helpers):
    _medium_on_the_gpu(helpers)
    helpers.scripts.append(_FakeConn([("gpu_failed", "onnxruntime has no CUDA provider")]))
    _read_in_the_gap(helpers, "ko")
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("cpu",)
    assert ocr_worker._gpu_off_reason is None
    assert ocr_worker.read("ko", "/fake/b.png").txts == ("cpu",)
    assert "no CUDA provider" in ocr_worker._ko_off_reason and ocr_worker._gpu_off_reason is None


def test_reads_for_the_same_key_share_the_loaded_gpu_engine(helpers):
    medium = _medium_on_the_gpu(helpers)
    medium.replies.append(("ok", ("medium-gpu-2",), None, None))
    other = _read_in_the_gap(helpers, "medium")
    assert ocr_worker.read("medium", "/fake/a.png").txts == ("medium-gpu-2",)
    assert other["txts"] == ("medium-gpu",)
    assert len(helpers.starts) == 2 and ocr_worker.on_gpu()


def test_warming_does_not_start_the_gpu_load_without_its_weights(helpers):
    helpers.monkeypatch.setattr(ocr_worker, "_gpu_weights_on_disk", lambda key="medium": False)
    helpers.scripts.append(_FakeConn([("ok", ("cpu",), None, None)]))
    assert ocr_worker.read("medium", "/fake/a.png", allow_download=False).txts == ("cpu",)
    assert len(helpers.starts) == 1 and not ocr_worker._gpu.alive()


class TestGivingWay:
    @pytest.fixture(autouse=True)
    def _guard(self, monkeypatch):
        import stored_settings
        from jobs import gpu_guard
        _fresh(monkeypatch)
        self.settings = {"use_gpu": True}
        self.hold = None
        monkeypatch.setattr(stored_settings, "read", lambda key: self.settings[key])
        monkeypatch.setattr(gpu_guard, "hold_reason", lambda: self.hold)
        self.conn = _FakeConn([])
        ocr_worker._gpu.child = (_FakeProcess(), self.conn)
        ocr_worker._gpu.ready = True
        ocr_worker._gpu.key = "medium"
        yield
        ocr_worker._gpu.child = None
        ocr_worker._gpu.key = ""

    def test_turning_gpu_use_off_stops_the_gpu_helper(self):
        self.settings["use_gpu"] = False
        assert not ocr_worker._gpu_allowed("medium")
        assert not ocr_worker._gpu.alive() and self.conn.sent == [("stop",)]

    def test_the_gpu_guard_holding_jobs_stops_the_gpu_helper(self):
        self.hold = "GPU jobs are waiting: the GPU is short of memory."
        assert not ocr_worker._gpu_allowed("medium")
        assert not ocr_worker._gpu.alive()

    def test_a_loaded_gpu_helper_is_kept_without_asking_the_card_again(self, monkeypatch):
        import vram
        monkeypatch.setattr(vram, "free_vram_mb", lambda: pytest.fail("measured again"))
        assert ocr_worker._gpu_allowed("medium")


def test_a_jobs_own_process_keeps_using_its_loaded_gpu_engine(monkeypatch):
    import stored_settings
    import vram
    from jobs import gpu_guard
    _fresh(monkeypatch)
    monkeypatch.setattr(stored_settings, "read", lambda key: True)
    monkeypatch.setattr(gpu_guard, "hold_reason", lambda: None)
    monkeypatch.setattr(vram, "free_vram_mb", lambda: pytest.fail("measured again"))
    monkeypatch.setitem(ocr_worker._inline_engines(), "medium:gpu", object())
    assert ocr_worker._gpu_allowed("medium")


def test_start_gpu_load_waits_for_the_engine_only_when_the_gpu_is_allowed(monkeypatch):
    from image_ocr import ocr_worker
    monkeypatch.setattr(ocr_worker, "_gpu_weights_on_disk", lambda key="medium": True)
    monkeypatch.setattr(ocr_worker, "_gpu_allowed", lambda key: False)
    assert ocr_worker.start_gpu_load("medium", wait=1) is False
    answers = iter([False, False, True])
    monkeypatch.setattr(ocr_worker._gpu, "alive", lambda: True)
    monkeypatch.setattr(ocr_worker, "_gpu_allowed", lambda key: True)
    monkeypatch.setattr(ocr_worker, "_gpu_ready", lambda key: next(answers))
    assert ocr_worker.start_gpu_load("medium", wait=5) is True


def test_a_read_waits_for_a_gpu_load_already_under_way_but_not_for_one_it_starts(monkeypatch):
    from image_ocr import ocr_worker
    monkeypatch.setattr(ocr_worker._gpu, "alive", lambda: True)
    monkeypatch.setattr(ocr_worker._gpu, "key", "medium")
    monkeypatch.setattr(ocr_worker._gpu, "load_started", time.monotonic())
    answers = iter([False, False, True])
    monkeypatch.setattr(ocr_worker._gpu, "loading", True)
    monkeypatch.setattr(ocr_worker, "_gpu_ready", lambda key: next(answers))
    assert ocr_worker._gpu_ready_or_nearly("medium") is True
    monkeypatch.setattr(ocr_worker._gpu, "loading", False)
    monkeypatch.setattr(ocr_worker, "_gpu_ready", lambda key: False)
    assert ocr_worker._gpu_ready_or_nearly("medium") is False


def test_korean_uses_the_gpu_only_with_onnxruntime_gpu_installed(monkeypatch):
    monkeypatch.setattr(ocr_worker, "_gpu_off_reason", None)
    monkeypatch.setattr(ocr_worker, "_ort_gpu_installed", lambda: False)
    assert ocr_worker._gpu_allowed("ko") is False
    monkeypatch.setattr(ocr_worker, "_ort_gpu_installed", lambda: True)
    monkeypatch.setattr(ocr_worker, "_gpu_checked_at", {})
    # The card checks (Settings, guard, free memory) still apply beyond this point.
    import stored_settings
    monkeypatch.setattr(stored_settings, "read", lambda *a, **k: False)
    assert ocr_worker._gpu_allowed("ko") is False


def test_the_korean_gpu_engine_keeps_its_own_models_and_caps_the_cards_memory(monkeypatch):
    from image_ocr import ocr
    enum = types.SimpleNamespace(PPOCRV5="v5", MOBILE="mobile", KOREAN="korean")
    monkeypatch.setitem(sys.modules, "rapidocr", types.SimpleNamespace(
        LangRec=enum, ModelType=enum, OCRVersion=enum))
    monkeypatch.setattr(ocr, "ensure_rapidocr_model", lambda spec: spec["file"])
    cpu, gpu = ocr._rapidocr_params("ko"), ocr._rapidocr_params("ko", gpu=True)
    assert "EngineConfig.onnxruntime.use_cuda" not in cpu
    assert {k: v for k, v in gpu.items() if k not in cpu} == {
        "EngineConfig.onnxruntime.use_cuda": True,
        "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "HEURISTIC",
        "EngineConfig.onnxruntime.cuda_ep_cfg.arena_extend_strategy": "kSameAsRequested",
        "EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit": ocr.KOREAN_GPU_MEM_LIMIT}
    assert all(gpu[k] == v for k, v in cpu.items())


def test_a_korean_gpu_failure_leaves_the_chinese_gpu_reader_on(monkeypatch):
    monkeypatch.setattr(ocr_worker, "_gpu_off_reason", None)
    monkeypatch.setattr(ocr_worker, "_ko_off_reason", None)
    ocr_worker._gpu_off("onnxruntime has no CUDA provider", "ko")
    assert ocr_worker._ko_off_reason and ocr_worker._gpu_off_reason is None
    monkeypatch.setattr(ocr_worker, "_ort_gpu_installed", lambda: True)
    assert ocr_worker._gpu_allowed("ko") is False


def test_a_burst_of_reads_logs_one_stats_line_when_the_next_burst_starts(monkeypatch):
    logged = []
    monkeypatch.setattr(ocr_worker, "_log", lambda text, warning=False: logged.append(text))
    monkeypatch.setattr(ocr_worker, "_burst", {"gpu": 0, "cpu": 0, "seconds": [], "last": 0.0, "gpu_loads": 0})
    clock = iter([100.0, 101.0, 102.0, 300.0])
    monkeypatch.setattr(ocr_worker.time, "monotonic", lambda: next(clock))
    ocr_worker._note_read(False, 18.0)
    ocr_worker._note_read(True, 0.5)
    ocr_worker._note_read(True, 0.7)
    assert logged == []
    ocr_worker._note_read(True, 0.4)
    assert logged == ["Text reader stats: 2 reads on the GPU, 1 on the CPU, 0 GPU loads, "
                      "seconds per read median 0.7, max 18.0"]


def _gpu_loop(monkeypatch, engine):
    """The child's real batch code with fake engines; `engine(number, source)` reads."""
    monkeypatch.setattr(ocr, "_rapidocr_params", lambda key, gpu=False: {})
    _fake_torch(monkeypatch)
    built = []

    def make(params=None):
        number = len(built)
        built.append(number)
        return lambda source: engine(number, source)
    monkeypatch.setitem(sys.modules, "rapidocr", types.SimpleNamespace(RapidOCR=make))
    engines: dict = {}
    assert ocr_worker._load_gpu_engine(engines, "medium:gpu", "medium", 2) == ("ready",)
    return engines, built


def test_a_batch_is_read_by_two_engines_at_once_and_answered_in_order(monkeypatch):
    together = threading.Barrier(2, timeout=10)
    used = []

    def engine(number, source):
        used.append(number)
        together.wait()        # breaks unless two reads are in flight at once
        return _Result(source)
    engines, built = _gpu_loop(monkeypatch, engine)
    kind, replies, count, _why = ocr_worker._serve_many(engines, "medium:gpu", list("abcd"), 2, 2)
    assert (kind, count) == ("many", 2)
    assert [r[1] for r in replies] == [("a",), ("b",), ("c",), ("d",)]
    assert sorted(used) == [0, 0, 1, 1]
    ocr_worker._serve_many(engines, "medium:gpu", list("ab"), 2, 2)
    assert len(built) == 2, "the second engine is kept for the next batch"


def test_a_second_engine_that_does_not_fit_leaves_the_batch_to_one(monkeypatch):
    engines, built = _gpu_loop(monkeypatch, lambda number, source: _Result(source))

    def full(params=None):
        raise MemoryError()
    monkeypatch.setitem(sys.modules, "rapidocr", types.SimpleNamespace(RapidOCR=full))
    _, replies, count, why = ocr_worker._serve_many(engines, "medium:gpu", list("ab"), 2, 2)
    assert count == 1 and why and [r[0] for r in replies] == ["ok", "ok"]


def _loaded_for_batches(helpers, *replies, free=16000, admitted=16000):
    """A ready medium GPU helper whose next replies are `replies`."""
    import vram
    helpers.monkeypatch.setattr(vram, "free_vram_mb", lambda: free)
    helpers.monkeypatch.setattr(vram.memory_headroom, "check_need", lambda *a, **k: None)
    helpers.monkeypatch.setattr(ocr_worker, "_one_engine_until", 0.0)
    helpers.monkeypatch.setattr(ocr_worker, "_admitted_free_mb", admitted)
    gpu = _FakeConn([("ready",), *replies])
    helpers.scripts.append(gpu)
    assert not ocr_worker._gpu_ready("medium")
    assert ocr_worker._gpu_ready("medium")
    return gpu


def _ok(text):
    return ("ok", (text,), None, None)


def _many(*replies, used=2):
    return ("many", list(replies), used, "")


ROOM = ocr_worker.GPU_NEED_MB + ocr_worker.GPU_EXTRA_ENGINE_MB


@pytest.mark.parametrize("admitted, free, engines", [
    (16000, 16000, 2), (16000, ocr_worker.GPU_EXTRA_ENGINE_MB - 1, 1), (16000, None, 1),
    # Room left after one engine's load is not room: that engine still grows when it reads a page.
    (ROOM - 1, 1600, 1), (ROOM, 1600, 2)])
def test_a_batch_asks_for_a_second_engine_only_when_the_card_has_room(helpers, admitted, free, engines):
    gpu = _loaded_for_batches(helpers, _many(_ok("a"), _ok("b"), used=engines), free=free, admitted=admitted)
    assert [r.txts for r in ocr_worker.read_many("medium", ["1", "2"])] == [("a",), ("b",)]
    assert gpu.sent[-1] == ("read_many", "medium:gpu", ["1", "2"], engines)


def test_whole_frames_are_batched_on_one_engine(helpers):
    frame = types.SimpleNamespace(shape=(1080, 1920, 3))
    gpu = _loaded_for_batches(helpers, _many(_ok("a"), used=1))
    ocr_worker.read_many("medium", [frame])
    assert gpu.sent[-1][3] == 1 and ocr_worker._one_engine_until == 0.0


def test_engines_already_built_are_not_measured_for_again_until_they_are_dropped(helpers):
    gpu = _loaded_for_batches(helpers, _many(_ok("a")), _many(_ok("b")), _many(_ok("c"), used=1))
    ocr_worker.read_many("medium", ["1"])
    import vram
    helpers.monkeypatch.setattr(vram, "free_vram_mb", lambda: 0)
    ocr_worker.read_many("medium", ["2"])
    assert gpu.sent[-1][3] == 2
    child, built, ended = ocr_worker._gpu.built
    ocr_worker._gpu.built = (child, built, ended - ocr_worker.EXTRA_ENGINE_IDLE_SECONDS)
    ocr_worker.read_many("medium", ["3"])
    assert gpu.sent[-1][3] == 1


def test_the_helper_drops_its_extra_engines_and_keeps_the_first():
    engines = {"medium:gpu": 1, "medium#1:gpu": 2}
    ocr_worker._drop_extra_engines(engines)
    assert list(engines) == ["medium:gpu"]


def test_out_of_memory_in_a_batch_marks_that_picture_and_drops_to_one_engine(helpers):
    gpu = _loaded_for_batches(helpers, _many(_ok("a"), ("gpu_later",), _ok("c"), ("gpu_later",)))
    done = ocr_worker.read_many("medium", ["1", "2", "3", "4"])
    assert done[1] is ocr_worker.FAULTED and done[2].txts == ("c",) and done[3] is None
    assert gpu.sent[-1] == ("stop",) and ocr_worker._gpu_off_reason is None
    assert "medium" in ocr_worker._gpu_checked_at and ocr_worker._batch_engines([]) == 1


@pytest.mark.parametrize("reply", [_many(("gpu_failed", "CUDNN_STATUS_ALLOC_FAILED"), ("gpu_later",)),
                                   EOFError()])
def test_a_fault_or_crash_under_two_engines_outlasts_the_gpu_off_time(helpers, reply):
    _loaded_for_batches(helpers, reply)
    done = ocr_worker.read_many("medium", ["1", "2"])
    assert done[0] is ocr_worker.FAULTED and done[1] is None
    assert ocr_worker._one_engine_until - time.monotonic() > ocr_worker.GPU_OFF_SECONDS


def test_a_stuck_batch_is_stopped_like_a_stuck_read(helpers):
    _loaded_for_batches(helpers)
    helpers.monkeypatch.setattr(ocr_worker, "READ_TIMEOUT_SECONDS", 0)
    assert ocr_worker.read_many("medium", ["1"]) == [ocr_worker.FAULTED]
    assert ocr_worker._gpu_off_reason and not ocr_worker._gpu.alive()


def test_a_batch_with_gpu_use_turned_off_stops_the_helper_and_reads_nothing(helpers):
    gpu = _loaded_for_batches(helpers)

    def off(key):
        ocr_worker._stop_helper(ocr_worker._gpu)
        return False
    helpers.monkeypatch.setattr(ocr_worker, "_gpu_allowed", off)
    assert ocr_worker.read_many("medium", ["1"]) == [None]
    assert gpu.sent[-1] == ("stop",)


def test_a_jobs_own_process_does_not_batch(monkeypatch):
    monkeypatch.setattr(ocr_worker, "inline", True)
    assert ocr_worker.read_ahead_size() == 0 and ocr_worker.read_many("medium", ["1"]) == [None]
