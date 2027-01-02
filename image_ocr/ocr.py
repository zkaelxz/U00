"""
ocr.py -- extracts text from image-based novel/manga pages (some
platforms serve chapters as image scans rather than selectable text,
specifically to block copy/paste). Feeds into the novel-narration
pipeline as if it were pasted text.

Backends:
  - tesseract: general-purpose, supports Chinese/Japanese/Korean with
    the right language pack. Easiest to install.
  - paddle: higher-accuracy Chinese specifically.
  - hayai_ocr: SigLIP2 + GQA decoder, trained on manga; supports
    ja/zh/ko/en. Higher accuracy than manga_ocr. Default for Japanese.
  - manga_ocr: purpose-built for Japanese manga speech bubbles/vertical
    text -- noticeably better than Tesseract on stylized fonts and bubble
    layouts, Japanese only. Fallback when hayai_ocr is not installed.
  - paddle_vl_18: slow PaddleOCR-VL 1.8 manga fine-tune (Korean, Japanese, Chinese);
    opt-in, never chosen by Auto.
  - manga_ocr_ar: experimental Japanese manga reader (CC BY-NC-SA 4.0, so
    personal use only). Opt-in; never chosen by Auto.
"""

import contextlib
import functools
import hashlib
import importlib.util
import os
import re
import shutil
import sys
import threading
import time
from typing import Any, NamedTuple, Optional

import model_activity
import model_pins
import whisper_hallucination
from image_ocr import ocr_layout
from lib import device_use, proc

# Tesseract language codes per source language. "zh" defaults to
# Simplified -- see resolve_tesseract_lang() for the Traditional variant.
TESSERACT_LANG = {"zh": "chi_sim", "ja": "jpn", "ko": "kor"}
TESSERACT_LANG_ZH_TRADITIONAL = "chi_tra"

# Korean balloons: Hayai OCR reads the text, RapidOCR keeps judging stamps, Latin lettering and empty boxes
# (scanlate._ocr_scored). Only Auto picks it; the saved OCR backend "rapidocr" is RapidOCR alone.
KO_HAYAI_BACKEND = "rapidocr+hayai"
RAPIDOCR_FAMILY = ("rapidocr", KO_HAYAI_BACKEND)

# Shared with the UI: Settings' own default-backend picker and Scanlate's
# per-page override both offer the same choices, from this one list.
OCR_BACKEND_OPTIONS = ["auto", "hayai_ocr", "manga_ocr", "manga_ocr_ar", "paddle", "paddle_vl_manga", "paddle_vl_18", "rapidocr", "tesseract"]

# Burned-in video captions only: manga_ocr and paddle_vl_manga are trained on
# manga bubbles, so they are not offered here.
# "claude" is the paid read of whole frames (image_ocr/claude_read.py), never picked by Auto.
CLAUDE_READ_BACKEND = "claude"
HARDSUB_OCR_BACKEND_OPTIONS = ["tesseract", "paddle", "rapidocr", "qwen3_vl_4b", "qwen3_vl_8b", "auto",
                               CLAUDE_READ_BACKEND]

# Vision-model readers for burned-in captions, never picked by Auto: a vision model can
# return fluent text that is not on the frame, which OCR's garbled output never does.
QWEN3_VL_REPOS = {"qwen3_vl_4b": "Qwen/Qwen3-VL-4B-Instruct", "qwen3_vl_8b": "Qwen/Qwen3-VL-8B-Instruct"}


# Seconds between the video frames a burned-in caption read samples. At 1 s, captions shown
# between two samples were missed; 0.5 s caught more of them in hand-checked videos.
DEFAULT_HARDSUB_INTERVAL_SEC = 0.5


def default_hardsub_backend(source_language: str) -> str:
    """Auto for Chinese, Korean and Japanese, so RapidOCR (on real hard-sub frames it read Chinese
    captions as well as PaddleOCR and kept lines whole where PaddleOCR split them) is used
    only where installed and a title that read fine on PaddleOCR or Tesseract still does.
    Tesseract stays the last fallback and an explicit choice; it is optional and a manual install."""
    return "auto" if source_language in ("zh", "ko", "ja") else "tesseract"


def auto_ocr_backend(source_language: str, without_hayai: bool = False) -> str:
    """
    Default OCR backend by source language: hayai_ocr for Japanese when
    installed (SigLIP2 encoder, ja/zh/ko/en, higher accuracy than
    manga_ocr on JMangaBench), falling back to manga_ocr.  Korean balloons:
    Hayai OCR's read beside RapidOCR's (KO_HAYAI_BACKEND), RapidOCR alone without Hayai.  RapidOCR for
    Chinese (PP-OCRv6 and its Korean recognizer matched
    PaddleOCR on real pages without PaddleOCR's numpy and OpenCV
    downgrades).

    Always overridable manually -- this only picks the default; see
    scanlate.ocr_box_region()'s own `backend` parameter.
    """
    if source_language == "ja":
        return "manga_ocr" if without_hayai or not hayai_usable() else "hayai_ocr"
    if source_language in ("zh", "ko"):
        # Callers don't pass an installed-check, so a PC without RapidOCR must not be sent to it.
        if backend_problem("rapidocr") is None:
            if source_language == "ko" and not without_hayai and hayai_usable():
                return KO_HAYAI_BACKEND
            return "rapidocr"
        return "paddle" if backend_problem("paddle") is None else "tesseract"
    return "tesseract"


def resolve_tesseract_lang(source_language: str, chinese_script: str = "simplified") -> str:
    """chinese_script only matters for "zh" -- ja/ko ignore it. Traditional
    Chinese content (Taiwan, Hong Kong) needs Tesseract's chi_tra language
    pack; running chi_sim against it OCRs badly since the two scripts share
    only some characters.
      Ubuntu: sudo apt install tesseract-ocr-chi-tra
      macOS/Windows: the tesseract-lang / language-selection installer
        already covers this -- select Chinese (Traditional) during setup.
    """
    if source_language == "zh" and chinese_script == "traditional":
        return TESSERACT_LANG_ZH_TRADITIONAL
    return TESSERACT_LANG.get(source_language, "chi_sim")


_TESSERACT_CMD_LOCK = threading.Lock()

# The cached PaddleOCR / PaddleOCR-VL / manga-ocr models are shared by every
# caller (Scanlate, the novel OCR job, the extension bridge, hardsub OCR), and
# not all of them hold scanlate_pages_service.pipeline_lock(): a first load
# could build a model twice and two inferences could share one model at once.
# Lock order: pipeline_lock() first when a caller holds it, then this one.
# Nothing run under this lock takes another lock, so the order never inverts.
_MODEL_LOCK = threading.Lock()


# One page should take seconds; a tesseract that hangs on a damaged image
# would otherwise stall a whole chapter job that Cancel cannot reach.
TESSERACT_PAGE_TIMEOUT_SECONDS = 120


def extract_text_tesseract(image_path: str, lang: str = "chi_sim", psm: int = 6,
                            tesseract_cmd: str | None = None, on_timeout=None) -> str:
    """Requires: `pip install pytesseract pillow` + the Tesseract binary
    itself installed system-wide, with the matching language pack.
      macOS:   brew install tesseract tesseract-lang
      Ubuntu:  sudo apt install tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-jpn tesseract-ocr-kor
      Windows: https://github.com/UB-Mannheim/tesseract/wiki (select
               the languages you need during install)

    psm=6 ("single uniform block of text") is set explicitly rather than
    left at Tesseract's own default (PSM 3, "fully automatic page
    segmentation"): confirmed by direct testing that PSM 3 can silently
    drop the last character of a short, single-line CJK image -- exactly
    the shape of a cropped hardsub caption band, and not rare enough on
    novel/manga page scans either to leave on the default.

    on_timeout: called when the page timed out and was dropped.

    tesseract_cmd: optional full path to the tesseract binary
    (e.g. "C:\\Program Files\\Tesseract-OCR\\tesseract.exe"). The Windows
    installer doesn't always add itself to PATH, which pytesseract has no
    way to detect on its own -- it just raises TesseractNotFoundError
    with no hint of the actual cause. Set once in Settings -> OCR rather
    than editing a system PATH variable by hand.
    """
    import pytesseract
    from PIL import Image
    # pytesseract only reads a module-level tesseract_cmd. Set it for this
    # call and put it back after, under a lock, so one run's path never
    # leaks into a later or concurrent run.
    with _TESSERACT_CMD_LOCK:
        previous = pytesseract.pytesseract.tesseract_cmd
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        try:
            return pytesseract.image_to_string(Image.open(image_path), lang=lang,
                                                config=f"--psm {psm}",
                                                timeout=TESSERACT_PAGE_TIMEOUT_SECONDS)
        except RuntimeError as exc:
            # pytesseract signals a timeout as a bare RuntimeError; the page
            # is lost but the rest of the chapter is still worth reading.
            if "timeout" not in str(exc).lower():
                raise
            if on_timeout is not None:
                on_timeout()
            return ""
        finally:
            pytesseract.pytesseract.tesseract_cmd = previous


