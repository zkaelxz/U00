"""services/sources_list_cache.py -- a few minutes' memory of a Browse list or a series, so opening it again costs the site no request."""

import threading
import time
from collections import OrderedDict
from typing import Any

_MAX_ENTRIES = 64
_lock = threading.Lock()
_kept: "OrderedDict[tuple, tuple[float, Any]]" = OrderedDict()


def get(key: tuple) -> Any:
    with _lock:
        hit = _kept.get(key)
        if hit is None or hit[0] < time.time():
            _kept.pop(key, None)
            return None
        _kept.move_to_end(key)
        return hit[1]


def put(key: tuple, value: Any, ttl_seconds: float) -> None:
    with _lock:
        _kept[key] = (time.time() + ttl_seconds, value)
        _kept.move_to_end(key)
        while len(_kept) > _MAX_ENTRIES:
            _kept.popitem(last=False)


def clear() -> None:
    with _lock:
        _kept.clear()
