"""services/pricing_pack_service.py -- model prices from a signed content pack, laid over the shipped tables.

Prices feed the spend caps, so a pack can add or change a price but never remove one, and a changed
price must stay near the shipped one: a typo or hostile pack cannot make spending look free.
"""

import datetime
import json
import math
import re
import threading
import time

from engine_backends import pricing
from services import content_pack_service

KIND = "pricing"
MAX_PACK_BYTES = 256 * 1024
MAX_MODELS = 300
# A changed shipped price may move by this factor either way; a new model's price may not be
# below this fraction of the highest shipped rate in its family.
MAX_FACTOR = 20.0
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
_TTL_SECONDS = 5.0

_lock = threading.Lock()
_memo: dict = {"blob": None, "at": 0.0, "tables": None}


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _rates(entry) -> dict | None:
    if not isinstance(entry, dict) or set(entry) != {"input", "output"} or not all(_number(v) for v in entry.values()):
        return None
    return {"input": float(entry["input"]), "output": float(entry["output"])}


def _near(new: dict, old: dict) -> bool:
    return all(old[k] / MAX_FACTOR <= new[k] <= old[k] * MAX_FACTOR for k in ("input", "output"))


def _shipped_span(model: str) -> dict | None:
    """Lowest and highest shipped rate for a model across its base price and shipped scheduled changes,
    so a pack's own base price and schedule cannot stack two cuts on top of each other."""
    base = pricing.PRICING_PER_MILLION_TOKENS.get(model)
    if base is None:
        return None
    every = [base] + [r for _, r in pricing.SCHEDULED_PRICE_CHANGES.get(model, ())]
    return {"low": {k: min(r[k] for r in every) for k in base}, "high": {k: max(r[k] for r in every) for k in base}}


def _within_span(rates: dict, model: str) -> bool:
    span = _shipped_span(model)
    if span is None:
        ceiling = pricing._highest_family_rates(model)
        return ceiling is None or all(rates[k] * MAX_FACTOR >= ceiling[k] for k in rates)
    return all(span["low"][k] / MAX_FACTOR <= rates[k] <= span["high"][k] * MAX_FACTOR for k in rates)


def _date(value) -> datetime.date | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def parse(data: bytes) -> dict | None:
    """The overlay tables when the document passes every rule, else None."""
    try:
        doc = json.loads(data.decode("utf-8"))
        return _parse(doc)
    except (UnicodeDecodeError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _parse(doc) -> dict | None:
    if not isinstance(doc, dict) or not set(doc) <= {"verified_on", "prices", "cache_read_factor_by_model",
                                                      "scheduled_changes", "haiku_long_rates"}:
        return None
    # No upper bound on the date: a PC clock a day behind must not refuse a whole pack.
    if _date(doc.get("verified_on")) is None:
        return None
    given = doc.get("prices")
    if not isinstance(given, dict) or not given or len(given) > MAX_MODELS:
        return None
    prices = dict(pricing.PRICING_PER_MILLION_TOKENS)
    for model, entry in given.items():
        rates = _rates(entry)
        if rates is None or not isinstance(model, str) or not _MODEL.fullmatch(model):
            return None
        if not _within_span(rates, model):
            return None
        prices[model] = rates
    factors = dict(pricing.CACHE_READ_PRICE_FACTOR_BY_MODEL)
    for model, factor in (doc.get("cache_read_factor_by_model") or {}).items():
        shipped_factor = pricing.CACHE_READ_PRICE_FACTOR_BY_MODEL.get(model, pricing.CACHE_READ_PRICE_FACTOR)
        if (not isinstance(model, str) or not _MODEL.fullmatch(model) or not _number(factor) or factor > 1
                or factor < shipped_factor / MAX_FACTOR):
            return None
        factors[model] = float(factor)
    scheduled = dict(pricing.SCHEDULED_PRICE_CHANGES)
    for model, changes in (doc.get("scheduled_changes") or {}).items():
        if (not isinstance(model, str) or model not in prices or not isinstance(changes, list)
                or not changes or len(changes) > 8):
            return None
        parsed = []
        for change in changes:
            if not isinstance(change, dict) or set(change) != {"on", "input", "output"} or _date(change["on"]) is None:
                return None
            rates = _rates({"input": change["input"], "output": change["output"]})
            if rates is None or not _within_span(rates, model):
                return None
            parsed.append((_date(change["on"]), rates))
        scheduled[model] = parsed
    haiku = pricing.HAIKU_5_5_LONG_PROMPT_RATES
    if "haiku_long_rates" in doc:
        haiku = _rates(doc["haiku_long_rates"])
        if haiku is None or not _near(haiku, pricing.HAIKU_5_5_LONG_PROMPT_RATES):
            return None
    return {"prices": prices, "cache_read_factor_by_model": factors, "scheduled": scheduled,
            "haiku_long_rates": haiku}


def overlay() -> dict | None:
    """The checked pack's tables, or None for the shipped ones. Read often, so decided at most every few seconds."""
    now = time.monotonic()
    with _lock:
        if now - _memo["at"] < _TTL_SECONDS:
            return _memo["tables"]
    blob = content_pack_service.read_file(KIND)
    with _lock:
        if blob is None:
            tables = None
        elif _memo["blob"] is blob:
            tables = _memo["tables"]
        else:
            tables = parse(blob)
        _memo.update(blob=blob, at=now, tables=tables)
    return tables


def invalidate() -> None:
    with _lock:
        _memo.update(blob=None, at=0.0, tables=None)


content_pack_service.register_kind(KIND, MAX_PACK_BYTES, lambda data: parse(data) is not None)
pricing.set_overlay_source(overlay)
