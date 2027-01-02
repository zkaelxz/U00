"""
diagnostics.py -- environment self-check: which optional dependencies
are actually installed, whether ffmpeg is on PATH, whether every
expected project file is present, and which API keys are configured.

Built directly in response to a real support issue during setup: a
missing file produced a cryptic ModuleNotFoundError that took several
back-and-forth messages to diagnose. This turns that into one glance.
"""

import importlib.metadata
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import types

from expected_files import EXPECTED_TOP_LEVEL_FILES
from lib.no_window import NO_WINDOW

# onnxruntime-gpu has no import name of its own (it fills the same 'onnxruntime' folder as the
# CPU build), so its slot is looked up as an installed distribution instead.
ORT_GPU_SLOT = "onnxruntime:gpu"

# name -> (import name, feature it powers, required vs optional)
OPTIONAL_DEPENDENCIES = {
    "faster_whisper": ("faster_whisper", "audio alignment/timing", "feature"),
    "onnxruntime": ("onnxruntime", "ASMR VAD", "feature"),
    "onnxruntime-gpu": (ORT_GPU_SLOT, "Korean text reader on the GPU (replaces onnxruntime)", "feature"),
    "ctranslate2": ("ctranslate2", "Whisper GPU detection (installed with faster-whisper)", "feature"),
    "cv2": ("cv2", "Scanlate bubble detection/inpainting", "feature"),
    "anthropic": ("anthropic", "Claude translation engine", "engine"),
    "openai": ("openai", "DeepSeek and OpenAI translation engines", "engine"),
    "requests": ("requests", "outbound HTTP (lib.http), metadata lookup/navigator", "required"),
    "bs4": ("bs4", "metadata lookup, navigator, bulk import", "feature"),
    "pyannote.audio": ("pyannote.audio", "speaker diarization", "feature"),
    "librosa": ("librosa", "Nemotron speaker detection (reads the audio for it)", "feature"),
    "soundfile": ("soundfile", "speaker diarization, vocal separation chunking, word-level realignment", "feature"),
    "pydub": ("pydub", "joining the narration track", "feature"),
    # Keys are the real pip names -- Diagnostics' Install button runs
    # `pip install <key>`.
    "pytesseract": ("pytesseract", "OCR (Tesseract backend)", "feature"),
    "PIL": ("PIL", "OCR, Scanlate rendering, cover art upload", "feature"),
    "paddleocr": ("paddleocr", "OCR (PaddleOCR backend)", "feature"),
    "paddlepaddle": ("paddle", "PaddleOCR engine", "feature"),
    "hayai_ocr": ("hayai_ocr", "OCR (Hayai OCR: Japanese, Chinese, Korean, English manga)", "feature"),
    "manga_ocr": ("manga_ocr", "OCR (Japanese manga backend, fallback for Hayai OCR)", "feature"),
    "rapidocr": ("rapidocr", "OCR (RapidOCR backend: Chinese, Japanese, Korean)", "feature"),
    "shapely": ("shapely", "RapidOCR engine", "feature"),
    "pyclipper": ("pyclipper", "RapidOCR engine", "feature"),
    "omegaconf": ("omegaconf", "RapidOCR engine", "feature"),
    "colorlog": ("colorlog", "RapidOCR engine", "feature"),
    "six": ("six", "RapidOCR engine", "feature"),
    "tqdm": ("tqdm", "RapidOCR engine", "feature"),
    "PyYAML": ("yaml", "RapidOCR engine", "feature"),
    "jieba": ("jieba", "Chinese word segmentation (Reader, meaning-based line re-segmentation)", "feature"),
    "pypinyin": ("pypinyin", "Chinese pinyin (Reader)", "feature"),
    "sudachipy": ("sudachipy", "Japanese word segmentation (Reader, meaning-based line re-segmentation)", "feature"),
    "pykakasi": ("pykakasi", "Japanese furigana (Reader; licensed GPL-3.0-or-later)",
                 "feature"),
    "kiwipiepy": ("kiwipiepy", "Korean word segmentation (Reader)", "feature"),
    "budoux": ("budoux", "Japanese/Chinese phrase-aware subtitle line breaking", "feature"),
    "transformers": ("transformers", "Qwen3-ASR and Qwen3 forced alignment (5.15 or newer), Thai Thonburian Whisper, "
                                     "Review's second speech engine (5.27 or newer), ML bubble detection (Scanlate), "
                                     "PaddleOCR-VL-For-Manga (needs transformers 5+)", "feature"),
    "torch": ("torch", "ML bubble detection/inpainting (Scanlate), PaddleOCR-VL-For-Manga, "
                        "word-level realignment, several TTS/ASR backends", "feature"),
    "torchaudio": ("torchaudio", "word-level realignment (MMS forced alignment, experimental)",
                   "feature"),
    "uroman": ("uroman", "word-level realignment (romanizing non-Latin text for MMS)", "feature"),
    "sentencepiece": ("sentencepiece", "PaddleOCR-VL-For-Manga (tokenizer)", "feature"),
    "yt-dlp": ("yt_dlp", "downloading video from YouTube and other sites, live translation, "
                         "Bilibili source adapter", "feature"),
    "yt-dlp-ejs": ("yt_dlp_ejs", "YouTube downloads and Live (yt-dlp's JavaScript solver scripts)",
                   "feature"),
    "opencc-python-reimplemented": ("opencc", "Traditional Chinese segmentation (Reader; "
                                              "converts to Simplified for jieba) and glossary "
                                              "terms matching lines in either script", "required"),
    "sudachidict_core": ("sudachidict_core", "Japanese word segmentation dictionary (sudachipy)",
                         "feature"),
    "safetensors": ("safetensors", "ML inpainting (Scanlate, LaMa-manga checkpoint)", "feature"),
    "rfdetr": ("rfdetr", "Koharu high-res comic detector (Scanlate, experimental; Settings choice)", "feature"),
    "huggingface_hub": ("huggingface_hub", "ML bubble detection/inpainting, voice cloning model downloads",
                        "feature"),
    "pypdf": ("pypdf", "Scanlate PDF import (splitting a PDF into pages)", "feature"),
    "genanki": ("genanki", "Anki .apkg export (Reader vocab)", "feature"),
    "ebooklib": ("ebooklib", "EPUB import/export (licensed AGPL-3.0-or-later)", "feature"),
    "plyer": ("plyer", "desktop notification when a background job finishes (Settings toggle, "
                       "off by default)", "feature"),
    "playwright": ("playwright", "reading JavaScript-rendered sites (baihehub, Fanjiao; the "
                                 "Sources tab's browser tier)", "feature"),
    "jiwer": ("jiwer", "Benchmark Lab: standard CER/WER scoring for transcription and OCR "
                       "(falls back to a built-in scorer)", "feature"),
    "sacrebleu": ("sacrebleu", "Benchmark Lab: chrF translation similarity (falls back to a "
                               "built-in character similarity ratio)", "feature"),
    "trafilatura": ("trafilatura", "Sources tab: pulling a novel chapter's main text out of a "
                                   "pasted URL (falls back to a simpler built-in extractor)",
                    "feature"),
    "audio-separator": ("audio_separator",
                        "background-music removal before transcription (Mel-Band RoFormer)",
                        "feature"),
    "audioread": ("audioread", "background-music removal (audio-separator imports it without "
                               "declaring it)", "feature"),
    "funasr": ("funasr", "audio emotion & sound tags (SenseVoice; model weights under the "
                         "FunASR Model Open Source License)", "feature"),
    # Windows ships these DLLs inside GPU PyTorch; these wheels are the fallback the
    # Diagnostics "CUDA runtime for GPU Whisper" row installs (cuda_runtime_path.py).
    "nvidia-cublas-cu12": ("nvidia.cublas", "Whisper on the GPU (CUDA 12 cuBLAS, when GPU PyTorch "
                                            "does not supply it)", "feature"),
    "nvidia-cudnn-cu12": ("nvidia.cudnn", "Whisper on the GPU (cuDNN 9, when GPU PyTorch does "
                                          "not supply it)", "feature"),
    # Qwen3's own tokenisation for forced alignment; transformers' processor
    # raises if the package for the title's language is missing.
    "nagisa": ("nagisa", "Qwen3 forced alignment of Japanese (word splitting)", "feature"),
    "soynlp": ("soynlp", "Qwen3 forced alignment of Korean (word splitting; licensed GPL-3.0)",
               "feature"),
    "cryptography": ("cryptography", "Google sign-in token checks, live capture of AES-128 "
                                     "encrypted HLS streams, release-signature checks of "
                                     "in-app updates", "feature"),
    "authlib": ("authlib", "Google sign-in for household access (BAIHE_API_AUTH=on)", "feature"),
    "fastapi": ("fastapi", "the HTTP API the React frontend talks to (python -m api)",
                "required"),
    "starlette": ("starlette", "the HTTP API's media playback ranges and uploads", "required"),
    "pydantic": ("pydantic", "the HTTP API's request and response models", "required"),
    "uvicorn": ("uvicorn", "serves the HTTP API (python -m api)", "required"),
    "python-multipart": ("multipart", "file uploads through the HTTP API (media upload, "
                                      "novel attach)", "required"),
    "numpy": ("numpy", "keeping background music in a dub, Scanlate, hard-subtitle OCR",
              "feature"),
    "pytest": ("pytest", "running the test suite", "dev"),
    "httpx": ("httpx", "Google sign-in's HTTP client (with authlib); also the HTTP API's "
                       "tests (FastAPI TestClient)", "feature"),
    # A separate program, not a library. GPL-3.0, so Baihe never
    # imports or ships it: it only runs the user-installed `lncrawl` command
    # (services/lncrawl_service.py). Detected by EXTERNAL_PROGRAMS below,
    # never offered for one-click install (NOT_OFFERED_FOR_INSTALL).
    "lightnovel-crawler": ("lncrawl", "Novel text: \"Import with lightnovel-crawler\" (a "
                                      "separate GPL-3.0 program you install yourself; Baihe "
                                      "only runs it and reads the EPUB it makes)", "feature"),
}

