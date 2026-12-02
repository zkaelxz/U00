"""services/sources_list_cache.py: entries expire, the oldest go first, and keys do not mix."""
from services import sources_list_cache as cache


def test_an_entry_is_served_until_it_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cache.time, "time", lambda: now[0])
    cache.put(("a",), "x", 60)
    assert cache.get(("a",)) == "x"
    now[0] += 61
    assert cache.get(("a",)) is None


def test_the_oldest_entry_is_dropped_past_the_limit(monkeypatch):
    monkeypatch.setattr(cache, "_MAX_ENTRIES", 2)
    cache.put(("1",), 1, 60)
    cache.put(("2",), 2, 60)
    cache.get(("1",))
    cache.put(("3",), 3, 60)
    assert cache.get(("2",)) is None and cache.get(("1",)) == 1 and cache.get(("3",)) == 3
