"""services/content_pack_service.py -- the signed content pack: small data files fetched from the
release repository, verified, kept in the data folder and read in place of the copy that ships
with the app.

A pack is one zip (`pack-manifest.json` plus `files/<name>`), signed like an installer with the
release key. Only kinds registered here are ever read, only as bytes from inside the zip (nothing
is extracted, nothing is executed), and any failure means the built-in copy is used. Only the
newest pack is kept, and one older than the newest ever accepted is refused (a retracted pack must
not come back); the master switch is the app setting `content_pack_enabled`.
"""

import hashlib
import io
import json
import os
import re
import threading
import zipfile
from dataclasses import dataclass
from typing import Callable

import db
import portable
from lib import release_signature
from lib.errors import ConflictError, DependencyUnavailableError, NotFoundError, ServiceError

ENABLED_KEY = "content_pack_enabled"
HIGH_WATER_KEY = "content_pack_high_water"
FOLDER_NAME = "content_packs"
RELEASE_TAG = "content-pack"
# The version is part of the signed name, so a signature can't be replayed for an older pack
# and no installer's signature verifies a pack.
ASSET_RE = re.compile(r"^BaiheStudio-Content-(\d{1,6})\.zip$")
MANIFEST_NAME = "pack-manifest.json"
SCHEMA = 1
MAX_PACK_BYTES = 8 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_FILES = 64
_MAX_TEXT_BYTES = 4096
_MAX_RELEASE_JSON_BYTES = 2_000_000
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_MEMBER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

_fetch_lock = threading.Lock()
_state_lock = threading.Lock()
_last_error: str | None = None
# (path, mtime, size) -> the checked pack: its manifest and the bytes of each file that passed.
# Reads are served from these bytes, so a zip swapped on disk after its check is never read.
_verified_memo: dict = {}


@dataclass(frozen=True)
class Kind:
    """What a pack file of one kind may be: its size cap and the check it must pass, which is the
    same check the shipped copy of that data passes."""
    max_bytes: int
    validate: Callable[[bytes], bool]
    # For data that lives in a store of its own: called with the file's bytes once a new pack is installed.
    apply: Callable[[bytes], None] | None = None


_KINDS: dict[str, Kind] = {}


def register_kind(name: str, max_bytes: int, validate: Callable[[bytes], bool],
                  apply: Callable[[bytes], None] | None = None) -> None:
    _KINDS[name] = Kind(max_bytes, validate, apply)


def enabled() -> bool:
    from services import settings_service
    try:
        return settings_service.get(ENABLED_KEY) is not False
    except Exception:  # noqa: BLE001 - a settings read failure must leave the built-in copy in use
        return False


def set_enabled(value: bool) -> None:
    db.set_app_setting(ENABLED_KEY, bool(value))


def _folder() -> str:
    return os.path.join(portable.data_dir(), FOLDER_NAME)


def _paths(slot: str) -> tuple[str, str]:
    return (os.path.join(_folder(), f"{slot}.zip"), os.path.join(_folder(), f"{slot}.sig"))


def zip_name(pack_version: int) -> str:
    return f"BaiheStudio-Content-{pack_version}.zip"


def _public_key():
    from services import update_service as gh
    try:
        return gh._release_public_key()
    except ServiceError:
        return None


def parse_manifest(raw: bytes) -> dict | None:
    """The manifest reduced to what the loader uses, or None for anything unusable. Entries of a
    kind this copy doesn't know are skipped, so a newer pack can carry kinds an older app ignores."""
    from services import update_service as gh
    try:
        m = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(m, dict) or m.get("schema") != SCHEMA:
        return None
    version = m.get("pack_version")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        return None
    bounds = {}
    for key in ("min_app_version", "max_app_version"):
        value = m.get(key)
        if value is not None and (not isinstance(value, str) or gh.parse_version(value) is None):
            return None
        bounds[key] = value
    entries = m.get("files")
    if not isinstance(entries, list) or len(entries) > MAX_FILES:
        return None
    files: dict[str, dict] = {}
    for e in entries:
        if not isinstance(e, dict):
            return None
        kind, name, sha, size = e.get("kind"), e.get("name"), e.get("sha256"), e.get("size")
        if not isinstance(kind, str) or kind not in _KINDS:
            continue
        if (kind in files or not isinstance(name, str) or not _MEMBER_NAME.match(name)
                or not isinstance(sha, str) or not _HEX64.match(sha)
                or isinstance(size, bool) or not isinstance(size, int)
                or not 0 < size <= _KINDS[kind].max_bytes):
            return None
        files[kind] = {"name": name, "sha256": sha, "size": size}
    return {"pack_version": version, "files": files, **bounds}