_PADDLE_LANG_BY_SOURCE = {"zh": "ch", "ko": "korean"}

# Pinned for lang="ch" so the real-model check can tell, without loading
# anything, whether the exact models this call needs are already on disk;
# left to PaddleX the choice shifts with its version and a leftover folder
# from another version would look like the right one.
_PADDLE_CH_MODELS = {
    "text_detection_model_name": "PP-OCRv5_server_det",
    "text_recognition_model_name": "PP-OCRv5_server_rec",
    "textline_orientation_model_name": "PP-LCNet_x1_0_textline_ori",
}


def extract_text_paddle(image_path: str, lang: str = "ch") -> str:
    """Higher-accuracy alternative to Tesseract for Chinese (lang="ch",
    the default) and, since OCR auto-routing added it as
    Korean's own default backend, Korean (lang="korean") too.
    Requires: `pip install paddleocr paddlepaddle` (heavier install,
    downloads its own detection/recognition models on first use).

    PaddleOCR rewrote its API in 3.x: PaddleOCR(...).ocr(path, cls=True)
    returning [[(box, (text, confidence)), ...]] per page is gone --
    `pip install paddleocr` installs 3.x today, and the old call raises
    TypeError immediately (confirmed by direct testing). 3.x instead
    exposes .predict(path), returning a list of result objects with a
    rec_texts list. enable_mkldnn=False works around a separate, real
    inference crash (NotImplementedError from the oneDNN backend on at
    least one tested CPU) -- costs some speed, but avoids failing outright
    on affected machines.

    A separate PaddleOCR instance is cached per language, since the
    language is fixed at construction time, not passed per call.
    """
    from paddleocr import PaddleOCR
    global _paddle_instances
    with _MODEL_LOCK:
        if "_paddle_instances" not in globals():
            globals()["_paddle_instances"] = {}
        instances = globals()["_paddle_instances"]
        if lang not in instances:
            instances[lang] = PaddleOCR(
                use_doc_orientation_classify=False, use_doc_unwarping=False,
                use_textline_orientation=True, lang=lang, enable_mkldnn=False,
                **(_PADDLE_CH_MODELS if lang == "ch" else {}))
        result = instances[lang].predict(image_path)
    lines = []
    for page in result:
        lines.extend(page.get("rec_texts", []))
    return "\n".join(lines)


def paddle_lines(image, lang: str = "zh", scale: float = 1.0) -> list:
    """Every text line paddle finds on the page (a BGR array, decoded by the
    caller with Pillow so a non-ASCII Windows path and the stored pixel grid
    both hold) as (text, confidence, (x, y, w, h)) in full-page pixels. `scale`
    shrinks the page for detection only: paddle runs out of memory on a
    full-height webtoon page."""
    import cv2
    from paddleocr import PaddleOCR
    paddle_lang = _PADDLE_LANG_BY_SOURCE.get(lang, "ch")
    device_use.note("PaddleOCR page read", "CPU")
    with _MODEL_LOCK:
        instances = globals().setdefault("_paddle_line_instances", {})
        if paddle_lang not in instances:
            instances[paddle_lang] = PaddleOCR(
                use_doc_orientation_classify=False, use_doc_unwarping=False,
                use_textline_orientation=True, lang=paddle_lang, enable_mkldnn=False,
                text_det_limit_side_len=1280, text_det_limit_type="max",
                **(_PADDLE_CH_MODELS if paddle_lang == "ch" else {}))
        source = image
        if scale < 1.0:
            source = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        result = instances[paddle_lang].predict(source)
    lines = []
    for page in result:
        texts, scores = page.get("rec_texts", []), page.get("rec_scores", [])
        polys = page.get("rec_polys")
        # dt_polys also lists the boxes whose text was dropped, so pairing it
        # with the texts by position would put a line's text on another box.
        if polys is None or len(polys) != len(texts) or len(scores) != len(texts):
            continue
        for text, conf, poly in zip(texts, scores, polys):
            xs, ys = [p[0] / scale for p in poly], [p[1] / scale for p in poly]
            lines.append((text, float(conf),
                          (int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys)))))
    return lines


# The wheel's default recognizer has no Korean; this one is fetched once through
# lib.http and handed to RapidOCR by path, so RapidOCR's own downloader never runs.
# Pinned to the rapidocr release the URL names so the checksum stays valid.
RAPIDOCR_KOREAN_MODEL = {
    "file": "korean_PP-OCRv5_rec_mobile.onnx",
    "url": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
            "onnx/PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile.onnx"),
    "sha256": "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b",
    "max_bytes": 32 * 1024 * 1024,
}
# Comic and novel pages read with the larger PP-OCRv6 pair: on real Chinese pages and
# captions it fixed misreads the wheel's small pair made, at about 3x the time per page,
# which a chapter can afford and a video's thousand frames can't (hard-sub stays small).
RAPIDOCR_MEDIUM_DET_MODEL = {
    "file": "PP-OCRv6_det_medium.onnx",
    "url": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
            "onnx/PP-OCRv6/det/PP-OCRv6_det_medium.onnx"),
    "sha256": "92078b7355007ccfffcd4c8cd441a3afd4538904d06881b29a155e1e679907c2",
    "max_bytes": 96 * 1024 * 1024,
}
RAPIDOCR_MEDIUM_REC_MODEL = {
    "file": "PP-OCRv6_rec_medium.onnx",
    "url": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
            "onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx"),
    "sha256": "eef444829dbbe18d7fea59a3f6eb75647518d2b3a9568d27c92e42940204894b",
    "max_bytes": 128 * 1024 * 1024,
}
# The same PP-OCRv6 medium weights as PyTorch files, so pages can be read on the GPU through
# the app's own torch without onnxruntime's GPU build (only the optional Korean install uses it).
# The PyTorch recognizer has no character list inside it, hence the separate dictionary.
# On 5 real Chinese pages (150 lines) both read exactly the same text.
RAPIDOCR_TORCH_MEDIUM_DET_MODEL = {
    "file": "PP-OCRv6_det_medium.pth",
    "url": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
            "torch/PP-OCRv6/det/PP-OCRv6_det_medium.pth"),
    "sha256": "40c40ff2d432888f53697d73b37d8b280c65ad66696d6412834a90b40cebc81d",
    "max_bytes": 96 * 1024 * 1024,
}
RAPIDOCR_TORCH_MEDIUM_REC_MODEL = {
    "file": "PP-OCRv6_rec_medium.pth",
    "url": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
            "torch/PP-OCRv6/rec/PP-OCRv6_rec_medium.pth"),
    "sha256": "c2a2a7aa73892e1efc90cccd2aecc7e670ce01610490bbef7626abb3a3df52aa",
    "max_bytes": 128 * 1024 * 1024,
}
RAPIDOCR_MEDIUM_DICT = {
    "file": "ppocrv6_dict.txt",
    "url": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
            "paddle/PP-OCRv6/rec/PP-OCRv6_rec_medium/ppocrv6_dict.txt"),
    "sha256": "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d",
    "max_bytes": 1024 * 1024,
}
_RAPIDOCR_DOWNLOAD_TIMEOUT = (15, 60)
_RAPIDOCR_DOWNLOAD_DEADLINE = 15 * 60
# Separate from _MODEL_LOCK so a slow download doesn't hold every other OCR model's inference.
_RAPIDOCR_DOWNLOAD_LOCK = threading.Lock()


class RapidOcrModelUnavailable(RuntimeError):
    """The extra model could not be fetched; the message is short and has no URL or path."""


def rapidocr_model_path(spec: dict) -> str:
    import os
    import portable
    return os.path.join(portable.data_dir(), "model_cache", "rapidocr", spec["file"])