# Import-name slots that are really external programs, mapped to the service
# whose is_installed() finds them where they will run (PATH or Settings path);
# their Python code is never looked up or imported.
EXTERNAL_PROGRAMS = {"lncrawl": "services.lncrawl_service"}


# ---------------------------------------------------------------------------
# Install names, sizes, sources and task presets (Diagnostics "Packages").
# OPTIONAL_DEPENDENCIES's keys are what the API and UI call a package; most
# are also the pip distribution name (pip treats "_", "-" and "." alike),
# but a few are import names that don't exist on PyPI under that name
# ("cv2" made `pip install cv2` fail with "No matching distribution").
# ---------------------------------------------------------------------------

# key -> the real PyPI distribution to `pip install`.
PIP_DIST_NAMES = {
    "cv2": "opencv-python",
    "PIL": "pillow",
    "bs4": "beautifulsoup4",
}


def pip_install_name(name: str) -> str:
    """The distribution name pip should install for an OPTIONAL_DEPENDENCIES
    key or a MODEL_ENGINE_REGISTRY package."""
    return PIP_DIST_NAMES.get(name, name)


def canonical_dist(name: str) -> str:
    """PEP 503 normalized name: lowercase, runs of "-", "_", "." -> "-"."""
    return re.sub(r"[-_.]+", "-", name).lower()


