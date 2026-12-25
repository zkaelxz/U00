"""
services/jellyfin_service.py -- the optional Jellyfin connector (roadmap
Off by default; API + filesystem only, never a Jellyfin plugin.

  - get_config / set_config / clear_key: the server URL, the library folder
    on this PC and an on/off switch are stored in app_settings; the API key
    goes to .env (BAIHE_JELLYFIN_API_KEY) like the engine keys. Nothing here
    returns, logs or puts the key in an error; callers see `key_configured`.
  - test_connection: GET /System/Info (server name and version only).
  - transcoding_video: GET /Sessions, reduced to one yes/no (a hardware video
    transcode on a server on this PC) for the GPU wait message
    (jobs/gpu_wait_message.py).
  - scan: a read-only report of the library's movies and episodes, with
    counts of the ones missing a subtitle in the target language. Changes
    nothing.
  - send_to_jellyfin: writes one drama's subtitle file (and, in the folder
    layout, optionally its video) where Jellyfin auto-detects it, then
    optionally asks Jellyfin to refresh. Next to an existing item it is
    "<media stem>.<lang>.<ext>" beside the media file; as a new title it is
    "<library>/<Title>/<Title>.<lang>.<ext>" (plus "<Title>.<video ext>").
    An existing file is never overwritten unless `overwrite` is true, and
    nothing is ever written outside the configured library folder (a path
    Jellyfin reports is checked against it after resolving links).

Network: the URL must be http(s) with a host, no user name/password, query or
fragment. Every address it resolves to is checked at call time: loopback and
private LAN addresses are fine (Jellyfin usually runs on this PC or the LAN),
but link-local (cloud metadata), multicast, reserved and unspecified
addresses are refused, and so are Baihe's own ports on this PC (8600 or
BAIHE_API_PORT, 8756). The check is not pinned to the connection (the address
is the PC owner's own choice, and a key-write-gated setting). Requests carry
timeout=, follow no redirects, ignore proxy settings and read at most
MAX_RESPONSE_BYTES within READ_DEADLINE. Errors are fixed text: never the URL, a path or the key.

No FastAPI import: plain dicts in, plain dicts out.
"""
import contextlib
import errno
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import tempfile
from typing import Optional
from urllib.parse import urlsplit

import db
import env_reader
from core import ISO_639_2
from jobs import gpu_wait_message
from lib import http
from lib.safe_paths import contained as _inside, is_device_name
from services import (artifact_service, drama_service, export_service,
                      settings_service)
from lib.errors import (ConflictError, DependencyUnavailableError,
                                     InvalidInputError, NotFoundError)

log = logging.getLogger(__name__)

SETTING = "jellyfin"
KEY_ENV = ("BAIHE_JELLYFIN_API_KEY",)
HTTP_TIMEOUT = (3.05, 20)
PAGE_SIZE = 200
MAX_RESPONSE_BYTES = 20_000_000
READ_DEADLINE = 60.0
# The sessions read only picks the wording of a GPU wait message, so a slow
# server may cost a background thread a few seconds, never a job.
SESSIONS_TIMEOUT = (2.0, 3.0)
SESSIONS_DEADLINE = 5.0
MAX_SCAN_ITEMS = 5000
MAX_REPORT_ITEMS = 500
MAX_LIBRARY_DIR_LEN = 1000
FORMATS = ("srt", "ass")
FIELDS = ("en", "zh", "bilingual")
MEDIA = ("none", "source", "dubbed")
# Jellyfin matches "<stem>.<lang>.<ext>" against ISO 639 codes; the
# three-letter (ISO 639-2/B) forms are the ones its own language list uses.
LANG_CODES = ISO_639_2
# The two-letter code, its ISO 639-2/B form, and the /T form where it differs.
_LANG_ALIASES = {code: {code, iso} | ({"zho"} if code == "zh" else set())
                 for code, iso in LANG_CODES.items()}
_KEY_RE = re.compile(r"^[A-Za-z0-9]{16,128}$")
_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ITEM_REFRESH = {"metadataRefreshMode": "Default", "imageRefreshMode": "Default",
                 "replaceAllMetadata": "false", "replaceAllImages": "false"}
_VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v")