def ensure_rapidocr_model(spec: dict) -> str:
    """The model's local path, downloading it first if it is missing. Checked against its
    SHA-256 before it is put in place, so a cut or tampered download is never loaded."""
    import hashlib
    import os
    import tempfile
    from lib import http, model_offline
    path = rapidocr_model_path(spec)
    if os.path.isfile(path):
        return path
    if model_offline.active():
        raise RapidOcrModelUnavailable(model_offline.NOT_DOWNLOADED_MESSAGE)
    with _RAPIDOCR_DOWNLOAD_LOCK:
        if os.path.isfile(path):
            return path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            resp = http.get(spec["url"], timeout=_RAPIDOCR_DOWNLOAD_TIMEOUT, max_bytes=spec["max_bytes"],
                            deadline=_RAPIDOCR_DOWNLOAD_DEADLINE)
        except Exception as exc:
            raise RapidOcrModelUnavailable("Could not download the RapidOCR model.") from exc
        if not resp.ok or hashlib.sha256(resp.body).hexdigest() != spec["sha256"]:
            raise RapidOcrModelUnavailable("The RapidOCR model download was incomplete or changed.")
        fd, part = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(resp.body)
            os.replace(part, path)
        except BaseException:
            if os.path.exists(part):
                os.unlink(part)
            raise
    return path


# Caps onnxruntime's CUDA arena; its default grew to 16 GB.
KOREAN_GPU_MEM_LIMIT = 2 * 1024 ** 3


def _rapidocr_params(key: str, gpu: bool = False) -> dict:
    """The engine settings for `key`; with `gpu`, the medium pair on PyTorch's CUDA instead of
    onnxruntime on the CPU (only "medium" has PyTorch weights here). Korean has none: its same
    ONNX models run on onnxruntime-gpu's CUDA provider, so the text matches the CPU reader's."""
    import os
    # The text-orientation classifier flips some upright lines and they come back as
    # garbage (on Korean webtoon pages it lost 8 of 13 checked phrases); comic and
    # subtitle lines are upright, so it is left off.
    params = {"Global.log_level": "warning", "Global.use_cls": False,
              # RapidOCR's default enlarges an image until its short side is 736 px before
              # finding lines, so a 430x70 balloon was read at about 4500x740: 3 to 10 s a
              # balloon on a CPU. Only shrinking a larger image keeps the text the same
              # (34 Chinese balloons: 6.7 s -> 1.1 s each; full pages found the same lines).
              "Det.limit_type": "max", "Det.limit_side_len": 2000,
              # onnxruntime takes every core by default: a Quick read held the V100 PC at
              # about 460% CPU, and the app's own requests waited seconds behind it.
              "EngineConfig.onnxruntime.intra_op_num_threads": max(1, (os.cpu_count() or 2) // 2),
              "EngineConfig.onnxruntime.inter_op_num_threads": 1}
    if key != "small":
        from rapidocr import LangRec, ModelType, OCRVersion
    if key == "ko":
        if gpu:
            # The defaults took 16 GB of the card and stalled some pages for 5 to 10 s; these keep
            # it near 1 GB and steady (V100, 47 Korean pages: same text and boxes as the CPU).
            params.update({"EngineConfig.onnxruntime.use_cuda": True,
                           "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "HEURISTIC",
                           "EngineConfig.onnxruntime.cuda_ep_cfg.arena_extend_strategy": "kSameAsRequested",
                           "EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit": KOREAN_GPU_MEM_LIMIT})
        params.update({"Rec.model_path": ensure_rapidocr_model(RAPIDOCR_KOREAN_MODEL),
                       "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE,
                       "Rec.lang_type": LangRec.KOREAN})
    elif key == "medium" and gpu:
        from rapidocr import EngineType
        params.update({"Det.engine_type": EngineType.TORCH, "Rec.engine_type": EngineType.TORCH,
                       "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6,
                       "Det.model_type": ModelType.MEDIUM, "Rec.model_type": ModelType.MEDIUM,
                       "Det.model_path": ensure_rapidocr_model(RAPIDOCR_TORCH_MEDIUM_DET_MODEL),
                       "Rec.model_path": ensure_rapidocr_model(RAPIDOCR_TORCH_MEDIUM_REC_MODEL),
                       "Rec.rec_keys_path": ensure_rapidocr_model(RAPIDOCR_MEDIUM_DICT),
                       "EngineConfig.torch.use_cuda": True})
    elif key == "medium":
        params.update({"Det.model_path": ensure_rapidocr_model(RAPIDOCR_MEDIUM_DET_MODEL),
                       "Det.model_type": ModelType.MEDIUM,
                       "Rec.model_path": ensure_rapidocr_model(RAPIDOCR_MEDIUM_REC_MODEL),
                       "Rec.model_type": ModelType.MEDIUM})
    return params


def _run_rapidocr(key: str, source, allow_download: bool = True):
    """One RapidOCR pass over an image path or BGR array with the engine for `key`
    ("small", "medium" or "ko"), in the text reader's own process (ocr_worker).
    `allow_download=False` (warming) keeps the GPU engine off until its weights are on disk."""
    from image_ocr import ocr_worker
    return ocr_worker.read(key, source, allow_download=allow_download)


def rapidocr_lines(image, lang: str = "zh", scale: float = 1.0) -> list:
    """Every text line RapidOCR finds on the page (a BGR array) as
    (text, confidence, (x, y, w, h)) in full-page pixels, the same shape as
    paddle_lines. Uses the medium pair page OCR uses (Korean its own recognizer),
    so the models page OCR needs are the only ones this needs. `scale` shrinks
    the page for detection only."""
    import cv2
    source = image
    if scale < 1.0:
        source = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    result = _run_rapidocr("ko" if lang == "ko" else "medium", source)
    texts = result.txts or ()
    scores = getattr(result, "scores", None)
    boxes = getattr(result, "boxes", None)
    # Pairing by position is only safe when the three lists line up.
    if boxes is None or scores is None or not (len(texts) == len(boxes) == len(scores)):
        return []
    lines = []
    for text, conf, quad in zip(texts, scores, boxes):
        xs, ys = [p[0] / scale for p in quad], [p[1] / scale for p in quad]
        lines.append((text, float(conf),
                      (int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys)))))
    return lines


# RapidOCR scores each line it reads; the text-only return value of the readers has nowhere to
# carry that, so the last read's mean is kept for the thread that made it.
_read_state = threading.local()


def take_read_confidence():
    """The mean line score of this thread's last RapidOCR read, once: None when no read
    happened since the last call or the backend gives no scores (the other backends)."""
    value = getattr(_read_state, "confidence", None)
    _read_state.confidence = None
    return value


def extract_text_rapidocr(image_path: str, source_language: str = "zh", medium: bool = False,
                         vertical: bool = False, result=None) -> str:
    """Chinese and Japanese text through RapidOCR's PP-OCRv6 models: the small pair inside its
    wheel, or with `medium` the larger pair (RAPIDOCR_MEDIUM_*). Korean always uses its own
    recognizer. One engine is kept per model set, since the models are fixed when it is built.

    RapidOCR lists lines in detection order, which scrambles vertical columns
    and mixes in furigana, so the lines are filtered and re-ordered by their
    boxes (ocr_layout); without boxes its own order is kept. `result` is a read already made
    (ocr_worker.read_many), laid out instead of reading again."""
    key = "ko" if source_language == "ko" else ("medium" if medium else "small")
    result = result or _run_rapidocr(key, image_path)
    texts = result.txts or ()
    scores = [float(s) for s in (getattr(result, "scores", None) or ())]
    _read_state.confidence = sum(scores) / len(scores) if scores else None
    lines = ocr_layout.lines_from_boxes(texts, getattr(result, "boxes", None))
    if lines is None:
        return "\n".join(texts)
    return ocr_layout.layout_text(lines, vertical)


def extract_columns_rapidocr(image_path: str, source_language: str, width: int, medium: bool = False,
                             result=None) -> tuple:
    """(left text, right text) of one RapidOCR pass over a picture `width` pixels wide, each line going
    to the half its centre is in. One pass over the whole picture, so no line is cut at the middle.
    `medium` picks the larger pair and `result` is a read already made, as in extract_text_rapidocr."""
    result = result or _run_rapidocr("ko" if source_language == "ko" else ("medium" if medium else "small"), image_path)
    lines = ocr_layout.lines_from_boxes(result.txts or (), getattr(result, "boxes", None))
    if lines is None:  # no boxes to place the lines by: kept together rather than dropped
        return "\n".join(result.txts or ()), ""
    halves = ([ln for ln in lines if ln.x0 + ln.x1 < width], [ln for ln in lines if ln.x0 + ln.x1 >= width])
    return tuple(ocr_layout.layout_text(half, False) if half else "" for half in halves)


_PADDLE_VL_MANGA_REPO = "jzhang533/PaddleOCR-VL-For-Manga"
# The manga repo's tokenizer files lack `image_token`, so its own processor
# fails to load; the base repo's processor is compatible with the manga weights.
_PADDLE_VL_PROCESSOR_REPO = "PaddlePaddle/PaddleOCR-VL"
_PADDLE_VL_MIN_TRANSFORMERS_MAJOR = 5
_PADDLE_VL_OLD_TRANSFORMERS = (
    "PaddleOCR-VL-For-Manga needs transformers 5 or newer. Update transformers in Diagnostics.")


