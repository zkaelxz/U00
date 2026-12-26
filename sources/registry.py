"""
sources/registry.py -- which adapters exist, which are switched on, and
the top-level multi-source search.
"""

import re
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from . import ladder, query_variants, store
from .models import NotSupportedError, SourceError

_ADAPTERS = {}

# Sources that used to be offered. Imported dramas, tracked series and
# sources.db rows may still name them; they have no adapter any more, so
# anything that would run one says SOURCE_REMOVED instead.
REMOVED_SOURCES = frozenset({"mangaz", "toonkor", "ranobes", "manhuaku", "marumaru"})
SOURCE_REMOVED = "This source was removed."


# An adapter with `closed = True` is a source whose site has gone: it starts switched off and fails
# at once with `off_message`, but nothing stored for it is touched and the person can switch it on
# again (`reopened_sources`) if the site returns.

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
    if getattr(cls, "closed", False) and name not in (store.get_setting("reopened_sources") or []):
        return False
    return name not in (store.get_setting("disabled_sources") or [])


def off_message(name: str) -> str:
    """Why a source is off, for the error a caller shows."""
    cls = adapter_classes().get(name)
    if cls is not None and getattr(cls, "closed", False):
        return ("This site has closed or moved, so the source is switched off. Titles already saved "
                "stay readable. Turn it on in Sources if the site returns.")
    return "That source is switched off."


def set_enabled(name: str, enabled: bool):
    store.set_in_list("disabled_sources", name, not enabled)
    cls = adapter_classes().get(name)
    if cls is not None and getattr(cls, "closed", False):
        store.set_in_list("reopened_sources", name, enabled)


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
    per_source_seconds: dict = field(default_factory=dict)   # source -> how long its search ran (answered ones only)


# Measured on the test PC: one slow site (80 to 140 s) held a whole Find & Add search for over a minute
# although the others answered in seconds. Results that arrive in time are shown; the rest are reported.
SEARCH_DEADLINE_SECONDS = 30.0
# One thread per source. Each source is a different site with its own pacing, so a Latin-script query that goes to
# all 29 sources used to wait in a pool of 4 and spent most of the deadline in the queue: those sources were then
# reported "No answer" without ever being asked.
MAX_SEARCH_WORKERS = 32
# Measured on the test PC: 17 of 19 sources answer within 5 s, and every slow search waited the whole deadline for one
# dead or stuck source. Once most sources have answered, the others get this long after the latest answer.
STRAGGLER_SHARE = 0.8
STRAGGLER_GRACE_SECONDS = 10.0


def fold_key(title: str) -> str:
    """normalize_title with Traditional Chinese folded to Simplified, so the same work listed by a
    Simplified and a Traditional site is one result."""
    return normalize_title(query_variants.to_simplified(title or ""))


def rank_results(query: str, results: list, aliases=()) -> list:
    """Best match first. Sources answer in whatever order they finish, so without this the title that was
    searched for can sit below unrelated hits from a source that answered first. Ties keep the answer order.
    An alias match ranks just below the query's match of the same kind."""
    q = fold_key(query)
    alias_keys = [k for k in (fold_key(a) for a in aliases) if k and k != q]

    def tier_for(key, needle):
        if key == needle:
            return 0
        if key.startswith(needle):
            return 1
        return 2 if needle in key else 3

    def tier(m):
        # Doubled so an alias match slots between the query's tiers: exact query, exact alias, starts-with query...
        scores = [tier_for(m.key, q) * 2] if q else [6]
        scores += [tier_for(m.key, k) * 2 + 1 for k in alias_keys]
        return min(min(scores), 6)

    return sorted(results, key=lambda m: (tier(m), -len(m.sources)))


def multi_search(query: str, adapters=None, max_workers: int = MAX_SEARCH_WORKERS,
                 limit_per_source: int = 20, deadline: float | None = SEARCH_DEADLINE_SECONDS,
                 grace: float | None = STRAGGLER_GRACE_SECONDS, queries: dict | None = None, aliases=()) -> MultiSearchResult:
    """Fans `query` out to every adapter concurrently. Each adapter's own
    pacing still applies (it's per source, not per search); a slow or
    failing source only costs that source's results.

    `limit_per_source` caps how many of one adapter's own results are
    kept (an unbounded search against a source with a huge
    catalog could otherwise return hundreds of results with no way to
    trim them -- 20 per source is already generous for picking the
    right series by title).

    `queries` maps a source name to the text it is asked for (see query_variants.plan_queries); a source
    missing from it is not asked at all. `aliases` only change how results rank."""
    if adapters is None:
        adapters = enabled_adapters()
    adapters = [a for a in adapters if a.supports("search") and (queries is None or a.name in queries)]
    out = MultiSearchResult()
    if not adapters:
        return out

    seconds = {}

    def one(adapter):
        started = time.monotonic()
        try:
            ladder.check_terms(adapter.name, adapter.capabilities())
            return adapter.name, list(adapter.search((queries or {}).get(adapter.name, query)))[:limit_per_source], None
        except NotSupportedError as e:
            return adapter.name, [], str(e)
        except SourceError as e:
            return adapter.name, [], f"{e.reason.value}: {e}"
        except Exception as e:     # one bad adapter mustn't sink the others
            return adapter.name, [], f"{type(e).__name__}: {e}"
        finally:
            seconds[adapter.name] = round(time.monotonic() - started, 1)

    # Not a `with` block: its exit would wait for the slow adapters, which is what the deadline avoids.
    # A late adapter finishes in its own thread under its own request timeouts and its answer is dropped.
    pool = ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(adapters))))
    futures = {pool.submit(one, a): a for a in adapters}
    done, pending = set(), set(futures)
    began = last_answer = time.monotonic()
    while pending:
        now = time.monotonic()
        wait_for = None if deadline is None else began + deadline - now
        if grace is not None and len(done) >= STRAGGLER_SHARE * len(futures):
            until_grace = last_answer + grace - now
            wait_for = until_grace if wait_for is None else min(wait_for, until_grace)
        if wait_for is not None and wait_for <= 0:
            break
        answered, pending = wait(pending, timeout=wait_for, return_when=FIRST_COMPLETED)
        if answered:
            done |= answered
            last_answer = time.monotonic()
    pool.shutdown(wait=False, cancel_futures=True)
    waited = int(time.monotonic() - began)
    outcomes = [f.result() if f in done else (futures[f].name, [], f"No answer within {waited} s")
                for f in futures]

    out.per_source_seconds = dict(seconds)
    merged = {}
    for name, results, err in outcomes:
        out.per_source_counts[name] = len(results)
        if err:
            out.errors[name] = err
        for r in results:
            key = fold_key(r.title) or f"{r.source}:{r.series_id}"
            if key not in merged:
                merged[key] = MergedResult(title=r.title, key=key)
            merged[key].entries.append(r)
    out.results = rank_results(query, list(merged.values()), aliases)
    return out
