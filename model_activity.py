"""When each cached model was loaded and last handed out, for the Models in memory card; resets on restart."""

import threading
import time

_LOCK = threading.Lock()
# Keyed by id(model): the caches hold the same object for as long as it is loaded, and loaded()
# restarts the entry, so a new model reusing a freed object's id never inherits its times.
_SEEN: dict[int, tuple[float, float]] = {}


def loaded(model) -> None:
    """A model was just put in a cache."""
    now = time.time()
    with _LOCK:
        _SEEN[id(model)] = (now, now)


def used(model) -> None:
    """A cached model was handed out again; a model first seen here counts as loaded now."""
    now = time.time()
    with _LOCK:
        loaded_at = _SEEN.get(id(model), (now, now))[0]
        _SEEN[id(model)] = (loaded_at, now)


def seconds(model) -> tuple[float, float] | None:
    """(seconds since loaded, seconds since last used), None for a model never noted."""
    with _LOCK:
        seen = _SEEN.get(id(model))
    if seen is None:
        return None
    now = time.time()
    return max(0.0, now - seen[0]), max(0.0, now - seen[1])


def prune(live_models) -> None:
    """Drops the times of models no cache holds any more."""
    keep = {id(m) for m in live_models}
    with _LOCK:
        for key in [k for k in _SEEN if k not in keep]:
            del _SEEN[key]
