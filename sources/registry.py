"""
sources/registry.py -- which adapters exist, which are switched on, and
the top-level multi-source search.
"""

import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from . import ladder, store
from .models import NotSupportedError, SourceError

_ADAPTERS = {}

# Sources that used to be offered. Imported dramas, tracked series and
# sources.db rows may still name them; they have no adapter any more, so
# anything that would run one says SOURCE_REMOVED instead.
REMOVED_SOURCES = frozenset({"mangaz", "toonkor", "ranobes", "manhuaku"})
SOURCE_REMOVED = "This source was removed."


# An adapter with `unlisted = True` answers a pasted link like any other but is left
# out of every list the person sees (Sources, search, the status board).
def is_unlisted(cls) -> bool:
    return bool(getattr(cls, "unlisted", False))


def register(cls):
    """Class decorator: makes an adapter available to the app."""
    if not cls.name:
        raise ValueError("An adapter needs a `name`.")
    _ADAPTERS[cls.name] = cls
    return cls


def _load_builtin_adapters():
    # Imported for their @register side effect.
    from . import mock  # noqa: F401
    from . import adapters
    adapters.load_all()


def adapter_classes() -> dict:
    _load_builtin_adapters()
    return dict(_ADAPTERS)


def is_enabled(name: str) -> bool:
    cls = adapter_classes().get(name)
    if cls is None:
        return False
    if getattr(cls, "is_demo", False) and not store.get_setting("demo_source_enabled"):
        return False
    return name not in (store.get_setting("disabled_sources") or [])


def set_enabled(name: str, enabled: bool):
    disabled = set(store.get_setting("disabled_sources") or [])
    if enabled:
        disabled.discard(name)
    else:
        disabled.add(name)
    store.set_setting("disabled_sources", sorted(disabled))


def get_adapter(name: str, **client_kwargs):
    cls = adapter_classes().get(name)
    if cls is None:
        if name in REMOVED_SOURCES:
            raise KeyError(SOURCE_REMOVED)
        raise KeyError(f"No source adapter named {name!r}.")
    return cls(**client_kwargs)


def enabled_adapters(**client_kwargs) -> list:
    return [cls(**client_kwargs) for name, cls in adapter_classes().items() if is_enabled(name)]


def find_for_url(url: str, **client_kwargs):
    for name, cls in adapter_classes().items():
        if is_enabled(name) and cls.matches_url(url):
            return cls(**client_kwargs)
    return None


def adapter_class_for_url(url: str):
    """The adapter class whose URL patterns match, enabled or not -- a
    switched-off source's terms still apply to a link pasted for it."""
    return next((cls for cls in adapter_classes().values() if cls.matches_url(url)), None)


# ---------------------------------------------------------------------------
# Multi-source search
# ---------------------------------------------------------------------------

_PUNCT = re.compile(r"[\W_]+", re.UNICODE)


def normalize_title(title: str) -> str:
    """Title key for de-duplication across sources that don't agree on
    formatting: width-normalized, case-folded, punctuation/space-free."""
    t = unicodedata.normalize("NFKC", title or "").casefold()
    return _PUNCT.sub("", t)


@dataclass
class MergedResult:
    title: str
    key: str
    entries: list = field(default_factory=list)     # [SearchResult], one per source hit

    @property
    def sources(self) -> list:
        return [e.source for e in self.entries]


@dataclass
class MultiSearchResult:
    results: list = field(default_factory=list)     # [MergedResult]
    errors: dict = field(default_factory=dict)      # source -> message
    per_source_counts: dict = field(default_factory=dict)


# Measured on the test PC: one slow site (80 to 140 s) held a whole Find & Add search for over a minute
# although the others answered in seconds. Results that arrive in time are shown; the rest are reported.
SEARCH_DEADLINE_SECONDS = 30.0


def rank_results(query: str, results: list) -> list:
    """Best match first. Sources answer in whatever order they finish, so without this the title that was
    searched for can sit below unrelated hits from a source that answered first. Ties keep the answer order."""
    q = normalize_title(query)

    def tier(m):
        if not q:
            return 3
        if m.key == q:
            return 0
        if m.key.startswith(q):
            return 1
        return 2 if q in m.key else 3

    return sorted(results, key=lambda m: (tier(m), -len(m.sources)))


def multi_search(query: str, adapters=None, max_workers: int = 4,
                 limit_per_source: int = 20, deadline: float | None = SEARCH_DEADLINE_SECONDS) -> MultiSearchResult:
    """Fans `query` out to every adapter concurrently. Each adapter's own
    pacing still applies (it's per source, not per search); a slow or
    failing source only costs that source's results.

    `limit_per_source` caps how many of one adapter's own results are
    kept (an unbounded search against a source with a huge
    catalog could otherwise return hundreds of results with no way to
    trim them -- 20 per source is already generous for picking the
    right series by title)."""
    if adapters is None:
        adapters = enabled_adapters()
    adapters = [a for a in adapters if a.supports("search")]
    out = MultiSearchResult()
    if not adapters:
        return out

    def one(adapter):
        try:
            ladder.check_terms(adapter.name, adapter.capabilities())
            return adapter.name, list(adapter.search(query))[:limit_per_source], None
        except NotSupportedError as e:
            return adapter.name, [], str(e)
        except SourceError as e:
            return adapter.name, [], f"{e.reason.value}: {e}"
        except Exception as e:     # one bad adapter mustn't sink the others
            return adapter.name, [], f"{type(e).__name__}: {e}"

    # Not a `with` block: its exit would wait for the slow adapters, which is what the deadline avoids.
    # A late adapter finishes in its own thread under its own request timeouts and its answer is dropped.
    pool = ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(adapters))))
    futures = {pool.submit(one, a): a for a in adapters}
    done, late = wait(futures, timeout=deadline)
    pool.shutdown(wait=False, cancel_futures=True)
    outcomes = [f.result() if f in done else (futures[f].name, [], f"No answer within {int(deadline or 0)} s")
                for f in futures]

    merged = {}
    for name, results, err in outcomes:
        out.per_source_counts[name] = len(results)
        if err:
            out.errors[name] = err
        for r in results:
            key = normalize_title(r.title) or f"{r.source}:{r.series_id}"
            if key not in merged:
                merged[key] = MergedResult(title=r.title, key=key)
            merged[key].entries.append(r)
    out.results = rank_results(query, list(merged.values()))
    return out
