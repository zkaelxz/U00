"""
install_registry.py -- which package keys a Diagnostics install may name, and
the exact pip argv for them.

Kept apart from the services so the start-up apply step can re-derive an
install from the registry alone, without importing the API or the database.
Only keys from the registry ever reach pip: no request text becomes an
argument, an index URL or a version.
"""

import os
import shutil
import sys
import tempfile

import dependency_updates
import diagnostics
import diagnostics_report
import diagnostics_torch

ROOT = os.path.dirname(os.path.abspath(__file__))

# Plain OpenCV builds that may be removed so a contrib build can take their
# place; pending_install.py repeats this tuple (it cannot import the app) and
# a test keeps the two equal. Nothing outside it ever reaches `pip uninstall`.
CV2_SWAP_UNINSTALLABLE = ("opencv-python", "opencv-python-headless")
CV2_CONTRIB = "opencv-contrib-python"
# onnxruntime and onnxruntime-gpu fill one 'onnxruntime' folder, so installing either needs the
# other removed first. pending_install.py repeats the names (it cannot import the app) and a test
# keeps them equal.
ORT_SWAP_PARTNER = {"onnxruntime-gpu": "onnxruntime", "onnxruntime": "onnxruntime-gpu"}
# The newest onnxruntime-gpu builds that run on a V100 (sm_70) with the CUDA 12 DLLs PyTorch
# ships: 1.22 has no sm_70 kernels, and 1.29 and later are CUDA 13 builds. 1.19 has no
# Python 3.13 wheel (the first is 1.20.0), and the installer ships 3.13.
ORT_GPU_BY_PYTHON = {(3, 12): "onnxruntime-gpu==1.19.2", (3, 13): "onnxruntime-gpu==1.20.2"}


def ort_gpu_pin(version_info=None) -> str:
    v = version_info or sys.version_info
    if isinstance(v, str):
        v = tuple(int(part) for part in v.split(".")[:2])
    v = tuple(v[:2])
    return ORT_GPU_BY_PYTHON[(3, 13)] if v >= (3, 13) else ORT_GPU_BY_PYTHON[(3, 12)]


ORT_PINS = {"onnxruntime-gpu": ort_gpu_pin()}
SWAP_UNINSTALLABLE = CV2_SWAP_UNINSTALLABLE + ("onnxruntime", "onnxruntime-gpu")
# Keys whose install pulls its own OpenCV build; none now: PaddleOCR is installed without its
# dependencies (below), so the swap of a plain OpenCV for the contrib build never applies.
NEEDS_CV2_CONTRIB = frozenset()
# RapidOCR declares opencv-python-headless, which would share the 'cv2' folder with
# the build the app already has; its other requirements are keys of their own.
# PaddleX (needed by paddleocr) pins numpy<2.4, PyYAML==6.0.2 and opencv-contrib-python==4.10.0.84,
# which pip would use to downgrade what Baihe needs; those are metadata limits only, and
# PaddleOCR 3.7.0 reads text correctly beside numpy 2.5 and OpenCV 5.
PADDLE_KEYS = frozenset({"paddleocr", "paddlepaddle"})
INSTALL_WITHOUT_DEPS = frozenset({"rapidocr"}) | PADDLE_KEYS
# What --no-deps skips for the Paddle keys, minus numpy, PyYAML and OpenCV (kept as the app has them),
# and `paddleocr` pinned with PaddleX to the pair image_ocr/ocr.py is written for (paddleocr needs paddlex<3.8).
PADDLE_REQUIREMENTS = {
    "paddleocr": ("paddlex==3.7.2", "aistudio-sdk", "chardet", "colorlog", "filelock", "huggingface-hub",
                  "modelscope", "packaging", "pandas", "pillow", "prettytable", "py-cpuinfo", "pydantic",
                  "requests", "ruamel.yaml", "typing-extensions", "ujson", "imagesize", "pyclipper",
                  "pypdfium2", "python-bidi", "shapely", "aiohttp",
                  # What those need in turn: --no-deps skips every level, and a V100 test showed
                  # `import paddleocr` failing without them (pip check found these missing).
                  "aiohappyeyeballs", "aiosignal", "attrs", "frozenlist", "multidict", "propcache", "yarl",
                  "bce-python-sdk", "psutil", "tqdm", "colorama", "fsspec", "hf-xet", "modelscope-hub",
                  "python-dateutil", "tzdata", "wcwidth"),
    "paddlepaddle": ("httpx", "protobuf", "opt-einsum", "networkx", "typing-extensions", "safetensors",
                     "setuptools"),
}
PADDLE_PINS = {"paddleocr": "paddleocr==3.7.0", "paddlepaddle": "paddlepaddle==3.3.1"}
# Hayai OCR 2.4.0 is the release its model revision (model_pins) was tested with.
HAYAI_PINS = {"hayai_ocr": "hayai-ocr==2.4.0"}
_PINS = {**PADDLE_PINS, **ORT_PINS, **HAYAI_PINS}
# The rest of its requirements, installed beside it because --no-deps skips them.
RAPIDOCR_KEYS = frozenset({"rapidocr", "onnxruntime", "shapely", "pyclipper", "omegaconf", "colorlog",
                           "six", "tqdm", "PyYAML"})


