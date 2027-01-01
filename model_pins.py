"""model_pins.py -- the one table of tested Hugging Face model revisions.

Every model Baihe downloads from the Hub (Whisper sizes, Qwen3-ASR and its
aligner, the OCR and scanlate models) is fetched and loaded at exactly the
commit recorded here, never at a branch: a branch can move to files nobody
has tested. A repo missing from the table is an error, not a quiet fall back
to the newest files, and tests/test_model_pins.py fails when a loader names a
repo with no pin. Not pinned yet: pyannote diarization (gated, the owner's
own token; CC-BY-4.0 weights), classic PaddleOCR (PaddleX fetches its models by
name, with no revision), SenseVoice (ModelScope), the vocal separator and the frozen dub
models.

Model terms (Hub model cards' `license:` tag, read 2026-11-17, plus the notes
below) are permissive (MIT, Apache-2.0) except where a comment beside a pin
says otherwise. Outside this table: torchaudio's MMS_FA forced aligner
(word_align.py) is Meta's MMS, CC-BY-NC 4.0 (non-commercial; facebookresearch/
fairseq examples/mms README, "License"); SenseVoice (funasr) weights are under
the FunASR Model Open Source License (modelscope/FunASR MODEL_LICENSE).

To move a pin: test the new revision on real audio or pages first, then
change its hash here; downloads already on disk at the old revision are not
used for it.
"""

import contextlib