# Backend -> (import name, pip name) pairs it needs. paddleocr 3.x doesn't pull
# in the paddlepaddle wheel (module `paddle`), so "paddleocr importable" alone
# would report a backend that fails on first use.
_BACKEND_PACKAGES = {
    "hayai_ocr": (("hayai_ocr", "hayai-ocr"),),
    "manga_ocr": (("manga_ocr", "manga-ocr"),),
    "paddle": (("paddleocr", "paddleocr"), ("paddle", "paddlepaddle")),
    "paddle_vl_manga": (("transformers", "transformers"),),
    "paddle_vl_18": (("transformers", "transformers"),),
    "rapidocr+hayai": (("hayai_ocr", "hayai-ocr"), ("rapidocr", "rapidocr"), ("onnxruntime", "onnxruntime"),
                       ("shapely", "shapely"), ("pyclipper", "pyclipper"), ("omegaconf", "omegaconf"),
                       ("colorlog", "colorlog"), ("six", "six"), ("tqdm", "tqdm"), ("yaml", "PyYAML")),
    "rapidocr": (("rapidocr", "rapidocr"), ("onnxruntime", "onnxruntime"), ("shapely", "shapely"),
                 ("pyclipper", "pyclipper"), ("omegaconf", "omegaconf"), ("colorlog", "colorlog"),
                 ("six", "six"), ("tqdm", "tqdm"), ("yaml", "PyYAML")),
    "tesseract": (("pytesseract", "pytesseract"),),
}
_TESSERACT_PROBE_SECONDS = 10


class BackendProblem(NamedTuple):
    """`package` is the pip name (or "tesseract" for the program); `message`
    is fixed text with no path in it."""
    package: str
    message: str


def backend_problem(backend: str, tesseract_cmd: str | None = None,
                    probe: bool = False) -> Optional[BackendProblem]:
    """Why `backend` can't run here, or None. pytesseract is only the pip
    wrapper, so Tesseract also needs its program (the saved path or PATH);
    `probe` runs `--version` on it to catch a file that is not Tesseract."""
    for module, package in _BACKEND_PACKAGES.get(backend, ()):
        if importlib.util.find_spec(module) is None:
            return BackendProblem(
                package, f"The {backend} OCR backend needs {package}. Install it in Diagnostics.")
    if backend == "manga_ocr_ar":
        return _manga_ocr_ar_package_problem()
    if backend == "paddle_vl_18":
        message = paddle_vl_manga_problem()
        return BackendProblem("transformers", message) if message else None
    if backend == "paddle_vl_manga":
        message = paddle_vl_manga_problem()
        return BackendProblem("transformers", message) if message else None
    if backend == "tesseract":
        return _tesseract_program_problem(tesseract_cmd, probe)
    return None


def _tesseract_program_problem(tesseract_cmd: str | None, probe: bool) -> Optional[BackendProblem]:
    missing = BackendProblem(
        "tesseract", "The tesseract program was not found. Install it, or set where it is "
                     "under Settings > Program locations.")
    program = shutil.which(tesseract_cmd or "tesseract")
    if not program:
        return missing
    if probe:
        try:
            run = proc.run_captured([program, "--version"], timeout=_TESSERACT_PROBE_SECONDS)
        except OSError:
            return missing
        if run.timed_out or run.returncode != 0:
            return missing
    return None


def require_backend(backend: str, tesseract_cmd: str | None = None) -> None:
    """Raises the readable 503 for a backend that can't run, naming the
    package in the message and in `details` before any work starts."""
    problem = backend_problem(backend, tesseract_cmd, probe=True)
    if problem:
        from lib.errors import DependencyUnavailableError
        raise DependencyUnavailableError(
            problem.message, details={"reason": "missing_package", "package": problem.package})


def paddle_vl_manga_problem():
    """Fixed-text reason the PaddleOCR-VL-For-Manga backend can't run
    here, or None. Shared by the extractor and the Scanlate start check so
    both show the same message."""
    import importlib.metadata
    try:
        installed = importlib.metadata.version("transformers")
    except importlib.metadata.PackageNotFoundError:
        return "PaddleOCR-VL-For-Manga needs transformers and torch. Install them in Diagnostics."
    digits = "".join(ch for ch in installed.split(".")[0] if ch.isdigit())
    if int(digits or 0) < _PADDLE_VL_MIN_TRANSFORMERS_MAJOR:
        return _PADDLE_VL_OLD_TRANSFORMERS
    return None


_PADDLE_VL_MANGA_MAX_NEW_TOKENS = 256


def extract_text_paddle_vl_manga(image_path: str) -> str:
    """Opt-in second Japanese OCR backend: jzhang533/PaddleOCR-VL-For-Manga
    (Hugging Face, Apache-2.0) -- a manga-specific fine-tune of
    PaddleOCR-VL (1.0B params, BF16), aimed specifically at the
    vertical-Japanese-text degradation that hurts general OCR models.
    70% full-sentence accuracy on Manga109-s crops vs. base
    PaddleOCR-VL's 27%, per its own model card -- but that card only
    benchmarks against base PaddleOCR-VL, not against manga_ocr (already
    Baihe's default Japanese backend), so this isn't a default swap; see
    auto_ocr_backend()'s own docstring. A real head-to-head against
    manga_ocr on your own pages is what decides whether to switch (see
    the Scanlate tab's manual comparison).

    Requires: `pip install "transformers>=5" huggingface_hub torch`
    Downloads the model on first use (needs internet once; cached after).

    Uses transformers' native `paddleocr_vl` model, not the repo's remote
    modeling code: that code targets transformers 4.57 and fails on 5.x
    (KeyError: 'default' in its RoPE init), needs einops, and would run
    downloaded code.

    Verified (transformers 5.19.0, CPU torch, real weights): a rendered
    crop of "今日はいい天気ですね" OCRs to exactly that string; loading prints
    a harmless warning about tied lm_head weights. NOT verified: real
    manga pages, vertical text, the GPU/bfloat16 path, speed, or the
    256-token limit. Compare against manga_ocr on a real page before
    relying on it.
    """
    problem = paddle_vl_manga_problem()
    if problem:
        from lib.errors import DependencyUnavailableError
        raise DependencyUnavailableError(problem)
    import qwen3_native
    from PIL import Image
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    global _paddle_vl_manga_model, _paddle_vl_manga_processor
    with _MODEL_LOCK:
        if "_paddle_vl_manga_model" not in globals():
            cuda = torch.cuda.is_available()
            if cuda:
                import vram
                vram.check_fits("PaddleOCR-VL-For-Manga")
            with model_pins.fetching(_PADDLE_VL_PROCESSOR_REPO):
                globals()["_paddle_vl_manga_processor"] = AutoProcessor.from_pretrained(
                    _PADDLE_VL_PROCESSOR_REPO, trust_remote_code=False,
                    revision=model_pins.revision(_PADDLE_VL_PROCESSOR_REPO),
                    **qwen3_native._offline_kwargs())
            with model_pins.fetching(_PADDLE_VL_MANGA_REPO):
                model = AutoModelForImageTextToText.from_pretrained(
                    _PADDLE_VL_MANGA_REPO, trust_remote_code=False,
                    revision=model_pins.revision(_PADDLE_VL_MANGA_REPO),
                    dtype=qwen3_native.pick_dtype(torch, True) if cuda else torch.float32,
                    **qwen3_native._offline_kwargs())
            if cuda:
                model = model.to("cuda")
            model.eval()
            globals()["_paddle_vl_manga_model"] = model
            model_activity.loaded(model)

        model = globals()["_paddle_vl_manga_model"]
        model_activity.used(model)
        processor = globals()["_paddle_vl_manga_processor"]
        image = Image.open(image_path).convert("RGB")
        messages = [{"role": "user", "content": [{"type": "image", "image": image},
                                                 {"type": "text", "text": "OCR:"}]}]
        inputs = processor.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True, return_dict=True,
            return_tensors="pt").to(model.device, dtype=model.dtype)
        output_ids = model.generate(**inputs, max_new_tokens=_PADDLE_VL_MANGA_MAX_NEW_TOKENS)
        # generate() returns prompt + answer; decoding the prompt too would put
        # the "OCR:" instruction in the extracted text.
        generated = output_ids[:, inputs["input_ids"].shape[1]:]
        text = processor.batch_decode(generated, skip_special_tokens=True)[0].strip()
        # Only a read that ran out of tokens was stuck; one that stopped on its own may be a
        # sound effect lettered as one long run.
        if generated.shape[1] >= _PADDLE_VL_MANGA_MAX_NEW_TOKENS:
            # The line trim catches a repeated unit too long for the phrase collapse.
            return trim_repeated_lines(whisper_hallucination.collapse_phrase_loop(text))
        return text


