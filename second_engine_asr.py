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
from typing import Optional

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


class SecondEngine:
    def __init__(self, model, processor):
        self.model = model
        self.processor = processor

    @classmethod
    def load(cls, use_gpu: bool) -> "SecondEngine":
        problem = transformers_problem()
        if problem:
            raise qwen3_native.TransformersUnavailableError(problem)
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
        memory_headroom.before_load("second_engine", NAME, use_gpu, False)
        offline = {"local_files_only": True} if model_offline.active() else {}
        with model_pins.fetching(REPO):
            processor = AutoProcessor.from_pretrained(
                REPO, revision=model_pins.revision(REPO), **offline)
            # Loaded in the stored dtype (bfloat16), so the weights stay memory-mapped
            # from the file. Asking for float16 here made transformers convert the whole
            # model in RAM first: measured 4.4 GB private plus 4.2 GB of file pages, against
            # 0.4 GB private when left as stored, and the owner's server ran out of RAM.
            model = AutoModelForSpeechSeq2Seq.from_pretrained(
                REPO, revision=model_pins.revision(REPO), dtype="auto", **offline)
        # One parameter at a time (the largest is 73 MB), so no full second copy exists in RAM.
        target = qwen3_native.pick_dtype(torch, use_gpu)
        return cls(model.to("cuda" if use_gpu else "cpu", dtype=target).eval(), processor)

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