# repo id -> full commit hash. Revisions were the repos' main branch on
# 2026-10-14; see the PR that added this table for where each was tested.
REVISIONS = {
    # faster-whisper sizes (faster_whisper.utils._MODELS names these repos).
    "Systran/faster-whisper-tiny": "d90ca5fe260221311c53c58e660288d3deb8d356",
    "Systran/faster-whisper-base": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    "Systran/faster-whisper-small": "536b0662742c02347bc0e980a01041f333bce120",
    "Systran/faster-whisper-medium": "08e178d48790749d25932bbc082711ddcfdfbc4f",
    "Systran/faster-whisper-large-v3": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
    # Older sizes a title may still have stored (transcribe_options_service).
    "Systran/faster-whisper-large-v2": "f0fe81560cb8b68660e564f55dd99207059c092e",
    "Systran/faster-whisper-large-v1": "b07c8d4be0be90092aa01a29c975077acb8d15c9",
    # Renamed on the Hub to dropbox-dash/faster-whisper-large-v3-turbo; the old
    # name still resolves and is the one faster-whisper's own table uses.
    "mobiuslabsgmbh/faster-whisper-large-v3-turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
    # Japanese CTranslate2 builds offered as whisper_models.PINNED_CT2_REPOS.
    # whisper-ja-1.5B-ct2 declares no licence on its card (docs/asr-experiments.md);
    # anime-whisper's card says MIT, but its training data (Galgame speech datasets)
    # forbids commercial use of models trained on it, so treat it as non-commercial.
    "TransWithAI/whisper-ja-1.5B-ct2": "1527314b14da5bdf0d14e7328649d4fa26840188",
    "quantumcookie/anime-whisper-ct2-fp16": "8ad0b0053dd0af6e108eea290e6f50a3aea49008",
    # Chinese (Taiwanese Mandarin) CTranslate2 build offered as whisper_models.PINNED_CT2_REPOS.
    "phate334/Breeze-ASR-25-ct2": "ac4ec98cf46e00218e29e704b3181a2d7bd94f77",
    # Thai (Thonburian Whisper, Apache-2.0), run through transformers by text_only_whisper;
    # the revision the owner's Thai stream test used (2026-11-25).
    "biodatlab/whisper-th-large-v3-combined": "ba7197f618400e41b4826c18b2f48e0bc45ed3ca",
    # NVIDIA Nemotron-3-Diarization (diarize_nemotron), OpenMDW-1.1; the download fetches only config, processor
    # config and model.safetensors, never the .nemo or .gguf copies in the same repo.
    "nvidia/Nemotron-3-Diarization": "52a432672732425e4c19765b9fec9b5810e6f4ba",
    # Qwen3-ASR and the forced aligner (qwen3_native).
    "Qwen/Qwen3-ASR-0.6B-hf": "7f1569a48a89f3e3f4dc3a5c9d28bddd903bc76c",
    "Qwen/Qwen3-ASR-1.7B-hf": "bcd2b5b7f32b480ab5790554cfa8347f246a14f3",
    "Qwen/Qwen3-ForcedAligner-0.6B-hf": "c07281df297b9905d24a508279258cccf987a064",
    # FuseAlign weights (fuse_retime), Apache-2.0: the checkpoint and revision of the owner's listening test
    # (2027-01-01). The code that runs them is vendored in fusealign/, so no remote code is loaded.
    "Zyphra/fusealign": "a4d58de4f0c6aff1e00f36e27bc58c901a39c359",
    # Cohere Transcribe 2.0 (second_engine_asr), Apache-2.0, not gated; commit read from the Hub API 2026-12-24,
    # not yet run on real audio here (the V100 proof of the Review gap helper is what tests it).
    "CohereLabs/cohere-transcribe-2.0": "e7a14c47621a0b2f905fe22e42f601ac0e218201",
    # OCR (image_ocr/ocr.py) and scanlate (scanlate/scanlate_detect.py, scanlate/scanlate_lama.py).
    "jzhang533/PaddleOCR-VL-For-Manga": "1e8aa5f1dd90cc86fe9137c9c0b26ebde613cfe8",
    "PaddlePaddle/PaddleOCR-VL": "7fa00a8c55b735ba51ba49a9058f3f9c57a99a11",
    "Qwen/Qwen3-VL-4B-Instruct": "ebb281ec70b05090aa6165b016eac8ec08e71b17",
    "Qwen/Qwen3-VL-8B-Instruct": "0c351dd01ed87e9c1b53cbc748cba10e6187ff3b",
    "kha-white/manga-ocr-base": "aa6573bd10b0d446cbf622e29c3e084914df9741",
    # Hayai OCR (Apache-2.0). Its model repo ships the Python the app runs (trust_remote_code), so the
    # commit that was tested is the only one loaded. Its vision config is fetched by the repo's own code
    # from the SigLIP2 repo by name and can't be pinned from here.
    "JustANormalTinkerer/hayai-ocr-v2.7-supernova": "90fc61482c33858ee9ea227cd797f6fdff33345c",
    # manga-ocr-ar (CC BY-NC-SA 4.0, personal use only; its infer.py is imported from this commit). The
    # card calls it an experimental preview whose weights may change, so only this commit is loaded.
    # PaddleOCR-VL 1.8 manga fine-tune (Apache-2.0; only its v1.2 folder is loaded, which the owner's side-by-side test preferred to v1.1).
    "sorryhyun/paddleocr-vl-1.8-manga-ft": "0c98ed584afb246dadb7ab69af5df31e5c4f5764",
    "muscgab/manga-ocr-ar-experimental": "20208154a8d34dc6e5fc13ba81bc35f0a2f1a26e",
    "ogkalu/comic-text-and-bubble-detector": "16e8a622f91fabc6b5b65c96d32d1183f8843546",
    # LaMa manga inpainting weights (MIT per the model card; a fine-tune of Big-LaMa, scanlate/NOTICE-lama.txt).
    "mayocream/lama-manga": "f91c85b26913b3e83f9877867b4c336da3675238",
    "mayocream/koharu-text-sam-ts-l": "5dd97423e0fbf2404264979136d47e8101144046",
    # Koharu high-res layout detector (scanlate_koharu), Apache-2.0; its NOTICE says it was trained on
    # Manga109 images, which carry their own terms. The revision of the owner's A/B gate (2026-12-01).
    "mayocream/koharu-layout-highres": "68077eb09401a46e548190ff2786bd405113ea8b",
    # Koharu layout 3 release candidate (scanlate_layout_addon): the revision of the owner's side-by-side
    # test (2026-12-26). Its backbone is under Meta's DINOv3 License, which the owner accepted; the
    # detector code is Apache-2.0 and its koharu_layout.py is imported, so only this commit is loaded.
    "mayocream/koharu-layout-3-rc": "7967b2ae8d6a79de0b21ca0181f163f274b33b1b",
}


class UnpinnedModelError(RuntimeError):
    """A loader asked for a repo with no tested revision."""


def revision(repo_id: str) -> str:
    try:
        return REVISIONS[repo_id]
    except KeyError:
        raise UnpinnedModelError(
            f"{repo_id} has no tested version recorded, so Baihe will not download it.") from None


def revision_gone_message(repo_id: str) -> str:
    return (f"The tested version of {repo_id} could not be found on Hugging Face, so nothing "
            "was downloaded. Baihe does not fall back to a newer, untested version; a Baihe "
            "update that pins a new version is needed.")


class RevisionGone(RuntimeError):
    """The pinned commit is no longer on the Hub; the message says so plainly."""


@contextlib.contextmanager
def fetching(repo_id: str):
    """Turns a vanished pinned revision, however deep the loader wrapped it, into
    RevisionGone with a plain message."""
    try:
        yield
    except Exception as exc:
        if is_revision_gone(exc):
            raise RevisionGone(revision_gone_message(repo_id)) from exc
        raise


def is_revision_gone(exc: BaseException) -> bool:
    """huggingface_hub's RevisionNotFoundError, matched by name so callers need
    not import huggingface_hub to check."""
    return any(type(e).__name__ == "RevisionNotFoundError" for e in _chain(exc))


def _chain(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__