_QWEN3_VL_MIN_TRANSFORMERS = (4, 57)
_QWEN3_VL_PROMPT = (
    "Transcribe all text visible in this image exactly as written, one line per row of text. "
    "Do not translate, correct, explain or add anything. If there is no text, reply with nothing.")
# A caption is a few short lines; the cap stops a looping model long before it fills the context.
_QWEN3_VL_MAX_NEW_TOKENS = 96
_QWEN3_VL_REPEAT_LIMIT = 3


def qwen3_vl_problem(backend: str):
    """Fixed-text reason a Qwen3-VL backend can't run here, or None. Checked before any
    model load so the caller falls back to RapidOCR instead of failing mid-run."""
    import importlib.metadata
    if backend not in QWEN3_VL_REPOS:
        return f"Unknown Qwen3-VL backend {backend!r}."
    try:
        installed = importlib.metadata.version("transformers")
        import torch
    except (importlib.metadata.PackageNotFoundError, ImportError):
        return "Qwen3-VL needs transformers and torch. Install them in Diagnostics."
    parts = tuple(int("".join(ch for ch in part if ch.isdigit()) or 0) for part in installed.split(".")[:2])
    if parts < _QWEN3_VL_MIN_TRANSFORMERS:
        return "Qwen3-VL needs transformers 4.57 or newer. Update transformers in Diagnostics."
    if not torch.cuda.is_available():
        # On a CPU the 4B takes minutes per frame, which no caption run can afford.
        return "Qwen3-VL needs a CUDA GPU."
    return None


# On a frame with no caption the model answers in a sentence instead of nothing, despite the
# prompt; it must not become a caption.
_QWEN3_VL_NO_TEXT = re.compile(
    r"^\W*(<\s*no text\s*>|there is no (visible )?text.*|no (visible )?text.*)$", re.IGNORECASE)


def _stop_when(should_stop):
    """Lets Cancel end a slow frame early (crowded frames took minutes on a 12 GB card)
    instead of waiting for it to finish; the caller raises the cancel on its next check."""
    if should_stop is None:
        return None
    from transformers import StoppingCriteria, StoppingCriteriaList

    class _Stop(StoppingCriteria):
        def __call__(self, input_ids, scores, **kwargs):
            import torch
            # generate() ORs one boolean per sequence in the batch.
            return torch.full((input_ids.shape[0],), bool(should_stop()), dtype=torch.bool,
                              device=input_ids.device)
    return StoppingCriteriaList([_Stop()])


def trim_repeated_lines(text: str, limit: int = _QWEN3_VL_REPEAT_LIMIT) -> str:
    """Drops a line once it has appeared `limit` times: a looping vision model repeats one
    line (the 2B did with furigana) until the token cap, and a caption never repeats a line."""
    kept, seen = [], {}
    for line in text.splitlines():
        key = line.strip()
        if key:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > limit:
                continue
        kept.append(line)
    return "\n".join(kept).strip()


def extract_text_qwen3_vl(image_path: str, backend: str = "qwen3_vl_4b", should_stop=None) -> str:
    """Burned-in caption text from a cropped frame, read by Qwen3-VL (Apache-2.0) on the GPU.
    Native transformers class, no downloaded code. Downloads the pinned revision on first use.

    Verified on an RTX 4080 in float16 against real caption frames (the 4B). Not verified
    here: the 8B, or a V100, where pick_dtype gives float16 because it has no native bfloat16."""
    problem = qwen3_vl_problem(backend)
    if problem:
        from lib.errors import DependencyUnavailableError
        raise DependencyUnavailableError(problem)
    import qwen3_native
    from PIL import Image
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    repo = QWEN3_VL_REPOS[backend]
    cache = globals().setdefault("_qwen3_vl_models", {})
    with _MODEL_LOCK:
        if backend not in cache:
            import vram
            vram.check_fits(repo, required_mb=vram.MODEL_VRAM_MB[repo])
            with model_pins.fetching(repo):
                processor = AutoProcessor.from_pretrained(
                    repo, trust_remote_code=False, revision=model_pins.revision(repo),
                    **qwen3_native._offline_kwargs())
                model = AutoModelForImageTextToText.from_pretrained(
                    repo, trust_remote_code=False, revision=model_pins.revision(repo),
                    dtype=qwen3_native.pick_dtype(torch, True), **qwen3_native._offline_kwargs())
            cache[backend] = (processor, model.to("cuda").eval())
            model_activity.loaded(cache[backend][1])
        processor, model = cache[backend]
        model_activity.used(model)
        image = Image.open(image_path).convert("RGB")
        messages = [{"role": "user", "content": [{"type": "image", "image": image},
                                                 {"type": "text", "text": _QWEN3_VL_PROMPT}]}]
        inputs = processor.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True, return_dict=True,
            return_tensors="pt").to(model.device)
        with torch.no_grad():
            output_ids = model.generate(**inputs, max_new_tokens=_QWEN3_VL_MAX_NEW_TOKENS,
                                        do_sample=False, repetition_penalty=1.05,
                                        stopping_criteria=_stop_when(should_stop))
        generated = output_ids[:, inputs["input_ids"].shape[1]:]
        text = trim_repeated_lines(processor.batch_decode(generated, skip_special_tokens=True)[0])
        return "" if _QWEN3_VL_NO_TEXT.match(text) else text


def extract_text_manga_ocr(image_path: str) -> str:
    """Purpose-built for Japanese manga: trained specifically on speech
    bubbles and vertical/stylized text layouts, so it handles the kind
    of pages Tesseract struggles with. Japanese only.
    Requires: `pip install manga-ocr` (downloads its model on first use).
    Note: designed for single speech-bubble crops, not full pages --
    for best results, crop to one bubble/text block per image. Whole-
    page results will be noisier."""
    with _MODEL_LOCK:
        return _manga_ocr_loaded()(image_path)   # inference stays under the lock: one at a time


def load_manga_ocr() -> None:
    """Loads the manga-ocr reader now, once per process."""
    with _MODEL_LOCK:
        _manga_ocr_loaded()


def _manga_ocr_loaded():
    """The manga-ocr reader; the caller holds _MODEL_LOCK."""
    from manga_ocr import MangaOcr
    if "_manga_ocr_instance" not in globals():
        globals()["_manga_ocr_instance"] = MangaOcr(*_manga_ocr_source())
        model_activity.loaded(globals()["_manga_ocr_instance"])
    model_activity.used(globals()["_manga_ocr_instance"])
    return globals()["_manga_ocr_instance"]


def manga_ocr_on_disk() -> bool:
    """Whether manga-ocr is installed and its pinned model is already downloaded, so loading it
    asks no server."""
    from lib import model_offline
    return (backend_problem("manga_ocr") is None
            and model_offline.hf_snapshot(MANGA_OCR_REPO, model_pins.revision(MANGA_OCR_REPO)) is not None)


# -- manga-ocr-ar (Japanese, 0.13B, loaded through the repo's own infer.py) --

MANGA_OCR_AR_REPO = "muscgab/manga-ocr-ar-experimental"
# Byte sizes at the pinned revision: a cut-off download has the file but not its length.
MANGA_OCR_AR_FILES = {"config.json": 230, "infer.py": 21420, "model.safetensors": 522397016,
                      "vocab.json": 47439}
# SHA-256 of the Python the app runs from this repo (_require_checked_code).
MANGA_OCR_AR_CODE = {"infer.py": "941df989b1b4ddaccf03c9a100099f93db5506a8ff6fdbf052d3a86fac009b4b"}
MANGA_OCR_AR_LOADER_CHANGED = ("The manga-ocr-ar download on this PC is not the copy Baihe was tested with, "
                               "so it is not used. Set Japanese comic text reader in Settings to Auto.")


def extract_text_manga_ocr_ar(image_path: str) -> str:
    """One crop through manga-ocr-ar, which reads a single line of text per image."""
    with _MODEL_LOCK:
        return _manga_ocr_ar_loaded()(image_path, batch_size=1)[0].strip()


def load_manga_ocr_ar() -> None:
    with _MODEL_LOCK:
        _manga_ocr_ar_loaded()


