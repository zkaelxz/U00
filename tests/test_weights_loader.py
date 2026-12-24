"""Tests for weights_loader: tensor-by-tensor reading of a safetensors file into a built model."""

import pytest

import weights_loader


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
        weights_loader.read_weights_into(
            model, write({"lin_weight": weight, "lin_bias": bias,
                          "preprocessor.featurizer.fb": weight}), torch, stages.append)
        assert torch.equal(model.model["linear"].weight, weight)
        assert torch.equal(model.model["linear"].bias, bias)
        with pytest.raises(RuntimeError, match="lack 1 tensors"):
            weights_loader.read_weights_into(
                model, write({"lin_weight": weight}), torch, stages.append)
        with pytest.raises(RuntimeError, match="no place"):
            weights_loader.read_weights_into(
                model, write({"lin_weight": weight, "lin_bias": bias, "stray": bias}),
                torch, stages.append)


def test_a_local_snapshot_folder_is_read_without_asking_the_hub(tmp_path, monkeypatch):
    """A repo that keeps its model in a subfolder is loaded from the snapshot folder."""
    pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    pytest.importorskip("huggingface_hub")
    seen = {}
    monkeypatch.setattr(transformers.AutoConfig, "from_pretrained",
                        staticmethod(lambda where, **kw: seen.setdefault("config", where) or "cfg"))
    monkeypatch.setattr(weights_loader, "read_weights_into",
                        lambda model, path, torch, stage: seen.setdefault("weights", path))

    class Auto:
        @staticmethod
        def from_config(config, dtype=None):
            class Model:
                def tie_weights(self): pass
                def eval(self): return self
            return Model()
    weights_loader.load_model(Auto, "owner/repo", "rev", {}, "cpu", None, "test", folder=str(tmp_path))
    assert seen == {"config": str(tmp_path), "weights": str(tmp_path / "model.safetensors")}
