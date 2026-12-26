"""
portable.py -- "the whole app folder just works when copied
elsewhere" mode.

Off by default: model downloads (Whisper, pyannote, OmniVoice, the
audio-separator backend, ...) go to their libraries' own OS-standard
cache locations (~/.cache/huggingface, ~/.cache/audio-separator-models),
exactly as they would for any other Python tool using them -- unchanged
from before this step. db.py's own library/ folder was already relative
to the app's own directory (LIBRARY_DIR, set from __file__), so that part
of "portable" was already true; what wasn't is every model cache this
app's own code doesn't itself manage but still triggers downloads for.

On (see is_portable() for how it's turned on): every model cache this
app's own code points at is redirected inside a model_cache/ folder next
to this file instead, so the whole app folder -- library and downloaded
models included -- can be copied to a USB stick or a new machine and
just works there, AS LONG AS Python and the system tools this app
already needs (ffmpeg, a JS runtime, optionally CUDA/Ollama) are already
present on that machine too. This moves the app and its data, not the
need for those to already be installed -- see the README's own
"Portable mode" section for the real limit stated plainly, the same
caution the roadmap itself calls for.

Must be activated (activate_portable_mode()) before any other module in
this app is imported: huggingface_hub and torch each read their own
cache-location environment variable once, at their own first import,
not on every call -- api/__main__.py calls this before its
other imports for exactly that reason. A module that imports one of
them at ITS OWN top level (audio_preprocess.py, torch-backed ASR/TTS/OCR
backends) must not be imported anywhere before this runs either.

Installed copies (the Windows installer) keep their data out of
the program folder: an INSTALLED marker file next to this one says so,
and its first line names the data folder. data_dir() is where db.py puts library/,
settings_service.py puts .env, and -- for an installed copy --
activate_portable_mode() points the model caches (model_cache/). A
source checkout has no marker, so data_dir() stays this folder, exactly
as before. BAIHE_DATA_DIR overrides both.
"""
import json
import os
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
_MARKER_PATH = os.path.join(APP_DIR, "PORTABLE")
_INSTALLED_MARKER_PATH = os.path.join(APP_DIR, "INSTALLED")
DATA_DIR_ENV = "BAIHE_DATA_DIR"

# Everything this mode redirects lives under one folder, so "copy this
# whole app folder" really does carry every downloaded model with it.
MODEL_CACHE_DIR = os.path.join(APP_DIR, "model_cache")

# {env var this app's own code (or a library it calls) reads for a model
# cache location: the subfolder under MODEL_CACHE_DIR it gets redirected
# to}. HF_HOME is huggingface_hub's own (used by faster-whisper, pyannote,
# transformers-backed models); TORCH_HOME is torch.hub's; the last one is
# this app's own env var, read by audio_preprocess.py, for a cache
# location with no standard env var of its own.
_REDIRECTS = {
    "HF_HOME": "huggingface",
    "TORCH_HOME": "torch",
    "BAIHE_AUDIO_SEP_MODEL_DIR": "audio-separator-models",
}


def is_portable() -> bool:
    """True if any of: a PORTABLE marker file sits next to this one (what
    a portable copy of the app folder would carry with it -- see the
    README), --portable was passed on the command line, or
    BAIHE_PORTABLE=1 is set in the environment (what start.bat's own
    portable launch path sets, so the marker file doesn't have to be
    created by hand for that route)."""
    return (os.path.exists(_MARKER_PATH) or "--portable" in sys.argv
            or os.environ.get("BAIHE_PORTABLE", "").strip().lower() in ("1", "true", "yes"))


def is_installed() -> bool:
    """True only for a copy with the INSTALLED marker the Windows
    installer's install step writes. Nothing else counts (no guessing from
    the folder layout), so a source checkout is never taken for an install.
    An install whose marker is missing (an interrupted upgrade) is refused
    by installer/launcher.py until Setup is run again, so it never keeps its
    library in the program folder either."""
    return os.path.isfile(_INSTALLED_MARKER_PATH)


# What a source checkout records in its library instead of an installed
# version: the release being worked towards, as a pre-release. Older installed
# copies compare only major.minor.patch, so they refuse a checkout library
# made after their release, while that release itself opens it. Bump it to the
# next version right after tagging (release/CHECKLIST.md); a test fails if a
# newer release note exists.
SOURCE_VERSION = "0.3.5-dev"


def installed_app_version():
    """The version in `<install dir>/manifest.json` (written by
    installer/build_installer.py), or None for a source checkout or a
    manifest that isn't Baihe Studio's. Lives here because db.py, below the
    services, needs it and must stay importable on its own."""
    if not is_installed():
        return None
    try:
        with open(os.path.join(os.path.dirname(APP_DIR), "manifest.json"), encoding="utf-8") as fh:
            manifest = json.loads(fh.read(2_000_000))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("product") != "Baihe Studio":
        return None
    version = manifest.get("app_version")
    return version if isinstance(version, str) else None