def _manga_ocr_ar_loaded():
    """The manga-ocr-ar reader; the caller holds _MODEL_LOCK."""
    if "_manga_ocr_ar_instance" not in globals():
        problem = backend_problem("manga_ocr_ar")
        if problem:
            from lib.errors import DependencyUnavailableError
            raise DependencyUnavailableError(problem.message)
        import torch
        if torch.cuda.is_available():
            import vram
            vram.check_fits("manga-ocr-ar")
        folder = _pinned_snapshot(MANGA_OCR_AR_REPO, MANGA_OCR_AR_FILES)
        # The model has no transformers class; its repo ships the loader.
        _require_checked_code(folder, MANGA_OCR_AR_CODE, MANGA_OCR_AR_LOADER_CHANGED)
        spec = importlib.util.spec_from_file_location("manga_ocr_ar_infer", os.path.join(folder, "infer.py"))
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # fast=False: the CUDA-graph path pads every call to a full batch, which one crop at a time wastes.
        reader = module.MangaOCR(folder, fast=False)
        globals()["_manga_ocr_ar_instance"] = reader
        model_activity.loaded(reader)
    model_activity.used(globals()["_manga_ocr_ar_instance"])
    return globals()["_manga_ocr_ar_instance"]


# -- PaddleOCR-VL 1.8 manga fine-tune (slow reader for Korean, Japanese and Chinese crops) --

PADDLE_VL_18_REPO = "sorryhyun/paddleocr-vl-1.8-manga-ft"
PADDLE_VL_18_SUBFOLDER = "v1.2"
# Byte sizes at the pinned revision of the v1.2 folder, the only one loaded.
PADDLE_VL_18_FILES = {
    "v1.2/config.json": 2391, "v1.2/generation_config.json": 133, "v1.2/chat_template.jinja": 1474,
    "v1.2/model.safetensors": 1636208082, "v1.2/processor_config.json": 773,
    "v1.2/tokenizer.json": 11379657, "v1.2/tokenizer_config.json": 951}
PADDLE_VL_18_PATTERNS = ["v1.2/*"]
# Japanese ruby comes back as <rt>reading</rt> after its kanji; the line itself is the text.
_RUBY_TAG = re.compile(r"<rt>.*?</rt>", re.DOTALL)


def extract_text_paddle_vl_18(image_path: str) -> str:
    """One crop through the PaddleOCR-VL 1.8 manga fine-tune. Much slower than RapidOCR (a median
    1.2 s a crop on the test PC, 30 s for the first with the model load); it read 16 of 17 Korean
    dialogue crops where the stored reads had 14, and 12 of 14 in a second run.
    The weights are Apache-2.0; the card notes its training crops carry Manga109-s terms, which
    matters only for redistribution of the model."""
    problem = paddle_vl_manga_problem()
    if problem:
        from lib.errors import DependencyUnavailableError
        raise DependencyUnavailableError(problem)
    import qwen3_native
    from PIL import Image
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    with _MODEL_LOCK:
        if "_paddle_vl_18_model" not in globals():
            cuda = torch.cuda.is_available()
            if cuda:
                import vram
                vram.check_fits("PaddleOCR-VL-1.8-manga")
            folder = os.path.join(
                _pinned_snapshot(PADDLE_VL_18_REPO, PADDLE_VL_18_FILES,
                                 allow_patterns=PADDLE_VL_18_PATTERNS), PADDLE_VL_18_SUBFOLDER)
            # The folder is already the pinned snapshot, so the revision is not used to fetch; it keeps
            # the pin on every from_pretrained call, which tests/test_model_pins.py checks for.
            pin = model_pins.revision(PADDLE_VL_18_REPO)
            processor = AutoProcessor.from_pretrained(folder, trust_remote_code=False, revision=pin)
            model = AutoModelForImageTextToText.from_pretrained(
                folder, trust_remote_code=False, revision=pin,
                dtype=qwen3_native.pick_dtype(torch, True) if cuda else torch.float32)
            if cuda:
                model = model.to("cuda")
            model.eval()
            globals()["_paddle_vl_18_processor"] = processor
            globals()["_paddle_vl_18_model"] = model
            model_activity.loaded(model)
        model = globals()["_paddle_vl_18_model"]
        model_activity.used(model)
        processor = globals()["_paddle_vl_18_processor"]
        image = Image.open(image_path).convert("RGB")
        messages = [{"role": "user", "content": [{"type": "image", "image": image},
                                                 {"type": "text", "text": "OCR:"}]}]
        inputs = processor.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True, return_dict=True,
            return_tensors="pt").to(model.device, dtype=model.dtype)
        output_ids = model.generate(**inputs, max_new_tokens=256)
        generated = output_ids[:, inputs["input_ids"].shape[1]:]
        text = processor.batch_decode(generated, skip_special_tokens=True)[0]
        return _RUBY_TAG.sub("", text).strip()


def paddle_vl_18_on_disk() -> bool:
    from lib import model_offline
    return _snapshot_complete(
        model_offline.hf_snapshot(PADDLE_VL_18_REPO, model_pins.revision(PADDLE_VL_18_REPO)),
        PADDLE_VL_18_FILES)


def _manga_ocr_ar_package_problem() -> Optional[BackendProblem]:
    # Package metadata, not find_spec: status and settings saves run this, and find_spec on a torch
    # that is already loaded reads its __spec__, which the memory-headroom tests keep from being touched.
    import importlib.metadata
    for package in ("torch", "safetensors"):
        try:
            importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            return BackendProblem(
                package, f"The manga_ocr_ar OCR backend needs {package}. Install it in Diagnostics.")
    return None


def manga_ocr_ar_on_disk() -> bool:
    from lib import model_offline
    return _snapshot_complete(
        model_offline.hf_snapshot(MANGA_OCR_AR_REPO, model_pins.revision(MANGA_OCR_AR_REPO)),
        MANGA_OCR_AR_FILES)


# -- Hayai OCR (ja/zh/ko/en, SigLIP2 encoder + GQA decoder) -----------------

# The v2.7 code with weights trained further on Korean and Chinese. Its name keeps "v2.7" and "supernova",
# which is how hayai-ocr picks the v2.7 loading path from a folder.
HAYAI_OCR_REPO = "perennialtech/hayai-ocr-v2.7-supernova-cjk"
# Byte sizes at the pinned revision: a cut-off download has the file but not its length.
HAYAI_OCR_FILES = {"config.json": 540, "configuration_hayai.py": 842, "model.safetensors": 633564928,
                   "modeling_hayai.py": 149966, "preprocessor_config.json": 312, "processing_hayai.py": 18135,
                   "processor_config.json": 118, "tokenizer.json": 1247253, "tokenizer_config.json": 244}
# SHA-256 of what decides the code the app runs from this repo (_require_checked_code): hayai-ocr loads
# the model, its config and its processor with trust_remote_code, which imports the three .py files, and
# the four JSON files' auto_map entries choose which files (or other repos) that import reads. A new pin
# means reading these again.
HAYAI_OCR_CODE = {
    "config.json": "e5cf0e59b888ef29155edb40b28f42184b1e22523fca3b38ba62261e743cb91b",
    "configuration_hayai.py": "bbff66c6a1bb7ee2f8097359992546e1c440b65285c608c22c41b204d13927fe",
    "modeling_hayai.py": "106da8660e78aec0b6174d71e9045a2ad0022691e8a5bd0b2e9cb157b50d987a",
    "preprocessor_config.json": "bd64b7f81adb30a4d6ab4a24cda78ddad3eced0c1dfa6c58d87ed10dd069de95",
    "processing_hayai.py": "b7ab25241456e6d3e20d74dedb33c22ef7aeb9c841d378c3f8da096029fc0142",
    "processor_config.json": "0da16f576f41bc6ab34f456d2cc2a9ef89b9076d68b9e86b612bfb94da5478cb",
    "tokenizer_config.json": "6fb6c69afaedf1275872d3e62e276fd4467bd00da7a84cbbb5566a2cd28f58f6",
}
HAYAI_OCR_CODE_CHANGED = ("The Hayai OCR download on this PC is not the copy Baihe was tested with, "
                          "so it is not used. In Settings, set Japanese comic text reader (and Default "
                          "backend under OCR, if it names Hayai OCR) to Auto; Korean pages then use RapidOCR alone.")


def extract_text_hayai_ocr(image_path: str) -> str:
    """Higher-accuracy manga OCR: ja/zh/ko/en, SigLIP2 encoder + GQA decoder.
    Crop-level (same as manga-ocr). Requires: `pip install hayai-ocr`."""
    with _MODEL_LOCK:
        return _hayai_ocr_loaded()(image_path)


def load_hayai_ocr() -> None:
    """Loads the Hayai OCR reader now, once per process."""
    with _MODEL_LOCK:
        _hayai_ocr_loaded()