def installable_packages() -> set:
    """Package names an install/upgrade wrapper accepts: optional
    dependencies in an installable tier plus model-registry packages."""
    names = {k for k, (_imp, _f, tier) in diagnostics.OPTIONAL_DEPENDENCIES.items()
             if tier in diagnostics.INSTALLABLE_TIERS}
    names |= {e["package"] for e in diagnostics_report.MODEL_ENGINE_REGISTRY if e.get("package")}
    return {n for n in names
            if diagnostics.canonical_dist(diagnostics.pip_install_name(n))
            not in diagnostics.NOT_OFFERED_FOR_INSTALL}


def unqueueable_reason(keys) -> str | None:
    """Why these keys can't be planned or queued, else None. The CUDA torch
    triple comes from a fixed index through its own GPU PyTorch setup; a plain
    `pip install torch` here would swap it for the CPU wheel."""
    known = installable_packages()
    for key in keys:
        if key not in known:
            return "Unknown or non-installable package."
    if INSTALL_WITHOUT_DEPS & set(keys) and set(keys) - RAPIDOCR_KEYS - PADDLE_KEYS:
        # --no-deps covers the whole command, so other packages would lose their own requirements.
        return ("RapidOCR and PaddleOCR are installed on their own, without other packages "
                "in the same install.")
    if set(keys) >= set(ORT_SWAP_PARTNER):
        return "onnxruntime and onnxruntime-gpu replace each other, so only one can be installed."
    if "onnxruntime-gpu" in keys and not shutil.which("nvidia-smi"):
        return "The Korean GPU text reader needs an NVIDIA GPU."
    if any(k in diagnostics_torch.TORCH_FAMILY for k in keys) and shutil.which("nvidia-smi"):
        return ("PyTorch on an NVIDIA PC is set up under GPU PyTorch, not here, so it keeps "
                "its CUDA build.")
    return None


def dependency_flags(keys) -> list:
    """`--no-deps` for the keys that must not pull their own requirements, else nothing."""
    return ["--no-deps"] if INSTALL_WITHOUT_DEPS & set(keys) else []


def install_dists(keys) -> list:
    """Dist names for `keys`. The contrib build already provides cv2, so a plain
    opencv-python asked for beside a key that pulls contrib would only make the
    plan refuse the pair as two OpenCV flavours."""
    skip_plain_cv2 = bool(NEEDS_CV2_CONTRIB & set(keys))
    dists = [_PINS.get(k) or diagnostics.pip_install_name(k)
             for k in keys if not (skip_plain_cv2 and k == "cv2")]
    extras = [r for k in keys for r in PADDLE_REQUIREMENTS.get(k, ())]
    return list(dict.fromkeys(dists + extras))


def install_argv(keys, python: str | None = None, torch_pins_path: str | None = None,
                 project_root: str | None = None, specs: list | None = None) -> list:
    """The literal `pip install` argv for these keys: the registry's dist
    names, constraints.txt's caps, and a pin file holding the installed torch
    family so a dependent package can't swap a CUDA torch for a CPU one.
    `specs` replaces the dist names when an update asks for something else
    (`dist==target`, or `--upgrade dist`)."""
    reqs = install_dists(keys) if specs is None else specs
    argv = [python or sys.executable, "-m", "pip", "install", *diagnostics.PIP_INSTALL_FLAGS,
            *reqs, *dependency_updates.constraints_pip_args(project_root or ROOT)]
    argv[argv.index("install") + 1:argv.index("install") + 1] = dependency_flags(keys)
    if torch_pins_path:
        argv += ["-c", torch_pins_path]
    return argv


def cv2_swap_names(keys, installed: dict) -> list:
    """Plain OpenCV dists to remove before installing `keys`, from {canonical
    dist: version}. Only when a key needs the contrib build and it is not
    installed yet: plain and contrib share one 'cv2' folder, so the plain one
    must go first or the two break each other."""
    if not NEEDS_CV2_CONTRIB & set(keys) or CV2_CONTRIB in installed:
        return []
    return [n for n in CV2_SWAP_UNINSTALLABLE if n in installed]


def swap_names(keys, installed: dict) -> list:
    """Every installed dist to remove before installing `keys`: the plain OpenCV
    (cv2_swap_names) and the onnxruntime build the key replaces."""
    ort = [ORT_SWAP_PARTNER[k] for k in keys if ORT_SWAP_PARTNER.get(k) in installed]
    return cv2_swap_names(keys, installed) + ort


def uninstall_argv(name: str, python: str | None = None) -> list:
    """The literal `pip uninstall -y NAME` argv. No flag and no name beyond
    SWAP_UNINSTALLABLE can reach it."""
    if name not in SWAP_UNINSTALLABLE:
        raise ValueError("not an uninstallable package")
    return [python or sys.executable, "-m", "pip", "uninstall", "-y", name]


def preflight_argv(install: list) -> list:
    """The install argv resolved without changing anything. It runs before an
    uninstall: the uninstall is local and always works, but the restore after
    a failed install needs the index, so the swap must not start unless pip
    can already resolve the install."""
    return [*install, "--dry-run", "--quiet"]


def write_torch_pins(keys):
    """Path of a temporary constraints file pinning the installed torch family
    (the caller removes it), or None when there is nothing to pin or the keys
    are themselves torch packages."""
    if any(k in diagnostics_torch.TORCH_FAMILY for k in keys):
        return None
    pins = diagnostics_torch.torch_pin_lines()
    if not pins:
        return None
    fd, path = tempfile.mkstemp(prefix="baihe-torch-pins-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(pins) + "\n")
    return path
