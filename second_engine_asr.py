"""
second_engine_asr.py -- Cohere Transcribe 2.0 through transformers, used only
to propose text for blank gap lines that Whisper left empty.

Whisper drops quiet or short lines inside the model, so re-hearing a gap with
Whisper often returns nothing; this engine hears nearly every stretch but
repeats or invents words, which is why it never replaces text and its output
reaches the user only as a proposal on a line that already carries the
gap_untranscribed flag ("check the text"). Whole-transcript merging was
measured worse than Whisper alone, so there is no such mode.
"""

import importlib.metadata
import json
import struct
import time
from typing import Optional

import applog
import memory_headroom
import model_pins
import qwen3_native
from lib import model_offline

REPO = "CohereLabs/cohere-transcribe-2.0"
NAME = "cohere-transcribe-2.0"
# Its processor class (apply_transcription_request) first ships in this release.
MIN_TRANSFORMERS = (5, 27, 0)
# Weights only (model.safetensors); the repo's fp8 copy and test audio are not fetched.
APPROX_DOWNLOAD_GB = 4.5
# The only source languages the app transcribes that this model lists.
LANGUAGES = ("zh", "ja", "ko")


def transformers_problem() -> Optional[str]:
    """None when the installed transformers can run the model, else a plain
    sentence saying what to do."""
    need = ".".join(str(n) for n in MIN_TRANSFORMERS)
    try:
        version = importlib.metadata.version("transformers")
    except importlib.metadata.PackageNotFoundError:
        return (f"The second engine needs transformers {need} or newer, which isn't installed; "
                "install it in Diagnostics.")
    if qwen3_native.version_older_than(version, MIN_TRANSFORMERS):
        return (f"The second engine needs transformers {need} or newer (this is {version}); "
                "update it in Diagnostics.")
    return None


_SAFETENSORS_DTYPES = {"BF16": "bfloat16", "F16": "float16", "F32": "float32", "I64": "int64"}
# Audio front-end tables the processor computes itself; the model class never uses them.
_UNUSED_CHECKPOINT_PREFIX = "preprocessor."


def _checkpoint_key_to_model_key(renames, key: str, names: set) -> str:
    """The model's own name for a checkpoint tensor, using transformers' renaming table
    for this architecture so a release that renames layers keeps working."""
    for rename in renames:
        key, _ = rename.rename_source_key(key)
    return key if key in names else "model." + key


def _read_weights_into(model, path: str, torch, stage) -> None:
    """Copies every tensor of a safetensors file into the model, one at a time, with ordinary
    reads: the largest tensor is 73 MB, so RAM never holds more than that beside the model.
    Raises when a stored tensor has no place in the model or the model has a stored
    parameter the file lacks, rather than leaving random weights in a built model."""
    from transformers.conversion_mapping import get_model_conversion_mapping
    renames = get_model_conversion_mapping(model)
    targets = {**dict(model.named_parameters()), **dict(model.named_buffers())}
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
                raise RuntimeError(f"The second engine's weights have a tensor ({key}) this "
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
    # proj_out shares the embedding, which tie_weights() restores after this.
    missing = sorted(n for n in persistent - loaded if n != "proj_out.weight")
    if missing:
        raise RuntimeError(f"The second engine's weights lack {len(missing)} tensors "
                           f"(first: {missing[0]}); the download may be incomplete.")


class SecondEngine:
    def __init__(self, model, processor):
        self.model = model
        self.processor = processor

    @classmethod
    def load(cls, use_gpu: bool) -> "SecondEngine":
        problem = transformers_problem()
        if problem:
            raise qwen3_native.TransformersUnavailableError(problem)
        import huggingface_hub
        import torch
        from transformers import AutoConfig, AutoModelForSpeechSeq2Seq, AutoProcessor
        memory_headroom.before_load("second_engine", NAME, use_gpu, False)
        log = applog.get_logger()
        offline = {"local_files_only": True} if model_offline.active() else {}
        revision = model_pins.revision(REPO)
        started = time.monotonic()

        def stage(text: str) -> None:
            log.info("second engine load: %s (%.0f s)", text, time.monotonic() - started)

        with model_pins.fetching(REPO):
            processor = AutoProcessor.from_pretrained(REPO, revision=revision, **offline)
            config = AutoConfig.from_pretrained(REPO, revision=revision, **offline)
            weights = huggingface_hub.hf_hub_download(
                REPO, "model.safetensors", revision=revision, **offline)
        stage("files found")
        device = "cuda" if use_gpu else "cpu"
        # The model is built on its final device and read tensor by tensor with plain file
        # reads. from_pretrained maps the whole 4.3 GB file, and on the owner's Windows server
        # that took free RAM down by 7 GB and stalled for minutes before anything reached the
        # GPU, so the file is never mapped here.
        with torch.device(device):
            model = AutoModelForSpeechSeq2Seq.from_config(
                config, dtype=qwen3_native.pick_dtype(torch, use_gpu))
        stage(f"empty model built on {device}")
        _read_weights_into(model, weights, torch, stage)
        model.tie_weights()
        stage("weights loaded")
        return cls(model.eval(), processor)

    def hear(self, wav_path: str, language: str) -> str:
        """The text of one short wav window, "" when the model wrote nothing."""
        import torch
        inputs = self.processor.apply_transcription_request(wav_path, language=language)
        inputs = inputs.to(self.model.device, dtype=self.model.dtype)
        with torch.inference_mode():
            outputs = self.model.generate(**inputs)
        decoded = self.processor.decode(
            outputs, skip_special_tokens=True, audio_chunk_index=inputs["audio_chunk_index"])
        return (decoded[0] if decoded else "").strip()