@contextlib.contextmanager
def _torch_switches_kept():
    """Puts back torch's process-wide switches that loading Hayai changes. With cudnn.benchmark left on, cuDNN tries
    its algorithms again for every new picture size, and each area the comic eraser fills has a size of its own."""
    torch = sys.modules.get("torch")
    if torch is None:
        yield
        return
    benchmark, precision = torch.backends.cudnn.benchmark, torch.get_float32_matmul_precision()
    try:
        yield
    finally:
        torch.backends.cudnn.benchmark = benchmark
        torch.set_float32_matmul_precision(precision)


def _hayai_ocr_loaded():
    """The Hayai OCR reader; the caller holds _MODEL_LOCK."""
    from hayai_ocr import HayaiOcr
    if "_hayai_ocr_instance" not in globals():
        # HayaiOcr takes no revision, and a folder is read as that repo's checkpoint only while its
        # path keeps the repo's name (hf_snapshot's does). The weights' .pt detector is not used here.
        folder = _pinned_snapshot(HAYAI_OCR_REPO, HAYAI_OCR_FILES, ignore_patterns=["*.pt", "*.md"])
        _require_checked_code(folder, HAYAI_OCR_CODE, HAYAI_OCR_CODE_CHANGED)
        with _torch_switches_kept():
            globals()["_hayai_ocr_instance"] = HayaiOcr(folder)
        model_activity.loaded(globals()["_hayai_ocr_instance"])
    model_activity.used(globals()["_hayai_ocr_instance"])
    return globals()["_hayai_ocr_instance"]


def hayai_weights_on_disk() -> bool:
    """Whether the pinned Hayai weights are all here, with or without the hayai-ocr package: the Models
    list's Download button has to say "done" for a PC that installs the package later."""
    from lib import model_offline
    return _snapshot_complete(
        model_offline.hf_snapshot(HAYAI_OCR_REPO, model_pins.revision(HAYAI_OCR_REPO)), HAYAI_OCR_FILES)


def hayai_ocr_on_disk() -> bool:
    """Whether hayai-ocr is installed and its model is already downloaded."""
    return backend_problem("hayai_ocr") is None and hayai_weights_on_disk()


def hayai_usable() -> bool:
    """Whether Auto can send a page to Hayai OCR: the package is here, its code is the checked copy, and the
    weights are on disk or can be fetched now (not offline, hub not just found unreachable). A PC that
    updates from the older Hayai weights has none of the new ones until the first run fetches them, so a PC
    that can't fetch them reads with the other readers instead of failing every box."""
    from lib import model_offline
    if backend_problem("hayai_ocr") is not None or hayai_code_refused():
        return False
    if hayai_ocr_on_disk():
        return True
    return not model_offline.active() and time.monotonic() >= _hub_down_until.get(HAYAI_OCR_REPO, 0.0)


def ensure_hayai_weights() -> None:
    """Fetches Hayai's pinned weights now when they are missing, so a run starts with one visible download
    instead of the first box read waiting for it. Raises what the download raises."""
    if hayai_ocr_on_disk():
        return
    try:
        _pinned_snapshot(HAYAI_OCR_REPO, HAYAI_OCR_FILES, ignore_patterns=["*.pt", "*.md"])
    except Exception:
        # Any failure, not only an unreachable hub: Auto must stop sending pages to a reader that can't load.
        _hub_down_until[HAYAI_OCR_REPO] = time.monotonic() + _HUB_RETRY_SECONDS
        raise


_hayai_fetch_lock = threading.Lock()
_hayai_fetch_thread: threading.Thread | None = None


def reader_while_hayai_downloads(source_language: str) -> str | None:
    """For a request that must not wait on a download (the phone's page reads): the reader to use now when
    Auto would pick Hayai but its weights are not on disk yet, with one background download started so a
    later page gets Hayai. None when nothing changes: the weights are here, or Auto would not pick Hayai
    anyway. A page read with the named reader must not be kept as Hayai's read."""
    if source_language not in ("ja", "ko") or hayai_ocr_on_disk() or not hayai_usable():
        return None
    if source_language == "ko" and backend_problem("rapidocr") is not None:
        return None   # Auto never picks Hayai for Korean without RapidOCR, so nothing is waiting on a download
    _start_hayai_fetch()
    return auto_ocr_backend(source_language, without_hayai=True)


def _start_hayai_fetch() -> None:
    global _hayai_fetch_thread
    with _hayai_fetch_lock:
        if _hayai_fetch_thread is not None and _hayai_fetch_thread.is_alive():
            return
        _hayai_fetch_thread = threading.Thread(target=_fetch_hayai_quietly, name="hayai-weights", daemon=True)
        _hayai_fetch_thread.start()


def _fetch_hayai_quietly() -> None:
    import logging
    from engine_backends.redaction import redact_secrets
    try:
        ensure_hayai_weights()
    except Exception as exc:
        logging.getLogger(__name__).warning("Hayai OCR's weights could not be downloaded: %s", redact_secrets(str(exc)))


_hayai_code_seen: tuple = (None, False)   # (what was hashed, whether it was refused), replaced whole


def hayai_code_refused() -> bool:
    """Whether the Hayai copy on disk has every file but one of the checked ones differs, so Auto and
    warm-up pick manga-ocr rather than failing every page. Downloading at a pinned revision keeps a file
    that is already there, so such a copy is never mended by itself. A missing file is not a refusal:
    it is downloaded at the pin as before. Neither is a file that can't be read right now (it is not
    remembered, so a lock that passes changes nothing). Hashed again only when a checked file's size or
    time changes, because Auto is asked for every page."""
    global _hayai_code_seen
    from lib import model_offline
    folder = model_offline.hf_snapshot(HAYAI_OCR_REPO, model_pins.revision(HAYAI_OCR_REPO))
    if folder is None:
        return False
    stamps = []
    for name in sorted(set(HAYAI_OCR_FILES) | set(HAYAI_OCR_CODE)):
        try:
            st = os.stat(os.path.join(folder, name))
        except OSError:
            return False
        stamps.append((name, st.st_mtime_ns, st.st_size))
    key = (folder, tuple(stamps))
    seen_key, refused = _hayai_code_seen
    if seen_key != key:
        matches = _code_matches(folder, HAYAI_OCR_CODE)
        if matches is None:
            return False
        refused = not matches
        if refused:
            import logging
            logging.getLogger(__name__).warning(
                "Hayai OCR's download is not the copy Baihe was tested with; Auto reads Japanese pages "
                "with manga-ocr instead.")
        _hayai_code_seen = (key, refused)
    return refused


def _hayai_ocr_on_gpu() -> bool:
    model = getattr(globals().get("_hayai_ocr_instance"), "model", None)
    return str(getattr(model, "device", "cpu")).startswith("cuda")


def loaded_gpu_models(with_objects: bool = False) -> list:
    """The GPU-capable OCR models this process holds, as (name, device) pairs, or
    (name, device, model) triples with `with_objects` (None for the reader that lives in its own
    process). Reads the caches as they are and loads nothing."""
    out = []
    with _MODEL_LOCK:
        for backend, (_processor, held) in globals().get("_qwen3_vl_models", {}).items():
            out.append((f"Qwen3-VL ({backend.removeprefix('qwen3_vl_')})", "cuda", held))
        model = globals().get("_paddle_vl_manga_model")
        if model is not None:
            out.append(("PaddleOCR-VL for manga", str(getattr(model, "device", "cpu")), model))
        model = globals().get("_paddle_vl_18_model")
        if model is not None:
            out.append(("PaddleOCR-VL 1.8", str(getattr(model, "device", "cpu")), model))
        if "_manga_ocr_ar_instance" in globals():
            reader = globals()["_manga_ocr_ar_instance"]
            out.append(("manga-ocr-ar", str(getattr(reader, "device", "cpu")), reader))
        if "_hayai_ocr_instance" in globals():
            out.append(("Hayai OCR", "cuda" if _hayai_ocr_on_gpu() else "cpu", globals()["_hayai_ocr_instance"]))
        if "_manga_ocr_instance" in globals():
            out.append(("Manga OCR", "cuda" if _manga_ocr_on_gpu() else "cpu", globals()["_manga_ocr_instance"]))
    ocr_worker = sys.modules.get("image_ocr.ocr_worker")
    if ocr_worker is not None and ocr_worker.on_gpu():
        out.append(("RapidOCR text reader", "cuda", None))
    return out if with_objects else [(name, device) for name, device, _model in out]


def _manga_ocr_on_gpu() -> bool:
    model = getattr(globals().get("_manga_ocr_instance"), "model", None)
    return str(getattr(model, "device", "cpu")).startswith("cuda")