_UNREACHABLE = "Couldn't reach the Jellyfin server. Check the address and that it is running."
_BAD_KEY = "Jellyfin refused the API key. Create one in Jellyfin's Dashboard > API Keys."
_BAD_REPLY = "The Jellyfin server sent a reply this app could not read."
_DISABLED = "The Jellyfin connector is off. Turn it on in Settings first."
_WRITE_FAILED = "Could not write the file into the Jellyfin library folder."
_WRITE_DENIED = _WRITE_FAILED[:-1] + ": this app isn't allowed to write there."
_WRITE_DISK_FULL = _WRITE_FAILED[:-1] + ": the drive is full."
_REDIRECTED = ("The Jellyfin address redirects somewhere else. Enter the address Jellyfin "
               "itself uses (check http:// or https:// and the port).")
_NOT_JELLYFIN = ("That address answered, but not as a Jellyfin server. Check the port and any "
                 "base path set in Jellyfin's networking settings.")
_SERVER_ERROR = "The Jellyfin server reported an error. Try again, or check its logs."


# --- settings ----------------------------------------------------------------

def _stored() -> dict:
    saved = db.get_app_setting(SETTING) or {}
    return saved if isinstance(saved, dict) else {}


def _api_key() -> Optional[str]:
    """Server-side only."""
    return env_reader.resolve_env_names(KEY_ENV)


def get_config() -> dict:
    s = _stored()
    return {"enabled": bool(s.get("enabled")), "server_url": s.get("server_url") or None,
            "library_dir": s.get("library_dir") or None,
            "key_configured": bool(_api_key())}


def _check_library_dir(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidInputError("Enter the library folder Jellyfin reads.")
    value = value.strip()
    if len(value) > MAX_LIBRARY_DIR_LEN or any(ord(c) < 32 for c in value):
        raise InvalidInputError("That folder path is not valid.")
    if not os.path.isabs(value):
        raise InvalidInputError("Use a full folder path (for example D:\\Media\\Titles).")
    if not os.path.isdir(value):
        raise InvalidInputError("That folder does not exist on this PC.")
    return os.path.realpath(value)


def set_config(enabled: Optional[bool] = None, server_url: Optional[str] = None,
               library_dir: Optional[str] = None) -> dict:
    """Fields left as None keep their saved value; "" clears a text field."""
    changes = {}
    if server_url is not None:
        changes["server_url"] = settings_service.validate_endpoint_url(server_url) \
            if server_url.strip() else None
    if library_dir is not None:
        changes["library_dir"] = _check_library_dir(library_dir) if library_dir.strip() else None
    if enabled is not None:
        changes["enabled"] = bool(enabled)
    db.update_app_setting(SETTING, lambda stored: {**(stored if isinstance(stored, dict) else {}), **changes})
    return get_config()


def set_key(value, env_path: Optional[str] = None) -> dict:
    """Write-only: stores the key in .env; never echoes it back."""
    key = value.strip() if isinstance(value, str) else ""
    if not _KEY_RE.match(key):
        raise InvalidInputError("That does not look like a Jellyfin API key "
                                "(letters and digits only).")
    settings_service.write_env_var(KEY_ENV[0], key, env_path)
    return get_config()


def clear_key(env_path: Optional[str] = None) -> dict:
    settings_service.remove_env_vars(KEY_ENV, env_path)
    return get_config()


# --- HTTP ----------------------------------------------------------------------

def _check_target(url: str):
    """Refuses a server address that resolves anywhere a Jellyfin server
    cannot sensibly be (see the module docstring). The lookup itself has no
    timeout of its own: it relies on the OS resolver's timeout."""
    parts = urlsplit(url)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        infos = socket.getaddrinfo(parts.hostname, port, proto=socket.IPPROTO_TCP)
    except (OSError, ValueError, UnicodeError):
        raise DependencyUnavailableError(_UNREACHABLE) from None
    if not infos:
        raise DependencyUnavailableError(_UNREACHABLE)
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if (ip.is_link_local or ip.is_multicast or ip.is_unspecified
                or (ip.is_reserved and not ip.is_private)):
            raise InvalidInputError("That server address is not allowed.")
        if ip.is_loopback and port in settings_service.baihe_own_ports():
            raise InvalidInputError("That address is this app's own port, not Jellyfin.")


def _server() -> tuple[str, str]:
    cfg = _stored()
    if not cfg.get("enabled"):
        raise ConflictError(_DISABLED, details={"reason": "disabled"})
    url, key = cfg.get("server_url"), _api_key()
    if not url or not key:
        raise InvalidInputError("Set the Jellyfin server address and API key in Settings first.")
    return url, key


def _request(method: str, path: str, params: Optional[dict] = None,
             url: Optional[str] = None, key: Optional[str] = None,
             timeout=HTTP_TIMEOUT, deadline: float = READ_DEADLINE,
             quiet: bool = False):
    if url is None:
        url, key = _server()
    _check_target(url)
    try:
        # guard=None: the address is one the owner set through a local_only route
        # and may be on the LAN, which the public-address guard would refuse; no
        # redirects, and the key header never leaves the origin it was set for.
        resp = http.request(method, url + path, params=params,
                            headers={"Authorization": f'MediaBrowser Token="{key}"',
                                     "Accept": "application/json"},
                            timeout=timeout, deadline=deadline,
                            max_bytes=MAX_RESPONSE_BYTES, max_error_bytes=1,
                            guard=None, trust_env=False)  # a proxy would reach the LAN server
    except (http.ResponseTooLarge, http.ResponseTooSlow):
        raise DependencyUnavailableError(_BAD_REPLY) from None
    except http.FetchError:
        raise DependencyUnavailableError(_UNREACHABLE) from None
    if resp.status in (401, 403):
        raise DependencyUnavailableError(_BAD_KEY)
    if resp.status >= 300:
        # quiet: the GPU wait's sessions read repeats every 30 seconds while
        # a job waits, so its failures would flood the log; it falls back to
        # the plain message anyway.
        log.log(logging.DEBUG if quiet else logging.INFO, "Jellyfin answered HTTP %s", resp.status)
        raise DependencyUnavailableError(
            _REDIRECTED if resp.status < 400 else _NOT_JELLYFIN if resp.status in (404, 405)
            else _SERVER_ERROR if resp.status >= 500 else _UNREACHABLE)
    return resp.body


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError):
        raise DependencyUnavailableError(_BAD_REPLY) from None
    if not isinstance(data, dict):
        raise DependencyUnavailableError(_BAD_REPLY)
    return data


