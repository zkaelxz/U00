"""services/home_status_service.py -- what runs on this PC right now: the heavy-job line and the
services the owner listed, up or down, added to the Resources answer. Read-only apart from saving that list.

A service counts as up when something accepts a connection on its port on this PC. Only numbers,
names and booleans leave here: no paths, hosts or addresses.
"""

import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import db
from lib import heavy_line
from lib.errors import InvalidInputError
from services import settings_service

SERVICES_SETTING = "home_status_services"
MAX_SERVICES = 12
_CONNECT_SECONDS = 0.5
_NAME = re.compile(r"^[^\x00-\x1f<>]{1,40}$")


def get_services() -> list[dict]:
    """The saved {name, port} list; entries that are not valid are dropped rather than failing the page."""
    raw = settings_service.get(SERVICES_SETTING)
    out = []
    for item in raw if isinstance(raw, list) else []:
        name, port = (item.get("name"), item.get("port")) if isinstance(item, dict) else (None, None)
        if isinstance(name, str) and _NAME.match(name.strip()) and isinstance(port, int) \
                and not isinstance(port, bool) and 1 <= port <= 65535:
            out.append({"name": name.strip(), "port": port})
    return out[:MAX_SERVICES]


def set_services(items: list[dict]) -> list[dict]:
    """Saves the list whole; a bad entry refuses the whole save, so the page never shows one that was not kept."""
    if len(items) > MAX_SERVICES:
        raise InvalidInputError(f"List at most {MAX_SERVICES} services.")
    clean = []
    for item in items:
        name = str(item.get("name", "")).strip()
        port = item.get("port")
        if not _NAME.match(name):
            raise InvalidInputError("Each service needs a name of 1 to 40 characters.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise InvalidInputError(f"'{name}' needs a port between 1 and 65535.")
        clean.append({"name": name, "port": port})
    db.set_app_setting(SERVICES_SETTING, clean)
    return clean


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_CONNECT_SECONDS):
            return True
    except OSError:
        return False


def _heavy_job():
    job = heavy_line.read(heavy_line.default_folder())
    if job is None:
        return None
    try:
        since = float(job["since"]) if job.get("since") else None
        name = str(job["name"]).strip()
        # The label is typed on a command line and goes to phones, so it must look like a label, not a path.
        if not _NAME.match(name) or "/" in name or "\\" in name:
            name = "A heavy job"
        return {"name": name, "need_gb": round(float(job.get("need_mb") or 0) / 1024, 1),
                "running_seconds": None if since is None else max(0, round(time.time() - since))}
    except (TypeError, ValueError, OverflowError):
        return None  # a damaged line file must not take the services list down with it


_CACHE_SECONDS = 5
_cache: tuple = (0.0, None, None)  # (taken at, the saved list it was taken for, the answer)


def snapshot() -> dict:
    """The line and the listed services' up/down, for the Resources answer (a phone reads it: no ports).
    The Library's GPU line polls that answer often, so a reading is reused for a few seconds."""
    global _cache
    services = get_services()
    taken_at, listed, answer = _cache
    if answer is not None and listed == services and time.monotonic() - taken_at < _CACHE_SECONDS:
        return answer
    # Together, so a port that silently drops connections costs one wait, not one per service.
    with ThreadPoolExecutor(max_workers=MAX_SERVICES) as pool:
        up = list(pool.map(lambda s: _port_open(s["port"]), services))
    answer = {"heavy_job": _heavy_job(), "services": [{"name": s["name"], "up": u} for s, u in zip(services, up)]}
    _cache = (time.monotonic(), services, answer)
    return answer