# Approximate download size in MB of each distribution's own wheel plus its
# small dependencies (canonical dist name -> MB). A static estimate for the
# Packages list, never a network lookup; labelled "approx." wherever shown.
# Packages in PULLS_TORCH also pull PyTorch when it isn't installed yet,
# which is not counted here (torch is its own row).
APPROX_DOWNLOAD_MB = {
    "faster-whisper": 80, "ctranslate2": 40, "opencv-python": 45, "anthropic": 2, "openai": 2,
    "requests": 1, "beautifulsoup4": 1, "pyannote-audio": 20, "soundfile": 2,
    "pydub": 1, "pytesseract": 1, "pillow": 5, "paddleocr": 600, "paddlepaddle": 200,
    "hayai-ocr": 20, "manga-ocr": 20,
    "rapidocr": 26, "shapely": 2, "pyclipper": 1, "omegaconf": 1, "colorlog": 1, "six": 1, "tqdm": 1, "pyyaml": 1,
    "jieba": 20, "pypinyin": 1, "sudachipy": 5, "pykakasi": 3, "budoux": 1,
    "kiwipiepy": 90, "transformers": 20, "librosa": 60, "torch": 2500, "torchaudio": 10, "uroman": 1,
    "sentencepiece": 2, "yt-dlp": 3, "yt-dlp-ejs": 1, "opencc-python-reimplemented": 1,
    "sudachidict-core": 70, "safetensors": 1, "huggingface-hub": 1, "pypdf": 1,
    "genanki": 1, "ebooklib": 1, "plyer": 1,
    "lightnovel-crawler": 30,
    "playwright": 40, "trafilatura": 5, "audio-separator": 30, "audioread": 1, "funasr": 5,
    "cryptography": 4, "authlib": 1, "numpy": 15, "httpx": 1, "nagisa": 22, "soynlp": 1,
    "jiwer": 3, "sacrebleu": 2, "rfdetr": 150, "onnxruntime": 15, "onnxruntime-gpu": 280,
    "nvidia-cublas-cu12": 470, "nvidia-cudnn-cu12": 700,
}
PULLS_TORCH = {"pyannote-audio", "hayai-ocr", "manga-ocr", "audio-separator", "funasr", "torchaudio", "rfdetr"}


def approx_download_mb(name: str):
    """Approximate download in MB for a package key, or None if unknown."""
    return APPROX_DOWNLOAD_MB.get(canonical_dist(pip_install_name(name)))


def pypi_url(name: str):
    """https://pypi.org/project/<dist>/ for a package key, or None when the
    distribution name isn't a plain PEP 508 name (never builds a URL from
    anything else)."""
    dist = pip_install_name(name)
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", dist):
        return None
    return f"https://pypi.org/project/{canonical_dist(dist)}/"


def package_source_url(name: str):
    """Where Diagnostics links a package: nothing for an "experimental" entry
    (not necessarily on PyPI), else pypi_url()."""
    dep = OPTIONAL_DEPENDENCIES.get(name)
    if dep and dep[2] == "experimental":
        return None
    return pypi_url(name)


# Packages the generic Install button must not offer, with the reason shown
# instead (dist canonical name -> reason).
NOT_OFFERED_FOR_INSTALL = {
    "lightnovel-crawler": "not offered: it's a separate program under the GPL-3.0 licence that "
                          "you install yourself, e.g. `pipx install lightnovel-crawler` (or "
                          "`pip install lightnovel-crawler` in its own environment). Baihe only "
                          "runs it. If it isn't on PATH, set its program path in Settings > "
                          "Advanced.",
}

