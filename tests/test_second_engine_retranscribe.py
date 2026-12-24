"""The second engine in Review's gap helper: blank gap lines only, a clear
message when transformers is missing or too old, proposals (never a write) as the
result. The model is faked; no network, no GPU."""

import pytest

import audio_extract
import background_jobs
import second_engine_asr
from core import Line
from lib.errors import InvalidInputError
from services import retranscribe_many_service as svc, transcribe_gap_service
from tests.test_retranscribe_many import _drama, _wait, inline_process_jobs  # noqa: F401  (fixture)


class _FakeEngine:
    heard = {}

    @classmethod
    def load(cls, use_gpu):
        return cls()

    def hear(self, wav_path, language):
        return self.heard.get(self.current, "")


@pytest.fixture
def second_engine(monkeypatch, inline_process_jobs):  # noqa: F811
    monkeypatch.setattr(second_engine_asr, "transformers_problem", lambda: None)
    monkeypatch.setattr(second_engine_asr, "SecondEngine", _FakeEngine)
    from services import model_readiness_service
    monkeypatch.setattr(model_readiness_service, "second_engine_ready", lambda: True)

    def fake_slice(audio_path, start, end, out_path, timeout=None):
        _FakeEngine.current = start
        with open(out_path, "wb") as f:
            f.write(b"slice")
    monkeypatch.setattr(audio_extract, "extract_audio_slice", fake_slice)
    _FakeEngine.heard = {}
    return inline_process_jobs


def _gap_lines(db, did):
    """Two blank gap lines added after the drama's own lines."""
    lines = db.load_line_objects(did)
    n = len(lines)
    lines += [Line(idx=n + i, start=100.0 + i * 3, end=102.0 + i * 3, zh="", en="",
                   flag=transcribe_gap_service.GAP_FLAG,
                   flag_note=transcribe_gap_service.GAP_FLAG_NOTE) for i in range(2)]
    db.save_lines(did, lines, fields=None)
    return [ln.id for ln in db.load_line_objects(did)
            if ln.flag == transcribe_gap_service.GAP_FLAG]


def test_it_proposes_text_for_blank_gap_lines_and_writes_nothing(isolated_db, second_engine):
    did, _ids = _drama(isolated_db)
    gap_ids = _gap_lines(isolated_db, did)
    _FakeEngine.heard = {100.0: "真的嗎", 103.0: ""}
    out = svc.start_retranscribe_many(did, gap_ids, engine="second")
    assert _wait(out["job_id"])["status"] == "done"
    result = svc.get_retranscribe_many_result(did)
    assert result["engine"] == "second"
    assert [p["proposed_zh"] for p in result["proposals"]] == ["真的嗎"]
    assert [f["reason"] for f in result["failures"]] == ["empty"]
    # Still blank and still flagged: the user applies it, or not.
    stored = {ln.id: ln for ln in isolated_db.load_line_objects(did)}
    assert stored[gap_ids[0]].zh == "" and stored[gap_ids[0]].flag == transcribe_gap_service.GAP_FLAG


def test_it_refuses_a_line_that_already_has_text(isolated_db, second_engine):
    did, ids = _drama(isolated_db)
    with pytest.raises(InvalidInputError, match="blank lines added for a gap"):
        svc.start_retranscribe_many(did, [ids[0]], engine="second")


def test_a_missing_or_old_transformers_is_a_plain_sentence(isolated_db, second_engine, monkeypatch):
    did, _ids = _drama(isolated_db)
    gap_ids = _gap_lines(isolated_db, did)
    monkeypatch.setattr(second_engine_asr, "transformers_problem",
                        lambda: "The second engine needs transformers 5.27.0 or newer (this is 5.18.0); update it in Diagnostics.")
    with pytest.raises(InvalidInputError, match="needs transformers 5.27.0"):
        svc.start_retranscribe_many(did, gap_ids, engine="second")
    assert background_jobs.get_status(f"retranscribe_{did}") is None


def test_only_chinese_japanese_and_korean(isolated_db, second_engine):
    did, _ids = _drama(isolated_db)
    gap_ids = _gap_lines(isolated_db, did)
    with pytest.raises(InvalidInputError, match="Chinese, Japanese and Korean"):
        svc.start_retranscribe_many(did, gap_ids, engine="second", language="id")


def test_transformers_problem_names_the_minimum(monkeypatch):
    import importlib.metadata
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "5.18.0")
    assert "5.27.0 or newer (this is 5.18.0)" in second_engine_asr.transformers_problem()
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "5.27.0")
    assert second_engine_asr.transformers_problem() is None


def test_weights_are_read_one_tensor_at_a_time_without_mapping_the_file(tmp_path):
    """from_pretrained maps the whole 4.3 GB file, which took the owner's server down; the
    loader reads each tensor with ordinary reads, renames it by transformers' table and
    refuses a file whose tensors don't fit the model."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    import json
    import struct

    class Rename:
        def rename_source_key(self, key):
            return key.replace("lin_", "linear."), None

    class Tiny(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.model = torch.nn.ModuleDict({"linear": torch.nn.Linear(2, 2)})

    def write(entries):
        header, blob = {}, b""
        for name, tensor in entries.items():
            raw = tensor.numpy().tobytes()
            header[name] = {"dtype": "F32", "shape": list(tensor.shape),
                            "data_offsets": [len(blob), len(blob) + len(raw)]}
            blob += raw
        head = json.dumps(header).encode()
        path = tmp_path / "w.safetensors"
        path.write_bytes(struct.pack("<Q", len(head)) + head + blob)
        return str(path)

    import transformers.conversion_mapping as mapping
    stages = []
    weight, bias = torch.arange(4.0).reshape(2, 2), torch.tensor([5.0, 6.0])
    model = Tiny()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mapping, "get_model_conversion_mapping", lambda m: [Rename()])
        second_engine_asr._read_weights_into(
            model, write({"lin_weight": weight, "lin_bias": bias,
                          "preprocessor.featurizer.fb": weight}), torch, stages.append)
        assert torch.equal(model.model["linear"].weight, weight)
        assert torch.equal(model.model["linear"].bias, bias)
        with pytest.raises(RuntimeError, match="lack 1 tensors"):
            second_engine_asr._read_weights_into(
                model, write({"lin_weight": weight}), torch, stages.append)
        with pytest.raises(RuntimeError, match="no place"):
            second_engine_asr._read_weights_into(
                model, write({"lin_weight": weight, "lin_bias": bias, "stray": bias}),
                torch, stages.append)


def test_the_keep_free_check_knows_the_second_engine():
    import memory_headroom
    vram, ram = memory_headroom.estimate_mb("second_engine", second_engine_asr.NAME)
    assert vram >= 5500 and ram >= 4300


def test_a_gpu_run_of_the_second_engine_is_also_checked_against_free_ram(monkeypatch):
    """The owner's server shares its RAM with other services: free RAM fell 4.7 GB during a GPU
    run, so a free-VRAM check alone let it start with too little."""
    import memory_headroom
    monkeypatch.setattr(memory_headroom, "reserved_mb", lambda memory: 1000)
    free = {"vram": 20000, "ram": 5500}
    monkeypatch.setattr(memory_headroom, "read_memory_mb", lambda memory, at_load=False: (32000, free[memory]))
    with pytest.raises(memory_headroom.HeadroomError, match="RAM"):
        memory_headroom.check("second_engine", second_engine_asr.NAME, True)
    free["ram"] = 8000
    memory_headroom.check("second_engine", second_engine_asr.NAME, True)