def test_connection() -> dict:
    """Works while the connector is off, so it can be checked before
    turning it on."""
    cfg = _stored()
    url, key = cfg.get("server_url"), _api_key()
    if not url or not key:
        raise InvalidInputError("Set the Jellyfin server address and API key first.")
    info = _json(_request("GET", "/System/Info", url=url, key=key))
    return {"ok": True, "server_name": str(info.get("ServerName") or "")[:200],
            "version": str(info.get("Version") or "")[:50]}


def _on_this_pc(url: str) -> bool:
    """True when the server address is this PC (loopback or one of its own
    addresses): only then can a Jellyfin transcode be what loads this GPU."""
    def addresses(host):
        ips = set()
        for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP):
            ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            ips.add(ip)
        return ips
    try:
        server = addresses(urlsplit(url).hostname)
        if server and all(ip.is_loopback for ip in server):
            return True
        return bool(server) and server <= addresses(socket.gethostname())
    except (OSError, ValueError, UnicodeError):
        return False


def _gpu_transcode(info) -> bool:
    # VideoCodec is the output video codec: empty for an audio-only (music)
    # transcode. A software transcode loads the CPU, not the GPU; older
    # servers that don't report the type count as no.
    return (isinstance(info, dict) and info.get("IsVideoDirect") is not True
            and bool(info.get("VideoCodec"))
            and str(info.get("HardwareAccelerationType") or "none").lower() != "none")


def transcoding_video() -> bool:
    """True when the connector is on, the server runs on this PC and Jellyfin
    reports a playback transcoding video on a GPU right now;
    remuxes, audio-only and software transcodes don't count. Raises like the
    other calls when it is off or unreachable; returns nothing about who is
    watching or what."""
    url, key = _server()
    if not _on_this_pc(url):
        return False
    body = _request("GET", "/Sessions", url=url, key=key, timeout=SESSIONS_TIMEOUT,
                    deadline=SESSIONS_DEADLINE, quiet=True)
    try:
        sessions = json.loads(body.decode("utf-8")) if body else []
    except (ValueError, UnicodeDecodeError):
        raise DependencyUnavailableError(_BAD_REPLY) from None
    if not isinstance(sessions, list):
        raise DependencyUnavailableError(_BAD_REPLY)
    return any(_gpu_transcode(playback.get("TranscodingInfo"))
               for playback in sessions if isinstance(playback, dict))