# Install presets: what the user wants to do -> the packages it needs (by
# OPTIONAL_DEPENDENCIES key, or MODEL_ENGINE_REGISTRY package when it has
# no key). Derived from the "feature" descriptions above. Each package is
# "required" for its task (the task doesn't work without it) unless listed
# under "recommended" (better results, or one of several interchangeable
# engines) or "optional" (a heavier or niche extra). "Install for this
# task" installs required and recommended ones; optional ones are offered
# one by one.
INSTALL_TASKS = [
    {"id": "transcribe", "group": "Audio", "label": "Transcribe speech (Whisper)",
     "help": "Turn a drama's audio into timed lines. PyTorch and transformers also move Chinese "
             "line starts onto the voice (FuseAlign).",
     "packages": ["faster_whisper", "ctranslate2", "soundfile", "numpy", "torch", "transformers",
                  "safetensors", "nvidia-cublas-cu12", "nvidia-cudnn-cu12"],
     # Whisper runs without them; FuseAlign, on by default for Chinese, needs all three.
     "recommended": ["torch", "transformers", "safetensors"],
     "optional": ["nvidia-cublas-cu12", "nvidia-cudnn-cu12"]},
    {"id": "music_removal", "group": "Audio", "label": "Remove background music",
     "help": "Clean the audio before transcribing so dialogue is easier to hear.",
     "packages": ["audio-separator", "audioread", "torch", "soundfile", "numpy"],
     "recommended": ["audio-separator", "audioread"]},
    {"id": "speakers", "group": "Audio", "label": "Speaker detection",
     "help": "Split and label lines by who is speaking. The default model, Nemotron, needs no "
             "token; pyannote needs a Hugging Face token.",
     "packages": ["transformers", "librosa", "soundfile", "torch", "pyannote.audio"],
     # Nemotron is the default model; pyannote makes the voice prints and runs when
     # pyannote is the chosen model.
     "recommended": ["pyannote.audio"]},
    {"id": "alt_asr", "group": "Audio", "label": "Qwen3-ASR / SenseVoice transcription",
     "help": "Alternative transcription engines; SenseVoice also tags emotion and sounds.",
     "packages": ["transformers", "nagisa", "soynlp", "funasr", "soundfile", "torch", "onnxruntime"],
     "recommended": ["transformers", "nagisa", "soynlp", "funasr", "soundfile"], "optional": ["onnxruntime"]},
    {"id": "word_timing", "group": "Audio", "label": "Word-level timing",
     "help": "Re-align lines to individual words (experimental).",
     "packages": ["torch", "torchaudio", "uroman", "soundfile"]},
    {"id": "narration_track", "group": "Narration", "label": "Narration track",
     "help": "Join the spoken lines into one audio file.",
     "packages": ["pydub"]},
    {"id": "hardsub_ocr", "group": "Video", "label": "Read burned-in captions (OCR)",
     "help": "Pull hard-coded subtitles out of video frames.",
     "packages": ["cv2", "numpy", "PIL", "pytesseract", "paddleocr", "paddlepaddle"],
     "recommended": ["pytesseract"],
     "optional": ["paddleocr", "paddlepaddle"]},
    {"id": "url_import", "group": "Video", "label": "Import from a URL",
     "help": "Download video from YouTube, Bilibili and other sites.",
     "packages": ["yt-dlp", "yt-dlp-ejs"]},
    {"id": "reader_zh", "group": "Novels & reader", "label": "Chinese reader tools",
     "help": "Word splitting, pinyin and Traditional Chinese support.",
     "packages": ["jieba", "pypinyin"],
     "recommended": ["pypinyin"]},
    {"id": "reader_ja", "group": "Novels & reader", "label": "Japanese reader tools",
     "help": "Word splitting and furigana.",
     "packages": ["sudachipy", "sudachidict_core", "pykakasi"],
     "recommended": ["pykakasi"]},
    {"id": "subtitle_breaks", "group": "Video", "label": "Subtitle line breaking",
     "help": "Breaks long Japanese and Chinese subtitle lines between phrases, not inside words.",
     "packages": ["budoux"]},
    {"id": "reader_ko", "group": "Novels & reader", "label": "Korean reader tools",
     "help": "Word splitting.", "packages": ["kiwipiepy"]},
    {"id": "books", "group": "Novels & reader", "label": "EPUB and Anki export",
     "help": "Import/export EPUB books and export vocab to Anki.",
     "packages": ["ebooklib", "genanki"],
     "recommended": ["ebooklib", "genanki"]},
    {"id": "web_sources", "group": "Novels & reader", "label": "Novel sources from websites",
     "help": "Read chapters from pasted URLs and JavaScript-heavy sites.",
     "packages": ["bs4", "trafilatura", "playwright", "lightnovel-crawler"],
     "recommended": ["trafilatura"],
     "optional": ["playwright", "lightnovel-crawler"]},
    {"id": "scanlate", "group": "Scanlate", "label": "Scanlate (manga/manhua pages)",
     "help": "Bubble detection, Japanese OCR, inpainting and PDF import.",
     "packages": ["cv2", "PIL", "numpy", "hayai_ocr", "manga_ocr", "paddleocr", "paddlepaddle", "pypdf",
                  "transformers", "torch", "safetensors", "huggingface_hub", "sentencepiece", "rfdetr"],
     "recommended": ["hayai_ocr", "manga_ocr", "pypdf", "transformers", "torch",
                     "safetensors", "huggingface_hub"],
     # Not recommended: it is heavy, and RapidOCR covers Chinese and Korean.
     "optional": ["paddleocr", "paddlepaddle", "sentencepiece", "rfdetr"]},
    {"id": "ocr_rapidocr", "group": "Scanlate", "label": "RapidOCR (Chinese, Japanese, Korean text)",
     "help": "Light OCR for pages and captions that runs without PaddlePaddle.",
     "packages": ["rapidocr", "onnxruntime", "shapely", "pyclipper", "omegaconf", "colorlog", "six", "tqdm", "PyYAML"]},
    {"id": "ocr_korean_gpu", "group": "Scanlate", "label": "Korean text reader on the GPU",
     "help": "Replaces onnxruntime with its GPU build so Korean pages are read on the GPU, with the "
             "same text. Needs an NVIDIA GPU; Baihe puts the CPU build back if the install fails.",
     "packages": ["onnxruntime-gpu"]},
    {"id": "paid_engines", "group": "Translation", "label": "Claude and DeepSeek",
     "help": "Client libraries for the paid translation engines (keys go in Settings).",
     "packages": ["anthropic", "openai"],
     "recommended": ["anthropic", "openai"]},
    {"id": "sign_in", "group": "App", "label": "Google sign-in for household access",
     "help": "Needed only when BAIHE_API_AUTH=on.",
     "packages": ["authlib", "httpx", "cryptography"]},
    {"id": "notifications", "group": "App", "label": "Desktop notifications",
     "help": "A notification when a background job finishes.",
     "packages": ["plyer"]},
    {"id": "benchmark_scoring", "group": "App", "label": "Benchmark Lab: standard CER/WER",
     "help": "Score transcription and OCR benchmarks with jiwer instead of the built-in scorer.",
     "packages": ["jiwer"]},
    {"id": "benchmark_translation_scoring", "group": "App",
     "label": "Benchmark Lab: chrF translation score",
     "help": "Score translation benchmarks with chrF (sacrebleu) instead of the built-in similarity ratio.",
     "packages": ["sacrebleu"]},
]