def app_update_version():
    """The version of the running program files after an app-only update, or
    None when Setup put them there. During such an update's trial start
    installed_app_version still names the old version, on purpose, so this is
    the only thing that tells the new one apart."""
    if not is_installed():
        return None
    try:
        with open(os.path.join(APP_DIR, "app-manifest.json"), encoding="utf-8") as fh:
            manifest = json.loads(fh.read(2_000_000))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("product") != "Baihe Studio":
        return None
    version = manifest.get("version")
    return version if isinstance(version, str) else None


class UnknownDataDirError(RuntimeError):
    """The INSTALLED marker doesn't name a data folder. Setup always writes one, so the file is
    damaged (a power cut can leave it empty). Never guessed: at the folder Setup offers by default
    there may be nothing, or another library than the one this copy has been using."""

    def __init__(self):
        super().__init__(
            "Baihe Studio can't tell where your library is: the file INSTALLED in its app folder, which names "
            "your data folder, can't be read. Start Baihe Studio again. If it still says this, run the Baihe "
            "Studio installer again and choose the same data folder; your library is kept. Nothing was created "
            "or changed.")


def _marker_data_dir() -> str:
    """The data folder named on the INSTALLED marker's first non-blank,
    non-comment line, or "" if it names none (or can't be read). Only an
    absolute path counts, so a stray relative line can't point the
    library somewhere unexpected."""
    try:
        with open(_INSTALLED_MARKER_PATH, encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                return line if os.path.isabs(line) else ""
    except (OSError, UnicodeDecodeError):
        pass
    return ""


def data_dir() -> str:
    """Where this copy keeps its user data (library/, .env and, when
    installed, model_cache/): BAIHE_DATA_DIR if set; else, for an
    installed copy, the folder its INSTALLED marker names
    (UnknownDataDirError when it names none); else this app folder, as
    it always was."""
    override = os.environ.get(DATA_DIR_ENV, "").strip()
    if override:
        return os.path.abspath(override)
    if is_installed():
        folder = _marker_data_dir()
        if not folder:
            raise UnknownDataDirError()
        return folder
    return APP_DIR


def server_lock_path() -> str:
    """The file a server holds locked from before it opens the library until it exits. Not in
    the library folder: Windows won't rename a folder that has an open file in it, as a restore does."""
    return os.path.join(data_dir(), "launcher", "server.lock")


def _holds_only_the_service_log(folder: str) -> bool:
    """True for a data folder a background service brought back: set up before its log moved
    out of the data folder, the service makes <data>/library/logs/service before it starts
    Baihe. Setup leaves its own launcher folder in every data folder, so a real one has more."""
    for name in ("library", "logs", "service"):
        try:
            if os.listdir(folder) != [name]:
                return False
        except OSError:
            return False
        folder = os.path.join(folder, name)
    return True


def missing_data_dir_message() -> str:
    """Why Baihe must not start: its data folder isn't there, most often because the drive it
    is on isn't connected. "" when the folder exists, which for a source checkout is always.
    Starting anyway would make an empty library where the real one belongs. The path is for
    the PC owner's own console or message box only."""
    try:
        folder = data_dir()
    except UnknownDataDirError as e:
        return str(e)
    if _holds_only_the_service_log(folder):
        problem = "holds only the background service's log, not your library."
    elif os.path.isdir(folder):
        return ""
    else:
        problem = ("can't be found. If it is on a USB, external or network drive, connect it and start Baihe "
                   "Studio again.")
    if is_installed():
        way_out = ("If you moved or renamed your data folder, run the Baihe Studio installer again and enter the "
                   "folder it is in now. If you deleted it and want an empty library, run the installer again and "
                   "answer Yes.")
    else:
        way_out = "If you deleted it and want an empty library, create the folder again first."
    return f"Baihe Studio's data folder ({folder}) {problem} {way_out} Nothing was created or changed."


def activate_portable_mode() -> bool:
    """No-op, returning False, if neither portable mode is on nor this is
    an installed copy. Otherwise creates the model cache folder
    (MODEL_CACHE_DIR in portable mode, `<data_dir()>/model_cache` for an
    installed copy, so models land with the user's data rather than in
    scattered per-library caches the uninstaller can't find) and points
    every redirect above at a subfolder of it -- via
    os.environ.setdefault, so a value the user already set explicitly
    (their own HF_HOME, say) is respected, never silently overridden.
    Returns True if a redirect mode is on, regardless of whether any
    given variable was already set."""
    if is_portable():
        cache_dir = MODEL_CACHE_DIR
    elif is_installed():
        cache_dir = os.path.join(data_dir(), "model_cache")
    else:
        return False
    os.makedirs(cache_dir, exist_ok=True)
    for env_var, subdir in _REDIRECTS.items():
        os.environ.setdefault(env_var, os.path.join(cache_dir, subdir))
    return True