# Hand the check down to the GPU wait message (jobs sit below services). The
# lambda looks the function up on each call, so a patched one is used too.
gpu_wait_message.set_jellyfin_reader(lambda: transcoding_video())


# --- scan ------------------------------------------------------------------------

def _has_language(item: dict, language: str) -> bool:
    wanted = _LANG_ALIASES[language]
    for stream in item.get("MediaStreams") or []:
        if not isinstance(stream, dict) or stream.get("Type") != "Subtitle":
            continue
        # An external file named "x.zh-CN.srt" can come back as "zh-CN".
        if re.split(r"[-_]", str(stream.get("Language") or "").lower())[0] in wanted:
            return True
    return False


def _writable(library_dir: Optional[str], path) -> bool:
    """A file Baihe can put a subtitle beside: inside the library folder and
    a real file (a DVD or Blu-ray folder item has a folder as its Path)."""
    return bool(library_dir and isinstance(path, str) and path
                and _inside(library_dir, path) and os.path.isfile(path))


def scan(language: str = "en") -> dict:
    """Read-only: counts of movies/episodes with and without a subtitle in
    `language`, plus the missing ones (id, name, series, whether Baihe can
    write next to it). Nothing is changed on the server or on disk."""
    if language not in LANG_CODES:
        raise InvalidInputError("Unknown subtitle language.", details={"allowed": list(LANG_CODES)})
    library_dir = _stored().get("library_dir")
    total = with_subs = 0
    missing, others, start, truncated = [], [], 0, False
    while True:
        data = _json(_request("GET", "/Items", params={
            "Recursive": "true", "IncludeItemTypes": "Movie,Episode",
            "Fields": "MediaStreams,Path", "StartIndex": start, "Limit": PAGE_SIZE}))
        items = data.get("Items") or []
        if not isinstance(items, list):
            raise DependencyUnavailableError(_BAD_REPLY)
        for item in items:
            if not isinstance(item, dict):
                continue
            total += 1
            if _has_language(item, language):
                with_subs += 1
                continue
            writable = _writable(library_dir, item.get("Path"))
            # Items Baihe can write next to fill the report first: on a server
            # with other libraries they would otherwise be cut off behind those.
            bucket = missing if writable else others
            if len(missing) + (0 if writable else len(others)) < MAX_REPORT_ITEMS:
                bucket.append({
                    "id": str(item.get("Id") or "")[:64],
                    "name": str(item.get("Name") or "")[:300],
                    "series": (str(item["SeriesName"])[:300] if item.get("SeriesName") else None),
                    "season": item.get("ParentIndexNumber") if isinstance(
                        item.get("ParentIndexNumber"), int) else None,
                    "episode": item.get("IndexNumber") if isinstance(
                        item.get("IndexNumber"), int) else None,
                    "type": "episode" if item.get("Type") == "Episode" else "movie",
                    "writable": writable,
                })
            else:
                truncated = True
        start += len(items)
        record_total = data.get("TotalRecordCount")
        if not items or not isinstance(record_total, int) or start >= record_total:
            break
        if start >= MAX_SCAN_ITEMS:
            truncated = True
            break
    room = max(MAX_REPORT_ITEMS - len(missing), 0)
    return {"language": language, "total": total, "with_subtitles": with_subs,
            "missing": total - with_subs, "items": missing + others[:room],
            "truncated": truncated or len(others) > room}


# --- send --------------------------------------------------------------------------

_MAX_NAME_BYTES = 240


def _safe_name(text: str) -> str:
    name = re.sub(r"\s+", " ", _UNSAFE_NAME.sub(" ", text or ""))
    name = re.sub(r"(^|\s)\.+(?=\s|$)", " ", name)  # no "." / ".." parts
    # Bytes, not characters: a long CJK title passed the 255-byte name limit
    # once ".chi.srt" was added. The room left also covers the video extension.
    name = name[:120].encode("utf-8")[:_MAX_NAME_BYTES].decode("utf-8", "ignore").strip(" .")
    return f"_{name}" if is_device_name(name) else name