# html.parser before 3.13.6 takes hours on a page of unclosed tags, which a pasted or fetched
# page can be; 3.12's last Windows installer (3.12.10) has it too.
MIN_PYTHON = (3, 13, 6)


def check_python_version():
    v = sys.version_info
    return {"version": f"{v.major}.{v.minor}.{v.micro}", "ok": (v.major, v.minor, v.micro) >= MIN_PYTHON}


def check_ffmpeg():
    path = shutil.which("ffmpeg")
    if not path:
        return {"found": False, "path": None, "version": None, "libass": None}
    try:
        result = subprocess.run(["ffmpeg", "-version"], capture_output=True, errors="replace", timeout=5, creationflags=NO_WINDOW)
        version_line = result.stdout.splitlines()[0] if result.stdout else "unknown version"
        # Burned-in (hardsub) export and the styled preview need ffmpeg built
        # with libass; `-version` prints the build's configure flags.
        libass = "--enable-libass" in result.stdout if result.stdout else None
        return {"found": True, "path": path, "version": version_line, "libass": libass}
    except Exception:
        return {"found": True, "path": path, "version": "found but version check failed",
                "libass": None}


# In yt-dlp's own preference order -- Deno is its default; the others
# also work when that's what's actually installed.
JS_RUNTIME_CANDIDATES = ["deno", "node", "bun", "quickjs"]


def check_js_runtime():
    """Since late 2025, YouTube downloads through yt-dlp need one of
    these on PATH (its EJS system) or formats silently go missing --
    see video_download.py/live_translate.py's own js_runtimes option."""
    for name in JS_RUNTIME_CANDIDATES:
        path = shutil.which(name)
        if path:
            return {"found": True, "name": name, "path": path}
    return {"found": False, "name": None, "path": None}


YTDLP_STALE_DAYS = 90
DENO_MIN_VERSION = (2, 3)
PYANNOTE_MIN_VRAM_GB = 12
# PyTorch reports a card's usable memory, a little under its label (a 12 GB
# RTX 3080 Ti shows about 11.7-11.9), so the warning compares with a margin.
PYANNOTE_VRAM_MARGIN_GB = 0.5


def _ints(text: str | None, n: int):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(g or 0) for g in m.groups()[:n]) if m else None