def _app_version_ok(manifest: dict) -> bool:
    from services import update_service as gh
    current = gh.current_version()
    if current is None:  # a source checkout updates through git, so it has no version to compare
        return True
    now = gh.parse_version(current)
    for key, ok in (("min_app_version", lambda b: now >= b), ("max_app_version", lambda b: now <= b)):
        if manifest.get(key) is not None and not ok(gh.parse_version(manifest[key])):
            return False
    return True


def _read_member(zf: zipfile.ZipFile, name: str, cap: int) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > cap:
        return None
    with zf.open(info) as fh:
        data = fh.read(cap + 1)
    return data if len(data) <= cap else None


def high_water() -> int:
    from services import settings_service
    try:
        value = settings_service.get(HIGH_WATER_KEY)
    except Exception:  # noqa: BLE001 - unreadable settings must not let an old pack in
        return 2 ** 31
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _check_pack(zip_path: str, sig_path: str, key=None) -> dict | None:
    """{"manifest", "files": {kind: bytes}} when the zip's signature, manifest and every known
    file check out, else None. Everything is parsed from the one blob that was hashed, and the
    result, failures included, is cached by file identity so a bad pack isn't re-hashed on every read."""
    try:
        st = os.stat(zip_path)
        key = key or _public_key()
        if key is None or st.st_size > MAX_PACK_BYTES:
            return None
        # Registered kinds are part of the identity: a kind registered after a first check must not
        # stay ignored because that check was remembered without it.
        ident = (zip_path, st.st_mtime_ns, st.st_size, tuple(sorted(_KINDS)))
        if ident in _verified_memo:
            return _verified_memo[ident]
    except Exception:  # noqa: BLE001 - a missing or unreadable file means no pack
        return None
    try:
        checked = _verify(zip_path, sig_path, key)
    except Exception:  # noqa: BLE001 - zipfile raises many types for damaged input; all mean "not usable"
        checked = None
    _remember(ident, checked)
    return checked


def _verify(zip_path: str, sig_path: str, key) -> dict | None:
    with open(zip_path, "rb") as fh:
        blob = fh.read(MAX_PACK_BYTES + 1)
    if len(blob) > MAX_PACK_BYTES:
        return None
    with open(sig_path, "rb") as fh:
        signature = release_signature.parse_signature(fh.read(1024))
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        raw = _read_member(zf, MANIFEST_NAME, MAX_MANIFEST_BYTES)
        manifest = parse_manifest(raw) if raw is not None else None
        # The signed name carries the version, so it comes from the manifest before the check.
        if manifest is None or not release_signature.verify(
                key, signature, zip_name(manifest["pack_version"]), hashlib.sha256(blob).hexdigest()):
            return None
        if not _app_version_ok(manifest):
            return None
        files = {}
        for kind, entry in manifest["files"].items():
            data = _read_member(zf, "files/" + entry["name"], entry["size"])
            if (data is None or len(data) != entry["size"]
                    or hashlib.sha256(data).hexdigest() != entry["sha256"]
                    or not _KINDS[kind].validate(data)):
                return None
            files[kind] = data
    return {"manifest": manifest, "files": files}


def _remember(ident, checked) -> None:
    if len(_verified_memo) >= 4:
        _verified_memo.clear()
    _verified_memo[ident] = checked


def _active() -> dict | None:
    """The current pack when it passes its checks and is not older than the newest ever accepted.
    No fallback to an older pack: that one may be the one that was retracted."""
    pack = _check_pack(*_paths("current"))
    if pack is None or pack["manifest"]["pack_version"] < high_water():
        return None
    return pack


def read_file(kind: str) -> bytes | None:
    """The pack's file of this kind, or None, which always means: use the built-in copy."""
    if kind not in _KINDS or not enabled():
        return None
    try:
        pack = _active()
        return pack["files"].get(kind) if pack else None
    except Exception:  # noqa: BLE001 - never let a pack problem reach a caller
        return None


def status() -> dict:
    """Names, numbers and booleans only: never a path or a URL."""
    pack = _active() if enabled() else None
    return {"enabled": enabled(),
            "pack_version": pack["manifest"]["pack_version"] if pack else None,
            "kinds": sorted(pack["files"]) if pack else [],
            "last_error": _last_error}


def _asset_url(assets: dict, name: str) -> str:
    asset = assets.get(name)
    url = asset.get("browser_download_url") if isinstance(asset, dict) else None
    if not isinstance(url, str):
        raise DependencyUnavailableError("The published content pack is incomplete, so it was not fetched.")
    return url