def _subtitle_text(drama_id: int, fmt: str, field: str, ass: Optional[dict] = None,
                   video: Optional[str] = None) -> str:
    """video: the file the subtitle will sit beside, when it is known; its
    shape sizes ASS rows. Without one, the title's own video is used."""
    if fmt == "ass":
        shape: dict = {"frame_aspect": export_service.video_frame_aspect(video)} if video else {}
        return export_service.generate_ass_text(drama_id, field=field, **(ass or {}), **shape)
    return export_service.generate_subtitle_text(drama_id, "srt", field)


def _item_media_path(item_id: str, library_dir: str) -> str:
    data = _json(_request("GET", "/Items", params={"Ids": item_id, "Fields": "Path"}))
    wanted = item_id.replace("-", "").lower()
    match = [i for i in (data.get("Items") or []) if isinstance(i, dict)
             and str(i.get("Id") or "").replace("-", "").lower() == wanted]
    path = match[0].get("Path") if match else None  # by id, never by list position
    if not isinstance(path, str) or not path:
        raise NotFoundError("Jellyfin has no media file for that item.")
    if not _inside(library_dir, path):
        raise InvalidInputError(
            "That item's file is outside the library folder set in Settings (or Jellyfin sees "
            "it under a different path), so the subtitle can't be placed next to it.")
    if not _writable(library_dir, path):
        raise NotFoundError("Jellyfin has no media file for that item.")
    return os.path.realpath(path)


def _source_media(drama_id: int, drama: dict, media: str) -> Optional[str]:
    if media == "none":
        return None
    if media == "dubbed":
        try:
            path = artifact_service.get_artifact(drama_id, "dubbed_video")["path"]
        except NotFoundError:
            path = None
        if not path or not os.path.isfile(path):
            raise InvalidInputError("There is no file from Video with the dub audio yet. Export one there first.")
        return path
    name = drama.get("source_video_filename") or ""
    path = os.path.join(db.drama_dir(drama_id), name) if name else ""
    if not name or name != os.path.basename(name) or not os.path.isfile(path):
        raise InvalidInputError("This title has no source video.")
    return path


def _check_free(dest: str, library_dir: str, overwrite: bool):
    if not _inside(library_dir, os.path.dirname(dest)):
        raise InvalidInputError("The destination is outside the library folder.")
    if os.path.lexists(dest) and not overwrite:
        raise ConflictError(f"{os.path.basename(dest)} already exists in the library. "
                            "Allow replacing it to overwrite.",
                            details={"reason": "exists", "file": os.path.basename(dest)})


def _place(src_or_text, dest: str, library_dir: str, overwrite: bool, *, text: bool):
    """Writes through a fresh, exclusively created temp file in the target
    folder (mkstemp: never an existing name or link someone planted), then
    re-checks the folder is still inside the library before the rename. A
    video is copied, never hard-linked, so the library file and Baihe's own
    file stay independent."""
    _check_free(dest, library_dir, overwrite)
    folder = os.path.dirname(dest)
    tmp = None
    creating = True
    try:
        os.makedirs(folder, exist_ok=True)
        if not _inside(library_dir, folder):  # swapped for a link after the check
            raise InvalidInputError("The destination is outside the library folder.")
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".baihe-", suffix=".tmp")
        creating = False
        with os.fdopen(fd, "wb") as out:
            if text:
                out.write(src_or_text.replace("\r\n", "\n").encode("utf-8"))
            else:
                with open(src_or_text, "rb") as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
        _check_free(dest, library_dir, overwrite)
        if os.path.realpath(os.path.dirname(tmp)) != os.path.realpath(folder):
            raise InvalidInputError("The destination is outside the library folder.")
        os.replace(tmp, dest)
        tmp = None
    except PermissionError:
        # Only a refused new file is a rights problem. Later on, Windows also says
        # "access denied" for a replaced file another program holds open (Jellyfin
        # reading the old subtitle), and reading Baihe's own video is not a library write.
        raise DependencyUnavailableError(_WRITE_DENIED if creating else _WRITE_FAILED) from None
    except OSError as exc:
        full = exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
        raise DependencyUnavailableError(_WRITE_DISK_FULL if full else _WRITE_FAILED) from None
    finally:
        if tmp:
            with contextlib.suppress(OSError):
                os.remove(tmp)