def _warn_ytdlp_old(today=None):
    import datetime
    installed = get_installed_version("yt-dlp")
    parts = _ints(installed, 3)
    if not parts:
        return None
    import dependency_updates
    floor = dependency_updates.required_min_versions().get("yt-dlp")
    # An app update does not touch optional packages, so a yt-dlp older than the app asks for
    # stays until someone presses Update these; YouTube changes faster than the 90-day check.
    if below_min_version(installed, floor):
        return (f"yt-dlp {installed} is older than the {floor} this version of Baihe needs, so "
                "YouTube downloads and Live may be refused. Press Update these in the Packages list.")
    age = ((today or datetime.date.today()) - datetime.date(*parts)).days
    if age > YTDLP_STALE_DAYS:
        return (f"yt-dlp is more than {YTDLP_STALE_DAYS // 30} months old, so video downloads "
                "may fail. Upgrade it in the Packages list.")
    return None


def _warn_deno_old():
    if not shutil.which("deno"):
        return None
    out = subprocess.run(["deno", "--version"], capture_output=True, errors="replace", timeout=5, creationflags=NO_WINDOW).stdout
    ver = _ints(out, 2)
    if ver and ver < DENO_MIN_VERSION:
        return (f"Deno is older than {'.'.join(map(str, DENO_MIN_VERSION))}, which yt-dlp may "
                "not work with. Reinstall Deno from deno.com.")
    return None


def _warn_qwen_asr_package():
    """The removed qwen-asr package pins transformers to 4.57.6, so while it
    is installed Diagnostics cannot move transformers up to what Qwen3-ASR
    now needs."""
    if not get_installed_version("qwen-asr"):
        return None
    if not below_min_version(get_installed_version("transformers"), "5.15"):
        return None
    return ("Qwen3-ASR no longer uses the qwen-asr package, which holds transformers back "
            "from the version it needs. Run `pip uninstall qwen-asr` in this app's Python, "
            "then update transformers in Diagnostics.")


def _warn_low_vram_pyannote():
    pyannote = _ints(get_installed_version("pyannote.audio"), 1)
    if not pyannote or pyannote[0] < 4:
        return None
    # diagnostics_torch imports this module, so it can only be imported at call time.
    import diagnostics_torch
    gpu = diagnostics_torch.get_gpu_status_isolated()
    total = gpu.get("vram_total_gb") if gpu.get("available") else None
    if total is not None and total < PYANNOTE_MIN_VRAM_GB - PYANNOTE_VRAM_MARGIN_GB:
        return (f"This GPU has less than {PYANNOTE_MIN_VRAM_GB} GB of memory, so speaker "
                "detection may run out and switch to the CPU, which is slower. No action "
                "needed unless it fails.")
    return None


def startup_warnings() -> list:
    """Short, path-free warnings about risky dependency combinations. Each
    check is local and cheap; one that fails for any reason adds nothing."""
    out = []
    for check in (_warn_ytdlp_old, _warn_deno_old, _warn_qwen_asr_package,
                  _warn_low_vram_pyannote):
        try:
            msg = check()
        except Exception:
            msg = None
        if msg:
            out.append(msg)
    return out


def check_browser() -> dict:
    """{found, name, package}: the browser for JavaScript-only sites and
    whether the Playwright package is installed. No path is returned."""
    from sources import browser_support
    from sources import page_fetch_browser
    return {**page_fetch_browser.browser_status(), "package": browser_support.package_installed()}


def check_cuda() -> dict:
    """Whether a GPU is actually usable, for start.bat's own "print
    anything missing in plain words" launcher check -- this is
    deliberately the minimal "is it there at all" answer, not the
    driver/CUDA-build version-mismatch detail a later check adds to the
    in-app GPU/VRAM display; that's a different, later check built for a
    different place (the Diagnostics tab, checked once you're already in
    the app), not a launcher-time one. Doesn't import torch at all if
    it isn't installed -- CPU-only is a fully supported, if slower, way
    to run this app, not something to warn about."""
    if not check_dependency("torch"):
        return {"torch_installed": False, "cuda_available": None}
    try:
        import torch
        return {"torch_installed": True, "cuda_available": bool(torch.cuda.is_available())}
    except Exception:
        # An installed-but-broken torch (a real, if rare, possibility --
        # e.g. a CUDA build with no matching driver at all) shouldn't
        # crash the launcher's own check; just report what's known.
        return {"torch_installed": True, "cuda_available": None}


def check_dependency(module_name: str) -> bool:
    """Checks importability without actually importing (avoids side
    effects and is faster for modules with heavy import-time work,
    like torch-backed packages). External programs (EXTERNAL_PROGRAMS)
    are looked up as programs instead."""
    if module_name == ORT_GPU_SLOT:
        return get_installed_version("onnxruntime-gpu") is not None
    if module_name in EXTERNAL_PROGRAMS:
        try:
            return bool(importlib.import_module(EXTERNAL_PROGRAMS[module_name]).is_installed())
        except Exception:
            return False
    try:
        # dotted names (e.g. pyannote.audio) need the parent importable too
        parts = module_name.split(".")
        spec = importlib.util.find_spec(parts[0])
        if spec is None:
            return False
        if len(parts) > 1:
            spec = importlib.util.find_spec(module_name)
            return spec is not None
        return True
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def check_all_dependencies():
    results = {}
    for label, (import_name, feature, tier) in OPTIONAL_DEPENDENCIES.items():
        results[label] = {
            "installed": check_dependency(import_name),
            "powers": feature,
            "tier": tier,
        }
    return results