def release_models(empty_cuda: bool = True, keep_text_reader: bool = False) -> None:
    """Drops the cached Qwen3-VL, PaddleOCR-VL, Hayai OCR, Manga OCR, PaddleOCR and RapidOCR models and hands
    CUDA's memory back. They otherwise stay for the life of the process, with
    no other place that lists or frees them. They reload on next use.
    `empty_cuda=False` for a caller that empties CUDA's cache itself afterwards.
    `keep_text_reader=True` leaves RapidOCR's helper processes running: they end themselves
    after their idle time, and restarting them costs the next run a cold CPU read and a GPU load
    of about 45 s."""
    import gc
    with _MODEL_LOCK:
        globals().get("_qwen3_vl_models", {}).clear()
        for name in ("_paddle_vl_manga_model", "_paddle_vl_manga_processor", "_hayai_ocr_instance", "_manga_ocr_instance",
                     "_manga_ocr_ar_instance", "_paddle_vl_18_model", "_paddle_vl_18_processor"):
            globals().pop(name, None)
        for name in ("_paddle_instances", "_paddle_line_instances", "_rapidocr_instances"):
            globals().get(name, {}).clear()
    ocr_worker = sys.modules.get("image_ocr.ocr_worker")
    if ocr_worker is not None and not keep_text_reader:
        ocr_worker.stop()
    gc.collect()
    torch = sys.modules.get("torch")
    if empty_cuda and torch is not None:
        try:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass  # a broken CUDA install must not fail the job that just finished


MANGA_OCR_REPO = "kha-white/manga-ocr-base"


def _snapshot_complete(folder, required: dict) -> bool:
    if folder is None:
        return False
    try:
        return all(os.path.getsize(os.path.join(folder, name)) == size for name, size in required.items())
    except OSError:
        return False


# A page read asks for the model again every time, and each ask waited out the hub's connect timeout
# (about 35 s) when the PC had no route to it, so one unreachable hub cost every page that long.
_HUB_RETRY_SECONDS = 300.0
_hub_down_until: dict = {}
_HUB_DOWN_ERRORS = ("ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout", "LocalEntryNotFoundError")
HUB_UNREACHABLE_MESSAGE = ("This model is not downloaded and Hugging Face can't be reached from this PC. "
                           "It is tried again in a few minutes.")


def _hub_unreachable(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if type(current).__name__ in _HUB_DOWN_ERRORS:
            return True
        current = current.__cause__ or current.__context__
    return False


def _pinned_snapshot(repo: str, required: dict | None = None, **download_kwargs) -> str:
    """The folder of `repo` at its pinned revision: downloaded here at the pin, or offline (a run
    started away from the PC) only the one already on disk. `required` maps files that must be
    there to their sizes: the folder appears when the first file lands and a cut-off file exists too,
    so such a download would otherwise count as done and fail every load."""
    from lib import model_offline
    revision = model_pins.revision(repo)
    # A model already on disk at the pin is used as it is: asking the server about every one of its
    # files first cost a first read minutes on a PC whose route to Hugging Face is slow.
    on_disk = model_offline.hf_snapshot(repo, revision)
    if on_disk is not None and _snapshot_complete(on_disk, required or {}):
        return on_disk
    if not model_offline.active():
        if time.monotonic() < _hub_down_until.get(repo, 0.0):
            raise RuntimeError(HUB_UNREACHABLE_MESSAGE)
        import huggingface_hub
        try:
            with model_pins.fetching(repo):
                return huggingface_hub.snapshot_download(
                    repo, revision=revision, etag_timeout=30, **download_kwargs)
        except Exception as exc:
            if _hub_unreachable(exc):
                _hub_down_until[repo] = time.monotonic() + _HUB_RETRY_SECONDS
            raise
    raise RuntimeError(model_offline.NOT_DOWNLOADED_MESSAGE)


def _code_matches(folder: str, fingerprints: dict) -> Optional[bool]:
    """True when every listed file matches its fingerprint, False when one differs, None when one
    can't be read (missing, or locked for a moment)."""
    for name, expected in fingerprints.items():
        try:
            with open(os.path.join(folder, name), "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            return None
        if digest != expected:
            return False
    return True


def _require_checked_code(folder: str, fingerprints: dict, refusal: str) -> None:
    """Refuses a model folder whose Python differs from the copy read and checked when its reader was
    added. Those files are run as code, so a changed hub copy or a damaged or edited cache must never be
    imported; the pinned revision and file sizes alone would not notice. A file that can't be read is
    refused too: nothing unchecked is imported."""
    if _code_matches(folder, fingerprints) is not True:
        from lib.errors import DependencyUnavailableError
        raise DependencyUnavailableError(refusal)


def _manga_ocr_source() -> tuple:
    """MangaOcr's model argument: it takes no revision and has no offline switch, so it is handed
    the folder of its repo at the pinned revision."""
    return (_pinned_snapshot(MANGA_OCR_REPO),)


_tesseract_language_cache = {}


def tesseract_languages(tesseract_cmd: str | None = None) -> frozenset:
    """The language packs the Tesseract binary has, asked once per binary;
    empty when it can't be asked. A failed ask isn't remembered, so packs
    installed while the app runs are picked up on the next page."""
    import pytesseract
    with _TESSERACT_CMD_LOCK:
        if tesseract_cmd not in _tesseract_language_cache:
            previous = pytesseract.pytesseract.tesseract_cmd
            if tesseract_cmd:
                pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
            try:
                found = frozenset(pytesseract.get_languages(config=""))
            except Exception:
                found = frozenset()
            finally:
                pytesseract.pytesseract.tesseract_cmd = previous
            if not found:
                return found
            _tesseract_language_cache[tesseract_cmd] = found
        return _tesseract_language_cache[tesseract_cmd]


def extract_text_from_images(image_paths, backend: str = "tesseract",
                              source_language: str = "zh",
                              chinese_script: str = "simplified",
                              tesseract_cmd: str | None = None, before_page=None, on_skip=None,
                              page_readable=None, vertical: bool = False) -> str:
    """Runs OCR over multiple page images (e.g. a whole chapter's worth
    of screenshots) in order and joins them into one block of text,
    ready to feed into the novel-narration pipeline. before_page is called
    ahead of each page so a caller can stop the run by raising; on_skip(path)
    is called for each page Tesseract timed out on, and for each page
    page_readable(path), when given, returns False for (it is not read).

    vertical: the images hold top-to-bottom CJK columns. Tesseract then reads
    them with the language's "_vert" pack and PSM 5 when that pack is
    installed (the horizontal model reads columns as noise; on the Scanlate
    bench the vertical pack cut the character error on columns by a third),
    and as before when it is not. RapidOCR orders the columns right to left and
    drops furigana beside them. The other backends read columns as they are."""
    if backend == KO_HAYAI_BACKEND:
        backend = "rapidocr"   # the Hayai half is a comic balloon rule (scanlate._ocr_scored)
    if backend == "hayai_ocr":
        fn = extract_text_hayai_ocr
    elif backend == "manga_ocr":
        fn = extract_text_manga_ocr
    elif backend == "manga_ocr_ar":
        fn = extract_text_manga_ocr_ar
    elif backend == "paddle_vl_18":
        fn = extract_text_paddle_vl_18
    elif backend == "paddle_vl_manga":
        fn = extract_text_paddle_vl_manga
    elif backend == "paddle":
        paddle_lang = _PADDLE_LANG_BY_SOURCE.get(source_language, "ch")
        fn = lambda p: extract_text_paddle(p, lang=paddle_lang)
    elif backend == "rapidocr":
        fn = functools.partial(extract_text_rapidocr, source_language=source_language,
                               medium=True, vertical=vertical)
    else:
        lang = resolve_tesseract_lang(source_language, chinese_script)
        vertical_pack = (vertical and source_language in TESSERACT_LANG
                         and lang + "_vert" in tesseract_languages(tesseract_cmd))

        def tesseract_options(p) -> dict[str, Any]:
            options: dict[str, Any] = {"psm": 5} if vertical_pack else {}
            if on_skip is not None:
                options["on_timeout"] = functools.partial(on_skip, p)
            return options

        fn = lambda p: extract_text_tesseract(
            p, lang=lang + "_vert" if vertical_pack else lang, tesseract_cmd=tesseract_cmd,
            **tesseract_options(p))

    chunks = []
    for path in image_paths:
        if before_page is not None:
            before_page()
        if page_readable is not None and not page_readable(path):
            if on_skip is not None:
                on_skip(path)
            continue
        text = fn(path).strip()
        if text:
            chunks.append(text)
    return "\n\n".join(chunks)