def send_to_jellyfin(drama_id: int, item_id: Optional[str] = None, fmt: str = "srt",
                     field: str = "en", language: Optional[str] = None, media: str = "none",
                     overwrite: bool = False, refresh: bool = True,
                     ass: Optional[dict] = None) -> dict:
    """Returns {"drama_id", "files": [names relative to the library folder],
    "refresh": "done" | "failed" | "skipped"}."""
    drama = db.get_drama(drama_id) if isinstance(drama_id, int) and drama_id > 0 else None
    if drama is None:
        raise NotFoundError("No title with that id.")
    if fmt not in FORMATS:
        raise InvalidInputError("Format must be srt or ass.", details={"allowed": list(FORMATS)})
    if field not in FIELDS:
        raise InvalidInputError("Unknown subtitle text.", details={"allowed": list(FIELDS)})
    if media not in MEDIA:
        raise InvalidInputError("Unknown media choice.", details={"allowed": list(MEDIA)})
    language = language or ("en" if field != "zh" else (drama.get("source_language") or "zh"))
    if language not in LANG_CODES:
        raise InvalidInputError("Unknown subtitle language.", details={"allowed": list(LANG_CODES)})
    cfg = _stored()
    if not cfg.get("enabled"):
        raise ConflictError(_DISABLED, details={"reason": "disabled"})
    library_dir = cfg.get("library_dir")
    if not library_dir or not os.path.isdir(library_dir):
        raise InvalidInputError("Set the Jellyfin library folder in Settings first.")
    if item_id is not None and not _ITEM_ID_RE.match(item_id):
        raise InvalidInputError("That Jellyfin item id is not valid.")
    if item_id and media != "none":
        raise InvalidInputError("Media is only copied when adding a new title folder.")
    if drama_service.job_running_for_drama(drama_id):  # e.g. a dubbed video still being written
        raise ConflictError("A background job is still running for this title. Wait for it to "
                            "finish, then send it to Jellyfin.", details={"reason": "job_running"})

    media_path = _item_media_path(item_id, library_dir) if item_id else None
    src = None if item_id else _source_media(drama_id, drama, media)
    text = _subtitle_text(drama_id, fmt, field, ass, video=media_path or src)
    if not text.strip():
        raise InvalidInputError("There are no subtitle lines to send yet.")
    code = LANG_CODES[language]
    files = []
    if media_path is not None:
        stem = os.path.splitext(os.path.basename(media_path))[0]
        dest = os.path.join(os.path.dirname(media_path), f"{stem}.{code}.{fmt}")
        _place(text, dest, library_dir, overwrite, text=True)
        files.append(dest)
    else:
        title = _safe_name(drama.get("title_en") or "") or _safe_name(drama.get("title_zh") or "") \
            or f"Drama {drama_id}"
        folder = os.path.join(library_dir, title)
        dest = os.path.join(folder, f"{title}.{code}.{fmt}")
        video_dest = None
        if src:
            ext = os.path.splitext(src)[1].lower()
            if ext not in _VIDEO_EXTS:
                raise InvalidInputError("That video type can't be added to Jellyfin.")
            video_dest = os.path.join(folder, f"{title}{ext}")
        for d in filter(None, (video_dest, dest)):  # refuse before writing anything
            _check_free(d, library_dir, overwrite)
        if video_dest:
            _place(src, video_dest, library_dir, overwrite, text=False)
            files.append(video_dest)
        _place(text, dest, library_dir, overwrite, text=True)
        files.append(dest)

    status = "skipped"
    if refresh:
        try:
            if item_id:  # "Default" runs the file scan that finds new external subtitles
                _request("POST", f"/Items/{item_id}/Refresh", params=_ITEM_REFRESH)
            else:
                _request("POST", "/Library/Refresh")
            status = "done"
        except (DependencyUnavailableError, InvalidInputError, ConflictError):
            status = "failed"
    return {"drama_id": drama_id, "refresh": status,
            "files": [os.path.relpath(p, library_dir) for p in files]}