def check_file_completeness(project_root: str):
    missing_top_level = [f for f in EXPECTED_TOP_LEVEL_FILES
                          if not os.path.exists(os.path.join(project_root, f))]
    return {
        "missing_top_level": missing_top_level,
        "all_present": not missing_top_level,
    }


def check_library_writable(library_dir: str):
    try:
        os.makedirs(library_dir, exist_ok=True)
        test_file = os.path.join(library_dir, ".write_test")
        with open(test_file, "w") as f:
            f.write("test")
        os.remove(test_file)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Hugging Face model-cache visibility & cleanup.
#
# Whisper/pyannote/Qwen3-ASR/ForcedAligner/OmniVoice weights live in
# huggingface_hub's own cache (~/.cache/huggingface by default), entirely
# separate from storage.py's own accounting of this app's `library/`
# folder -- across several backends this can reach tens of GB with no
# visibility from inside the app.
# ---------------------------------------------------------------------------

def scan_hf_cache(cache_dir: str | None = None) -> list:
    """[{"repo_id", "repo_type", "revision", "size_bytes"}, ...] for every
    cached model revision, largest first. [] if huggingface_hub isn't
    installed or there's no cache yet -- never raises, since this runs on
    every Diagnostics load and a missing/corrupt cache shouldn't break
    the rest of the page."""
    try:
        from huggingface_hub import scan_cache_dir
    except ImportError:
        return []
    try:
        info = scan_cache_dir(cache_dir) if cache_dir else scan_cache_dir()
    except Exception:
        return []
    entries = [
        {"repo_id": repo.repo_id, "repo_type": repo.repo_type,
         "revision": rev.commit_hash, "size_bytes": rev.size_on_disk}
        for repo in info.repos for rev in repo.revisions
    ]
    return sorted(entries, key=lambda e: -e["size_bytes"])


def delete_hf_cache_revision(revision: str, cache_dir: str | None = None) -> bool:
    """Deletes one cached revision by its commit hash (a thin wrapper
    over huggingface_hub's own delete strategy, which handles the
    blob/symlink bookkeeping). False, not raised, if huggingface_hub
    isn't installed or the delete fails for any reason."""
    try:
        from huggingface_hub import scan_cache_dir
    except ImportError:
        return False
    try:
        info = scan_cache_dir(cache_dir) if cache_dir else scan_cache_dir()
        strategy = info.delete_revisions(revision)
        if strategy.expected_freed_size <= 0:
            # huggingface_hub treats an unknown revision as a silent
            # no-op (a logged warning, nothing raised) -- checked here so
            # a caller can tell "deleted" from "nothing matched" instead
            # of reporting success either way.
            return False
        strategy.execute()
        return True
    except Exception:
        return False


def model_folder(kind: str) -> str:
    """The other model download folders, outside the Hugging Face cache:
    "torch" is torch.hub's checkpoints folder under TORCH_HOME (the MMS
    forced-alignment weights; resolved like torch.hub.get_dir(), without importing torch),
    "audio_separator" the Mel-Band RoFormer model folder
    (BAIHE_AUDIO_SEP_MODEL_DIR). Both follow portable mode's redirects."""
    if kind == "torch":
        home = os.environ.get("TORCH_HOME") or os.path.join(
            os.environ.get("XDG_CACHE_HOME") or os.path.join("~", ".cache"), "torch")
        return os.path.join(os.path.expanduser(home), "hub", "checkpoints")
    if kind == "audio_separator":
        import audio_preprocess
        return audio_preprocess.MODEL_DIR
    raise ValueError(f"Unknown model folder {kind!r}")


MODEL_FOLDERS = ("torch", "audio_separator")


def scan_model_folder(kind: str, folder: str | None = None) -> list:
    """[{"name", "size_bytes"}, ...] for every file or folder directly in
    one of model_folder()'s folders, largest first (symlinks are skipped).
    [] if it doesn't exist yet -- never raises, like scan_hf_cache."""
    folder = folder or model_folder(kind)
    try:
        entries = []
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if os.path.islink(path):
                continue
            if os.path.isdir(path):
                size = sum(os.path.getsize(os.path.join(root, f))
                           for root, _dirs, files in os.walk(path) for f in files
                           if not os.path.islink(os.path.join(root, f)))
            else:
                size = os.path.getsize(path)
            entries.append({"name": name, "size_bytes": size})
        return sorted(entries, key=lambda e: -e["size_bytes"])
    except OSError:
        return []