def fetch_latest() -> dict:
    """Fetches the newest pack the release repository holds and keeps it when it is signed by the
    release key, valid, built for this app version and newer than the one held. Returns
    {"pack_version", "changed"}."""
    from services import update_service as gh

    global _last_error
    if not enabled():
        raise ConflictError("Content packs are turned off, so nothing was fetched.")
    if not _fetch_lock.acquire(blocking=False):
        raise ConflictError("A content pack fetch is already running.")
    try:
        try:
            return _fetch(gh)
        except ServiceError as exc:
            from engine_backends.shared import redact_secrets
            with _state_lock:
                _last_error = redact_secrets(exc.message)
            raise
        except Exception:
            with _state_lock:
                _last_error = "The content pack couldn't be fetched."
            raise
    finally:
        _fetch_lock.release()


def _fetch(gh) -> dict:
    global _last_error
    key = _public_key()
    if key is None:
        raise ConflictError("This copy has no release key, so content packs can't be checked. "
                            "Nothing was fetched.")
    try:
        release = json.loads(gh.read_small(
            f"https://api.github.com/repos/{gh.releases_repo()}/releases/tags/{RELEASE_TAG}",
            _MAX_RELEASE_JSON_BYTES, accept="application/vnd.github+json"))
    except ServiceError as exc:
        if getattr(exc, "details", None) == {"http_status": 404}:
            raise NotFoundError("No content pack has been published yet.") from None
        raise
    except ValueError:
        raise DependencyUnavailableError("GitHub's answer wasn't readable.") from None
    assets = {a.get("name"): a for a in (release.get("assets") or []) if isinstance(a, dict)} \
        if isinstance(release, dict) else {}
    versions = [int(m.group(1)) for m in (ASSET_RE.match(str(n)) for n in assets) if m]
    if not versions:
        raise DependencyUnavailableError("The published content pack is incomplete, so it was not fetched.")
    zname = zip_name(max(versions))
    urls = {name: _asset_url(assets, name) for name in (zname, zname + ".sha256", zname + ".sig")}
    parts = gh.read_small(urls[zname + ".sha256"], _MAX_TEXT_BYTES).decode("utf-8", "replace").split()
    digest = parts[0].lower() if parts else ""
    if not _HEX64.match(digest):
        raise ConflictError("The published content pack's checksum isn't usable, so nothing was fetched.")
    try:
        signature = release_signature.parse_signature(
            gh.read_small(urls[zname + ".sig"], gh.MAX_SIGNATURE_FILE_BYTES))
    except release_signature.SignatureFormatError:
        raise ConflictError("The content pack's signature file isn't usable, so nothing was kept.") from None
    folder = _folder()
    os.makedirs(folder, exist_ok=True)
    staged_zip, staged_sig = (os.path.join(folder, "new.zip"), os.path.join(folder, "new.sig"))
    try:
        gh.fetch_verified(urls[zname], staged_zip, assets[zname].get("size"), MAX_PACK_BYTES,
                          digest, key, signature, zname, lambda _n: None, what="content pack")
        with open(staged_sig, "wb") as fh:
            fh.write(release_signature.format_signature(signature).encode("ascii"))
        checked = _check_pack(staged_zip, staged_sig, key)
        if checked is None:
            raise ConflictError("The content pack didn't pass its checks, so it was deleted. "
                                "The built-in data stays in use.")
        manifest = checked["manifest"]
        held = _active()
        newest = max(high_water(), held["manifest"]["pack_version"] if held else 0)
        if manifest["pack_version"] <= newest:
            return {"pack_version": newest, "changed": False}
        _install(staged_zip, staged_sig, manifest["pack_version"])
    finally:
        for path in (staged_zip, staged_sig):
            try:
                os.remove(path)
            except OSError:
                pass
    with _state_lock:
        _last_error = None
    return {"pack_version": manifest["pack_version"], "changed": True}


def _install(new_zip: str, new_sig: str, pack_version: int) -> None:
    """The new pack replaces the current one. The high-water mark moves last: if a replace fails
    (a file an antivirus holds), the same pack can be fetched again instead of being refused for
    good. A reader between the two replaces sees a mismatched pair, which fails verification."""
    cur_zip, cur_sig = _paths("current")
    os.replace(new_zip, cur_zip)
    os.replace(new_sig, cur_sig)
    db.set_app_setting(HIGH_WATER_KEY, pack_version)
    _apply_installed()


def _apply_installed() -> None:
    """Hands each file that has an `apply` to it; one kind failing never stops the others or the install."""
    for name, kind in list(_KINDS.items()):
        if kind.apply is None:
            continue
        try:
            data = read_file(name)
            if data is not None:
                kind.apply(data)
        except Exception:  # noqa: BLE001 - the pack stays installed; the data just isn't taken up
            pass


def refresh_quietly() -> None:
    """Fetch in the background after an update check; a failure only shows in status."""
    if not enabled():
        return

    def _run():
        try:
            fetch_latest()
        except Exception:  # noqa: BLE001 - offline or a bad pack must not disturb the app
            pass

    threading.Thread(target=_run, daemon=True).start()
