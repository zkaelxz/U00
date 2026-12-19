"""services/web_bundle_service.py -- the web app (`frontend/dist`) as a signed content pack file: checks a
bundle against the shipped screens, and serves one from memory while the switch is on.

A bundle is only usable when it was built for the same API as this server (its `api-schema.sha` equals
the shipped dist's), is self-contained (every asset index.html names is inside it) and is plain files with
safe names and known types. Any failure means the shipped screens are served. A signed bundle is code that
runs in every user's browser, so it carries the signer's trust exactly like an installer.
"""

import io
import os
import re
import threading
import time
import zipfile

from services import content_pack_service

KIND = "web_bundle"
MAX_BUNDLE_BYTES = 6 * 1024 * 1024
SWITCH_KEY = "content_pack_web_bundle"
STAMP_NAME = "api-schema.sha"
MAX_MEMBERS = 400
MAX_UNPACKED_BYTES = 24 * 1024 * 1024
MAX_MEMBER_BYTES = 5 * 1024 * 1024
ALLOWED_EXTENSIONS = frozenset({
    ".html", ".js", ".mjs", ".css", ".json", ".map", ".webmanifest", ".svg", ".png", ".jpg", ".jpeg",
    ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".txt", ".wasm"})
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,99}){0,5}$")
_ASSET_REF = re.compile(r'''(?:src|href)=["']/?(assets/[^"'?#]+)''')
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
# The decision is asked on every asset request; a settings read each time would be wasted work.
_DECISION_TTL_SECONDS = 2.0

_lock = threading.Lock()
_shipped_dist: str | None = None
_cache: dict = {"blob": None, "bundle": None}
_decision: dict = {"at": 0.0, "bundle": None}


def set_shipped_dist(path) -> None:
    global _shipped_dist
    _shipped_dist = os.fspath(path)
    invalidate()


def invalidate() -> None:
    with _lock:
        _decision["at"] = 0.0


def _stamp_of(dist: str | None) -> str | None:
    if not dist:
        return None
    try:
        with open(os.path.join(dist, STAMP_NAME), "r", encoding="ascii") as fh:
            text = fh.read(128).strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if _HEX64.match(text) else None


def _read_names(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo] | None:
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if not infos or len(infos) > MAX_MEMBERS or sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
        return None
    names = {}
    for info in infos:
        name = info.filename
        if (not _NAME.match(name) or ".." in name or name in names or info.file_size > MAX_MEMBER_BYTES
                or info.flag_bits & 0x1 or (name != STAMP_NAME and
                                            os.path.splitext(name)[1].lower() not in ALLOWED_EXTENSIONS)):
            return None
        names[name] = info
    return names


def validate(data: bytes) -> bool:
    """The check a bundle must pass before it is ever served. Never raises."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = _read_names(zf)
            if names is None or "index.html" not in names or STAMP_NAME not in names:
                return False
            if not _HEX64.match(zf.read(STAMP_NAME).decode("ascii").strip()):
                return False
            if zf.testzip() is not None:
                return False
            index = zf.read("index.html").decode("utf-8")
            return all(ref in names for ref in _ASSET_REF.findall(index))
    except Exception:  # noqa: BLE001 - any odd input means "not a usable bundle"
        return False


content_pack_service.register_kind(KIND, MAX_BUNDLE_BYTES, validate)


class Bundle:
    """The checked bundle's files, read from its bytes on demand."""

    def __init__(self, blob: bytes):
        self._zip = zipfile.ZipFile(io.BytesIO(blob))
        self._names = _read_names(self._zip) or {}
        self._lock = threading.Lock()

    def stamp(self) -> str | None:
        """The API types this bundle was built for; compared with the shipped screens' in active()."""
        with self._lock:
            return self._zip.read(STAMP_NAME).decode("ascii").strip() if STAMP_NAME in self._names else None

    def read(self, name: str) -> bytes | None:
        if name not in self._names or name == STAMP_NAME:
            return None
        with self._lock:
            return self._zip.read(name)


def switch_on() -> bool:
    from services import settings_service
    try:
        return settings_service.get(SWITCH_KEY) is True
    except Exception:  # noqa: BLE001 - an unreadable setting means the shipped screens
        return False


def set_switch(value: bool) -> None:
    import db
    db.set_app_setting(SWITCH_KEY, bool(value))
    invalidate()


def active() -> Bundle | None:
    """The bundle to serve right now, or None for the shipped screens."""
    now = time.monotonic()
    with _lock:
        if now - _decision["at"] < _DECISION_TTL_SECONDS:
            return _decision["bundle"]
    bundle = None
    if switch_on():
        blob = content_pack_service.read_file(KIND)
        if blob is not None:
            with _lock:
                if _cache["blob"] is not blob:
                    _cache.update(blob=blob, bundle=Bundle(blob))
                bundle = _cache["bundle"]
            # Compared here, not in validate(): a bundle built for another API must only stop
            # the screens, not discard the model list that rides in the same pack.
            shipped = _stamp_of(_shipped_dist)
            if shipped is None or bundle.stamp() != shipped:
                bundle = None
    with _lock:
        _decision.update(at=now, bundle=bundle)
    return bundle


def read_served_file(name: str) -> bytes | None:
    """One file of the web app as it is served right now: from the active bundle when it has the file,
    else from the shipped screens. `name` is a fixed name chosen by the caller, never client input."""
    bundle = active()
    data = bundle.read(name) if bundle is not None else None
    if data is not None or not _shipped_dist:
        return data
    try:
        with open(os.path.join(_shipped_dist, name), "rb") as fh:
            data = fh.read(MAX_MEMBER_BYTES + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_MEMBER_BYTES else None