def delete_model_folder_entry(kind: str, name: str, folder: str | None = None) -> bool:
    """Deletes one entry scan_model_folder lists: a plain name directly in
    that folder, never a path or a symlink. False, not raised, if it isn't
    there or the delete fails."""
    folder = folder or model_folder(kind)
    if (not isinstance(name, str) or name in ("", ".", "..")
            or os.path.basename(name) != name or "\\" in name or "\x00" in name):
        return False
    path = os.path.join(folder, name)
    try:
        if os.path.islink(path) or not os.path.lexists(path):
            return False
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# In-app "Install" buttons for optional dependencies, run against
# the CURRENTLY RUNNING interpreter (sys.executable) -- when this app was
# launched via start.bat/portable.py's own venv activation, that's already
# the venv's own python, never a bare system `pip`.
# ---------------------------------------------------------------------------

# Only these two tiers ever get a generic Install button -- "required" is
# already installed by definition (the app wouldn't be running otherwise)
# and "dev" (pytest) has nothing to do with a running app session.
# "experimental" entries are listed but never installed from here.
INSTALLABLE_TIERS = ("feature", "engine")

# Added to every install: pip's wheel cache can be unwritable or locked on
# Windows (antivirus, another Python process), which fails the whole install
# with "[Errno 13] Permission denied: ...\\pip\\cache\\wheels\\...", and the
# "new release of pip" notice only clutters the output shown to the user.
PIP_INSTALL_FLAGS = ("--no-cache-dir", "--disable-pip-version-check")

PIP_CACHE_PERMISSION_HINT = (
    "pip couldn't write to its download cache. Close other Python windows (and the "
    "Baihe launcher if it's open twice), pause antivirus scanning of the pip folder, "
    "or delete %LOCALAPPDATA%\\pip\\cache, then try again.")


def pip_cache_permission_hint(lines) -> str | None:
    """PIP_CACHE_PERMISSION_HINT when pip's output shows a permission error
    inside its own cache folder, else None."""
    for line in lines:
        low = (line or "").lower().replace("/", "\\")
        if "permission denied" in low and ("pip\\cache" in low or "cache\\pip" in low):
            return PIP_CACHE_PERMISSION_HINT
    return None




# ---------------------------------------------------------------------------
# Install a whole requirements tier, and a real Deno install
# action -- both real subprocess actions triggered only from an explicit
# button click.
# ---------------------------------------------------------------------------

def parse_requirements_file(path: str) -> list:
    """Package specifiers from a requirements.txt-style file: comments
    (a leading `#`, or trailing after a real spec) and blank lines
    skipped, everything else returned in file order. A line commented out
    entirely (e.g. one of two TTS engines whose dependencies conflict --
    see requirements-optional.txt's own note) is correctly never
    installed, the same as a plain `pip install -r` would skip it."""
    if not os.path.exists(path):
        return []
    specs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if line:
                specs.append(line)
    return specs


def deno_default_install_path() -> str:
    """Where Deno's own official installer puts the binary, regardless of
    whether the CURRENT process's PATH has picked it up yet -- used to
    tell "installed, but this process hasn't seen it yet" apart from
    "genuinely not installed" after a real install attempt."""
    home = os.path.expanduser("~")
    name = "deno.exe" if platform.system() == "Windows" else "deno"
    return os.path.join(home, ".deno", "bin", name)


def get_installed_version(pip_name: str):
    """The installed version of `pip_name` via importlib.metadata, or None
    if no distribution is registered under that exact name. That covers
    both "genuinely not installed" and the handful of OPTIONAL_DEPENDENCIES
    entries whose dict key isn't the distribution name importlib.metadata
    actually knows it by (e.g. "cv2"/"PIL" above are really distributed as
    "opencv-python"/"pillow") -- either way, None means "can't determine",
    never a wrong version."""
    try:
        return importlib.metadata.version(pip_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _version_sort_key(version: str):
    """A best-effort, dependency-free ordering key for version strings, so
    "1.10.0" correctly compares as newer than "1.9.0" (a plain string
    compare gets that backwards). Splits on "." and "-" and reads the
    leading digits of each segment; a segment with no leading digits (a
    pre-release tag like "rc1") reads as 0 for that position rather than
    failing the comparison outright. Not full PEP 440 semantics -- good
    enough to flag "this is genuinely a newer release" without adding a
    dependency on the optional `packaging` library just for this."""
    key = []
    for segment in re.split(r"[.\-]", version):
        match = re.match(r"^(\d+)", segment)
        key.append(int(match.group(1)) if match else 0)
    return key


def _packaging() -> tuple[types.ModuleType, types.ModuleType, types.ModuleType]:
    """packaging's version/specifier/requirement modules: the standalone
    package when installed, else the copy pip vendors (pip is always there
    when these installs can run at all)."""
    try:
        from packaging import requirements, specifiers, version
    except ImportError:  # pragma: no cover - depends on the environment
        from pip._vendor.packaging import requirements, specifiers, version
    return version, specifiers, requirements


def below_min_version(installed_version, min_version) -> bool:
    """True when both are known and installed < minimum (public versions)."""
    if not installed_version or not min_version:
        return False
    version_mod, _s, _r = _packaging()
    try:
        return (version_mod.Version(version_mod.Version(installed_version).public)
                < version_mod.Version(min_version))
    except Exception:
        return False
