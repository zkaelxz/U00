"""
weights_loader.py -- builds a transformers model on its final device and fills it from a
safetensors file with ordinary reads, one tensor at a time.

from_pretrained maps the whole checkpoint file. On the owner's Windows server that took free
RAM down by 7 GB and stalled for minutes before anything reached the GPU, so models whose
files are several GB load through here instead.
"""

import json
import os
import struct
import time

import applog

_SAFETENSORS_DTYPES = {"BF16": "bfloat16", "F16": "float16", "F32": "float32", "I64": "int64"}
# Audio front-end tables the processor computes itself; the model class never uses them.
_UNUSED_CHECKPOINT_PREFIX = "preprocessor."


def _checkpoint_key_to_model_key(renames, key: str, names: set) -> str:
    """The model's own name for a checkpoint tensor, using transformers' renaming table
    for this architecture so a release that renames layers keeps working."""
    for rename in renames:
        key, _ = rename.rename_source_key(key)
    return key if key in names else "model." + key


def read_weights_into(model, path: str, torch, stage) -> None:
    """Copies every tensor of a safetensors file into the model, one at a time, with ordinary
    reads: the largest tensor is 73 MB, so RAM never holds more than that beside the model.
    Raises when a stored tensor has no place in the model or the model has a stored
    parameter the file lacks, rather than leaving random weights in a built model."""
    from transformers.conversion_mapping import get_model_conversion_mapping
    renames = get_model_conversion_mapping(model)
    targets = {**dict(model.named_parameters(remove_duplicate=False)),
               **dict(model.named_buffers(remove_duplicate=False))}
    names = set(targets)
    persistent = set(model.state_dict())
    loaded = set()
    with open(path, "rb") as handle:
        header_size = struct.unpack("<Q", handle.read(8))[0]
        header = json.loads(handle.read(header_size))
        data_start = 8 + header_size
        entries = sorted(((k, v) for k, v in header.items() if k != "__metadata__"),
                         key=lambda kv: kv[1]["data_offsets"][0])
        for count, (key, info) in enumerate(entries, 1):
            if key.startswith(_UNUSED_CHECKPOINT_PREFIX):
                continue
            name = _checkpoint_key_to_model_key(renames, key, names)
            if name not in targets:
                raise RuntimeError(f"The model's weights have a tensor ({key}) this "
                                   "transformers version has no place for; update the app.")
            begin, end = info["data_offsets"]
            handle.seek(data_start + begin)
            raw = bytearray(handle.read(end - begin))
            dtype = getattr(torch, _SAFETENSORS_DTYPES[info["dtype"]])
            tensor = torch.frombuffer(raw, dtype=dtype) if raw else torch.empty(0, dtype=dtype)
            with torch.no_grad():
                targets[name].copy_(tensor.reshape(info["shape"]))
            loaded.add(name)
            if count % 500 == 0:
                stage(f"{count} of {len(entries)} tensors read")
    # A tied weight (an output head sharing the embedding) is one tensor under two names and
    # is stored once.
    loaded_tensors = {id(targets[n]) for n in loaded}
    missing = sorted(n for n in persistent - loaded if id(targets[n]) not in loaded_tensors)
    if missing:
        raise RuntimeError(f"The model's weights lack {len(missing)} tensors "
                           f"(first: {missing[0]}); the download may be incomplete.")



def load_model(auto_class, repo: str, revision: str, offline: dict, device: str, dtype,
               label: str, folder: str | None = None):
    """The model of `repo` with its weights on `device` in `dtype`, never holding the file or a
    second copy of the weights in RAM. A log line per stage shows where a slow load is.
    `folder` is a local snapshot folder holding config.json and model.safetensors, for a repo
    that keeps the model in a subfolder; the hub is then not asked."""
    import huggingface_hub
    import torch
    from transformers import AutoConfig
    log = applog.get_logger()
    started = time.monotonic()

    def stage(text: str) -> None:
        log.info("%s load: %s (%.0f s)", label, text, time.monotonic() - started)

    if folder:
        config = AutoConfig.from_pretrained(folder, revision=revision)
        weights = os.path.join(folder, "model.safetensors")
    else:
        config = AutoConfig.from_pretrained(repo, revision=revision, **offline)
        weights = huggingface_hub.hf_hub_download(
            repo, "model.safetensors", revision=revision, **offline)
    stage("files found")
    with torch.device(device):
        model = auto_class.from_config(config, dtype=dtype)
    stage(f"empty model built on {device}")
    read_weights_into(model, weights, torch, stage)
    model.tie_weights()
    stage("weights loaded")
    return model.eval()
